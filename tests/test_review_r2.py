"""Tests for the fixes from code review round 2 (2026-12-06): items NS1 to NS7 and the missing
cases of nit 12. Runs use the stand-in server, so no model and no power meter."""
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
from joulepick import analyze as A, cli, energy as E, report as R, runner  # noqa: E402
from joulepick.mockollama import MOCK_MODELS  # noqa: E402
from joulepick.ollama import Ollama, OllamaError  # noqa: E402

SMALL, MEDIUM, LARGE = list(MOCK_MODELS)


def run(argv):
    """(return code or SystemExit, printed text)."""
    buf = io.StringIO()
    with redirect_stdout(buf):
        try:
            rc = cli.main(argv)
        except SystemExit as e:
            rc = e
    return rc, buf.getvalue()


def quiet(fn, *a, **k):
    with redirect_stdout(io.StringIO()):
        return fn(*a, **k)


def result(out):
    return A.read_json(os.path.join(out, "results", "result.json"))


def setUpModule():
    # Keep one original per run type across subclasses. Tests only receive private copies.
    Base.originals = {}
    Base.root = tempfile.mkdtemp(prefix="joulepick-r2-")
    unittest.addModuleCleanup(shutil.rmtree, Base.root)


class Base(unittest.TestCase):
    """Build the mock fixtures only for tests that need them."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="joulepick-r2t-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def copy_run(self, repeats=1):
        name = "base" if repeats == 1 else "abba"
        if repeats not in self.originals:
            src = os.path.join(self.root, name)
            extra = [] if repeats == 1 else ["--repeats", str(repeats)]
            rc, _ = run(["run", "--mock", "--out", src, "--limit", "3", "--datasets", "humaneval", *extra])
            self.assertEqual(rc, 0)
            self.originals[repeats] = src
        return shutil.copytree(self.originals[repeats], os.path.join(self.tmp, name))

    @staticmethod
    def bdir(run_dir, tag, pass_no=1):
        return runner.block_dir(run_dir, tag, pass_no)

    def rewrite_power(self, run_dir, tag, fn, pass_no=1):
        p = os.path.join(self.bdir(run_dir, tag, pass_no), "power.jsonl")
        with open(p) as f:
            rows = [json.loads(x) for x in f if x.strip()]
        rows = [r2 for r2 in (fn(r) for r in rows) if r2 is not None]
        with open(p, "w") as f:
            f.writelines(json.dumps(r) + "\n" for r in rows)

    def pick(self, res, budget):
        return next(r for r in res["picks"] if r["budget_gb"] == budget)


class NS1ZeroWatts(Base):
    def test_a_file_whose_log_reads_zero_is_excluded(self):
        d = self.copy_run()
        self.rewrite_power(d, SMALL, lambda r: dict(r, w=0.0))
        res = quiet(A.analyze, d)
        self.assertIn(SMALL, res["excluded"])
        self.assertIn("reads zero power", res["excluded"][SMALL][0])
        self.assertNotIn(SMALL, res["frontier"])

    def test_every_log_reading_zero_stops_cleanly(self):
        d = self.copy_run()
        for tag in MOCK_MODELS:
            self.rewrite_power(d, tag, lambda r: dict(r, w=0.0))
        with self.assertRaises(SystemExit):              # not a ZeroDivisionError after the whole run
            quiet(A.analyze, d)

    def test_a_log_stuck_at_idle_is_excluded(self):
        d = self.copy_run()
        self.rewrite_power(d, MEDIUM, lambda r: dict(r, w=3.0))
        res = quiet(A.analyze, d)
        self.assertIn(MEDIUM, res["excluded"])
        self.assertIn("not above idle", "; ".join(res["excluded"][MEDIUM]))

    def test_renamed_macmon_fields_drop_the_row(self):
        with self.assertRaises(KeyError):
            E.macmon_power({"cpu_power": 1.0, "gpu_power": 2.0})          # ram_power missing
        p = os.path.join(self.tmp, "renamed.jsonl")
        with open(p, "w") as f:
            for i in range(5):
                f.write(json.dumps({"timestamp": f"2026-12-06T10:00:0{i}.000000+00:00",
                                    "cpu_watts": 1.0, "gpu_watts": 2.0, "ram_watts": 0.5}) + "\n")
        self.assertEqual(A.load_power_log(p)[0], [])


class NS2ExcludedFileThatFits(Base):
    def test_label_is_withheld_where_an_excluded_file_fits(self):
        d = self.copy_run()
        open(os.path.join(self.bdir(d, LARGE), "power.jsonl"), "w").close()
        res = quiet(A.analyze, d)
        self.assertIn(LARGE, res["excluded"])
        for budget in (4, 8):                             # the large file (3.0 GB listed) fits here
            r = self.pick(res, budget)
            self.assertEqual(r["label"], "not valid: see flags")
            self.assertIn(LARGE, r["not_valid_because"])
            self.assertIsNone(r["energy_note"])
        for budget in (1, 2):                             # and not here
            self.assertNotIn(LARGE, self.pick(res, budget)["not_valid_because"])
        txt = R.text_report(res)
        self.assertIn("label is withheld because of", txt)


class NS3NotMeasuredYet(Base):
    def test_a_listed_file_without_a_block_is_reported(self):
        d = self.copy_run()
        shutil.rmtree(self.bdir(d, LARGE))
        res = quiet(A.analyze, d)
        self.assertEqual(res["excluded"][LARGE], ["not measured yet (no complete block)"])
        self.assertIn("2 of 3 files have usable results", R.text_report(res))

    def test_an_unfinished_block_counts_as_not_measured(self):
        d = self.copy_run()
        p = os.path.join(self.bdir(d, MEDIUM), "block.json")
        b = A.read_json(p)
        b["complete"] = False
        runner.write_json(p, b)
        res = quiet(A.analyze, d)
        self.assertIn(MEDIUM, res["excluded"])
        self.assertNotIn(MEDIUM, res["summary"])

    def test_reference_falls_back_with_an_honest_note(self):
        d = self.copy_run()
        shutil.rmtree(self.bdir(d, LARGE))
        res = quiet(A.analyze, d, reference=LARGE)
        self.assertEqual(res["reference"], SMALL)
        self.assertTrue(any("is excluded or not measured yet; ratios use" in n for n in res["notes"]))


class FakeSampler:
    """Writes fixed lines when started, as a meter with a changed format would."""

    def __init__(self, kind, lines):
        self.kind, self.lines = kind, lines

    def start(self, path):
        with open(path, "w") as f:
            f.writelines(json.dumps(x) + "\n" for x in self.lines)

    def stop(self):
        pass


def macmon_line(i, frac=".123456789Z", **power):
    p = {"cpu_power": 1.0, "gpu_power": 2.0, "ram_power": 0.5}
    p.update(power)
    return dict(p, timestamp=f"2026-12-06T10:00:0{i}{frac}")


class NS4LiveProbe(Base):
    def test_nanosecond_and_z_timestamps_parse(self):
        a = E.macmon_ts({"timestamp": "2026-12-06T10:00:00.123456789Z"})
        b = E.macmon_ts({"timestamp": "2026-12-06T10:00:00.123456+00:00"})
        self.assertAlmostEqual(a, b, places=6)
        desc = runner.live_probe(FakeSampler("power", [macmon_line(i) for i in range(4)]), 0.01)
        self.assertIn("4 samples", desc)

    def test_probe_stops_on_too_few_samples(self):
        with self.assertRaises(SystemExit) as cm:
            runner.live_probe(FakeSampler("power", [macmon_line(0), macmon_line(1)]), 0.01)
        self.assertIn("readable samples", str(cm.exception))

    def test_probe_stops_on_renamed_fields(self):
        lines = [{"timestamp": f"2026-12-06T10:00:0{i}Z", "cpu_watts": 3.0} for i in range(5)]
        with self.assertRaises(SystemExit) as cm:
            runner.live_probe(FakeSampler("power", lines), 0.01)
        self.assertIn("format may have changed", str(cm.exception))

    def test_probe_stops_on_zero_watts(self):
        lines = [macmon_line(i, cpu_power=0.0, gpu_power=0.0, ram_power=0.0) for i in range(5)]
        with self.assertRaises(SystemExit) as cm:
            runner.live_probe(FakeSampler("power", lines), 0.01)
        self.assertIn("zero watts", str(cm.exception))

    def test_probe_stops_on_a_counter_that_does_not_move(self):
        lines = [{"t": 100.0 + i, "e_mj": 5000} for i in range(5)]
        with self.assertRaises(SystemExit) as cm:
            runner.live_probe(FakeSampler("counter", lines), 0.01)
        self.assertIn("did not advance", str(cm.exception))


class NS5Stalls(Base):
    def test_a_long_stop_inside_the_tasks_is_flagged(self):
        power = [(i * 0.2, 5.0) for i in range(16)] + [(9.0 + i * 0.2, 5.0) for i in range(6)]
        d = {"power": power, "mets": [{"task_id": "a", "ts": 10.0, "wall_s": 10.0}]}
        w = A._stalls(d, "power", 0.2)
        self.assertTrue(any("stops for 6.0 s" in x for x in w), w)

    def test_a_task_window_with_no_sample_is_flagged_and_withholds_the_label(self):
        d = self.copy_run()
        bd = self.bdir(d, SMALL)
        with open(os.path.join(bd, f"{A.slug(SMALL)}.humaneval.metrics.jsonl")) as f:
            m = json.loads(f.readline())
        a, z = m["ts"] - m["wall_s"], m["ts"]
        self.rewrite_power(d, SMALL, lambda r: None if a - 0.005 <= r["t"] <= z + 0.005 else r)
        res = quiet(A.analyze, d)
        self.assertNotIn(SMALL, res["excluded"])          # coverage alone lets this through
        warns = res["files"][SMALL]["warnings"]
        self.assertTrue(any("hold no energy sample" in x for x in warns), warns)
        self.assertEqual(self.pick(res, 1)["label"], "not valid: see flags")


class NS6UnknownPlacement(Base):
    def test_gpu_meter_with_no_placement_report_warns(self):
        out = os.path.join(self.tmp, "noplace")
        with mock.patch.object(Ollama, "ps", lambda self: {}):
            rc, txt = run(["run", "--mock", "counter", "--out", out, "--limit", "2", "--datasets", "humaneval"])
        self.assertEqual(rc, 0, txt)
        self.assertIn("could not confirm that the model was fully on the GPU", txt)
        for r in result(out)["picks"]:
            if r["pick"]:
                self.assertEqual(r["label"], "not valid: see flags")

    def test_partial_offload_under_a_gpu_meter_stops_right_after_the_load(self):
        out = os.path.join(self.tmp, "offload")
        with mock.patch.dict(MOCK_MODELS[LARGE], {"vram": 0.6}):
            rc, txt = run(["run", "--mock", "counter", "--out", out, "--limit", "2", "--datasets", "humaneval"])
        self.assertIsInstance(rc, SystemExit)
        self.assertIn("does not fit in GPU memory", str(rc))
        b = A.read_json(os.path.join(self.bdir(out, LARGE), "block.json"))
        self.assertFalse(b["complete"])
        self.assertIn("does not fit in GPU memory", b["stopped"])
        res = result(out)                                 # the partial report (nit 11)
        self.assertIn(SMALL, res["summary"])
        self.assertIn(MEDIUM, res["summary"])
        self.assertEqual(res["excluded"][LARGE], ["not measured yet (no complete block)"])


class NS7OllamaErrors(Base):
    def test_a_failed_load_stops_with_a_hint_and_keeps_finished_files(self):
        real = Ollama.load

        def load(self, model, num_ctx=None, keep_alive="30m"):
            if model == LARGE:
                raise OllamaError("HTTP 500: model requires more system memory")
            return real(self, model, num_ctx, keep_alive)
        out = os.path.join(self.tmp, "oom")
        with mock.patch.object(Ollama, "load", load):
            rc, txt = run(["run", "--mock", "--out", out, "--limit", "2", "--datasets", "humaneval"])
        self.assertIsInstance(rc, SystemExit)
        self.assertIn(f"{LARGE}: Ollama failed to load the model", str(rc))
        self.assertIn("leave it out of the command", str(rc))
        self.assertIn("partial results", txt)
        self.assertEqual(sorted(result(out)["summary"]), sorted([SMALL, MEDIUM]))
        rc, txt = run(["run", "--mock", "--out", out, "--limit", "2", "--datasets", "humaneval"])
        self.assertEqual(rc, 0, txt)                      # the resume measures only the missing file
        self.assertEqual(txt.count("already complete, skipped"), 2)


class Nit12Passes(Base):
    def test_a_bad_pass_2_is_left_out_while_pass_1_is_used(self):
        d = self.copy_run(repeats=2)
        open(os.path.join(self.bdir(d, SMALL, 2), "power.jsonl"), "w").close()
        res = quiet(A.analyze, d)
        self.assertNotIn(SMALL, res["excluded"])
        self.assertEqual(res["files"][SMALL]["passes"], 1)
        self.assertTrue(any(n.startswith("pass 2 left out") for n in res["files"][SMALL]["notes"]))
        self.assertEqual(res["files"][MEDIUM]["passes"], 2)

    def test_a_changed_file_is_measured_again_in_both_passes(self):
        d = self.copy_run(repeats=2)
        with mock.patch.dict(MOCK_MODELS[SMALL], {"digest": "sha256:new"}):
            rc, txt = run(["run", "--mock", "--out", d, "--limit", "3", "--datasets", "humaneval", "--repeats", "2"])
        self.assertEqual(rc, 0, txt)
        self.assertEqual(txt.count("measuring again"), 2)
        self.assertEqual(txt.count("already complete, skipped"), 4)
        self.assertEqual(result(d)["files"][SMALL]["digest"], "sha256:new")

    def test_idle_rule_line(self):
        res = quiet(A.analyze, self.copy_run())
        s = res["idle_sensitivity"]
        self.assertEqual(s["other_rule"], "block")
        for k in ("changed", "max_ratio_change", "frontier_changed", "exclusions_differ"):
            self.assertIn(k, s)
        txt = R.text_report(res)
        self.assertIn("With --idle block instead:", txt)
        self.assertNotIn("None", txt)


class DecodeDrift(unittest.TestCase):
    @staticmethod
    def mets(ds, speeds):
        return [{"dataset": ds, "eval_count": 100, "eval_duration_ns": int(100 / v * 1e9)} for v in speeds]

    def test_drift_is_judged_within_one_benchmark(self):
        # HumanEval+ decodes slower than MBPP+ here, but neither slows down: no note
        mets = self.mets("humaneval", [40.0] * 30) + self.mets("mbpp", [60.0] * 30)
        self.assertEqual(A.decode_drift(mets, ["humaneval", "mbpp"]), [])
        mets = self.mets("mbpp", [60.0] * 30) + self.mets("humaneval", [40.0] * 30)   # order reversed
        self.assertEqual(A.decode_drift(mets, ["humaneval", "mbpp"]), [])

    def test_a_change_either_way_is_noted_without_naming_a_cause(self):
        notes = A.decode_drift(self.mets("mbpp", [60.0] * 20 + [40.0] * 10), ["mbpp"])
        self.assertEqual(len(notes), 1)
        self.assertIn("mbpp: median decode speed went from 60.0 tokens/s in the first third of tasks to 40.0", notes[0])
        self.assertNotIn("heat", notes[0])
        self.assertEqual(len(A.decode_drift(self.mets("mbpp", [40.0] * 20 + [60.0] * 10), ["mbpp"])), 1)
        self.assertEqual(A.decode_drift(self.mets("mbpp", [60.0] * 20 + [50.0] * 10), ["mbpp"]), [])   # 17%
        self.assertEqual(A.decode_drift(self.mets("mbpp", [60.0] * 18 + [30.0] * 9), ["mbpp"]), [])    # under 30


class Nits(Base):
    def test_selftest_key_follows_the_memory_setting(self):
        with mock.patch.dict(os.environ, {"EVALPLUS_MAX_MEMORY_BYTES": "-1"}):
            a = runner.selftest_key("0.3.1", {}, [])
        with mock.patch.dict(os.environ, {"EVALPLUS_MAX_MEMORY_BYTES": "4294967296"}):
            b = runner.selftest_key("0.3.1", {}, [])
        self.assertNotEqual(a, b)
        self.assertIn("python", a)

    def test_bad_arguments_are_refused_before_anything_runs(self):
        for argv, msg in ((["--idle-s", "1"], "at least 5 seconds"), (["--interval-ms", "0"], "above 0"),
                          (["--cooldown-s", "-1"], "cannot be negative"), (["--repeats", "0"], "1 or more")):
            with self.assertRaises(SystemExit) as cm:
                cli.main(["run", "some-model:tag", *argv])
            self.assertIn(msg, str(cm.exception))

    def test_resume_refuses_another_sampling_interval(self):
        d = self.copy_run()
        p = os.path.join(d, "session.json")
        s = A.read_json(p)
        s["sampler"]["interval_ms"] = 50
        runner.write_json(p, s)
        rc, _ = run(["run", "--mock", "--out", d, "--limit", "3", "--datasets", "humaneval"])
        self.assertIsInstance(rc, SystemExit)
        self.assertIn("another energy source", str(rc))


if __name__ == "__main__":
    unittest.main()
