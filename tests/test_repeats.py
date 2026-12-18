"""Offline smoke and regression tests. No server, meter, EvalPlus or generated code."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from joulepick import cli, repeats as R, runner, scoring  # noqa: E402
from examples.repeat_demo import make_fixture, write, lines  # noqa: E402


class RepeatTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "run"
        self.scores = self.root / "verdicts.json"
        self.path = self.root / "blocks" / "A@2"
        make_fixture(self.root)
        self.bundle = json.loads(self.scores.read_text())

    def report(self):
        return R.report(self.root, self.scores, [1])

    def cli(self, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = cli.main(list(map(str, args)))
        return code, stdout.getvalue(), stderr.getvalue()

    def test_offline_cli_flips_and_different_first_pass_formula(self):
        with patch.object(scoring, "Scorer", side_effect=AssertionError("no scorer allowed")):
            code, out, err = self.cli("repeat-report", self.root, "--verdicts", self.scores, "--budgets", "1")
        self.assertEqual((code, err), (0, ""))
        self.assertNotIn("correct-0", out)
        self.assertNotIn("wrong-1", out)
        d = json.loads(out)
        a, b = d["files"]["A"], d["files"]["B"]
        self.assertEqual((a["attempts"], a["unique_tasks"], a["successes"]), (4, 2, 3))
        self.assertEqual(a["j_per_solve"], 200 / 3)
        self.assertEqual(a["first_pass_formula_j_per_solve"], 50)
        self.assertEqual(a["flipped_tasks"], ["HumanEval/1"])
        self.assertEqual(a["passes"][1]["losses_from_first"], 1)
        self.assertEqual(b["passes"][1]["gains_from_first"], 1)
        self.assertEqual(b["j_per_solve"], 160 / 3)
        pick = d["budgets"][0]
        self.assertEqual((pick["pass_leaders"], pick["observed_leader"]), (["A", "B"], "B"))
        self.assertIsNone(pick["recommendation"])
        self.assertIn("leader changes across passes or pooling", pick["withheld_because"])
        self.assertFalse((self.root / "results").exists())

    def test_legacy_report_still_uses_first_pass_and_is_untouched_by_reading(self):
        for tag in ("A", "B"):
            path = self.root / "blocks" / tag / f"{tag}.humaneval.serial.jsonl"
            lines(path, [{"dataset": "humaneval", "task_id": f"HumanEval/{i}", "pass": i == 0 or tag == "A"}
                         for i in range(2)])
        code, out, _ = self.cli("report", self.root, "--budgets", "1")
        self.assertEqual(code, 0)
        self.assertIn("Historical calculation uses pass 1 verdicts", out)
        path = self.root / "results" / "result.json"
        raw = path.read_bytes()
        legacy = json.loads(raw)
        self.assertEqual(legacy["scoring_mode"], "legacy-first-pass")
        self.assertEqual(legacy["picks"][0]["pick"], "A")
        self.assertEqual(legacy["summary"]["A"]["jps"], 50)
        self.assertEqual(self.report()["budgets"][0]["observed_leader"], "B")
        self.assertEqual(path.read_bytes(), raw)

    def test_flips_with_constant_total_and_different_text(self):
        # One task lost, one gained, one changed answer still solves.
        keys = [("ds", str(i), "a") for i in range(3)]
        other = [("ds", str(i), "b") for i in range(3)]
        blocks = [{"block": {"pass": i}, "keys": k, "energy_j": 60} for i, k in enumerate([keys, other, keys], 1)]
        grades = dict(zip(keys + other, [True, False, True, False, True, True]))
        row = R._summary(blocks, grades)
        self.assertEqual(row["solve_flips"], 2)
        self.assertEqual(row["passes"][1]["answer_changes_from_first"], 3)
        self.assertEqual(row["passes"][1]["losses_from_first"], 1)
        self.assertEqual(row["passes"][1]["gains_from_first"], 1)

    def test_zero_solves_are_null_and_never_win(self):
        for v in self.bundle["scores"]:
            v.update({"pass": False, "base_status": "fail", "plus_status": "timeout"})
        write(self.scores, self.bundle)
        report = self.report()
        self.assertIsNone(report["files"]["B"]["j_per_solve"])
        self.assertIsNone(report["budgets"][0]["observed_leader"])
        self.assertIsNone(report["budgets"][0]["recommendation"])
        json.dumps(report, allow_nan=False)

    def test_pick_requires_consistency_comparability_and_positive_lead(self):
        def file(n):
            summary = {"successes": n, "j_per_solve": 10}
            return {**summary, "listed_gb": 1, "passes": [summary, summary]}
        files = {"A": file(11), "B": file(10)}
        self.assertEqual(R._pick(files, 1, 2, [])["recommendation"], "A")
        self.assertIsNone(R._pick(files, 1, 2, ["bad measurement"])["recommendation"])
        self.assertIsNone(R._pick(files, 0.5, 2, [])["recommendation"])
        self.assertIsNone(R._pick({"A": file(11)}, 1, 2, [])["recommendation"])
        files["B"] = file(11)
        self.assertIsNone(R._pick(files, 1, 2, [])["observed_leader"])

    def test_score_bundle_rejects_stale_incomplete_duplicate_or_conflicting_results(self):
        orig = self.bundle["scores"]
        for bad in ({"evalplus_version": "latest"}, {"dataset_hashes": {}}, {"run_sha256": "wrong"},
                    {"scores": orig[:-1]}, {"scores": orig + orig[:1]}, {"method": "unknown"},
                    {"scores": [dict(orig[0], solution_sha256="wrong")] + orig[1:]},
                    {"scores": [dict(orig[0], plus_status="fail")] + orig[1:]},
                    {"scores": [dict(orig[0], base_status="exception")] + orig[1:]}):
            with self.subTest(fields=list(bad)), self.assertRaises(R.InvalidRun):
                write(self.scores, dict(self.bundle, **bad))
                self.report()

    def test_bound_inputs_cannot_change_even_when_keys_same(self):
        for name in ["A.humaneval.samples.jsonl", "A.humaneval.metrics.jsonl", "power.jsonl", "block.json"]:
            path = self.path / name
            data = path.read_bytes()
            path.write_bytes(data + b"\n")
            with self.subTest(file=name), self.assertRaisesRegex(R.InvalidRun, "scores do not match"):
                self.report()
            path.write_bytes(data)

    def test_invalid_blocks_and_legacy_provenance(self):
        path = self.path / "block.json"
        old = json.loads(path.read_text())
        for k, v in (("pass", 1), ("complete", False), ("digest", "other"), ("measurement_id", "other")):
            write(path, dict(old, **{k: v}))
            with self.subTest(field=k), self.assertRaises(R.InvalidRun):
                R.read_run(self.root)
        del old["measurement_id"]
        write(path, old)
        run = R.read_run(self.root)
        self.assertIn("older block lacks per-pass measurement provenance", run["flags"])

    def test_dropped_metric_or_mismatched_key(self):
        path = self.path / "A.humaneval.metrics.jsonl"
        data = [json.loads(x) for x in path.read_text().splitlines()]
        for rows in (data[:-1], data[::-1], [data[0], dict(data[1], ts=2)]):
            lines(path, rows)
            with self.assertRaises(R.InvalidRun):
                R.read_run(self.root)

    def test_uncovered_task_and_missing_pass(self):
        file = self.path / "power.jsonl"
        data = [json.loads(x) for x in file.read_text().splitlines()]
        lines(file, data[:2])
        with self.assertRaisesRegex(R.InvalidRun, "coverage"):
            R.read_run(self.root)
        self.path.rename(self.root / "out-of-panel")
        with self.assertRaisesRegex(R.InvalidRun, "pass 2 directory"):
            R.read_run(self.root)

    def test_real_meter_format_full_suite_with_synthetic_data(self):
        session = json.loads((self.root / "session.json").read_text())
        session["sampler"].update(source="macmon", scope="CPU + GPU + memory rails (IOReport estimates)")
        task_ids = [f"HumanEval/{i}" for i in range(164)]
        tasks = [("humaneval", tid) for tid in task_ids]
        session["settings"].update(n_tasks=164, limit=0)
        session["selftest"].update(of=163, passed=163, known_unpassable=["HumanEval/32"])
        session["selftest"]["key"]["tasks"] = R.digest(json.dumps(tasks).encode())[:16]
        for tag in session["files"]:
            session["files"][tag]["digest"] = R.digest(tag.encode())
        write(self.root / "session.json", session)
        for path in (self.root / "blocks").iterdir():
            b = json.loads((path / "block.json").read_text())
            tag = b["tag"]
            b.update(measurement_id=R.measurement_id(session), n_tasks=len(tasks),
                     digest=session["files"][tag]["digest"])
            write(path / "block.json", b)
            lines(path / "power.jsonl", [{"timestamp": f"1970-01-01T00:{t // 60:02}:{t % 60:02}.500000000Z",
                                          "cpu_power": 1, "gpu_power": int(t > 0), "ram_power": 0}
                                         for t in range(166)])
            lines(path / f"{tag}.humaneval.metrics.jsonl",
                  [{"dataset": ds, "task_id": tid, "ts": 2 + i, "wall_s": 1, "load_duration_ns": 0}
                   for i, (ds, tid) in enumerate(tasks)])
            lines(path / f"{tag}.humaneval.samples.jsonl",
                  [{"task_id": tid, "solution": "inert"} for ds, tid in tasks])
        run = R.read_run(self.root)
        self.assertEqual(run["flags"], [])
        self.assertTrue(all(d["energy_j"] == 164 for d in run["blocks"]))
        self.assertEqual(len(run["solutions"]), 164)

    def test_counter_residency_and_energy(self):
        session = json.loads((self.root / "session.json").read_text())
        session["sampler"].update(kind="counter", source="mockctr")
        write(self.root / "session.json", session)
        for path in (self.root / "blocks").iterdir():
            b = json.loads((path / "block.json").read_text())
            b.update(measurement_id=R.measurement_id(session), size_vram=10, size_loaded=10)
            write(path / "block.json", b)
            lines(path / "power.jsonl", [{"t": t, "e_mj": 1000 * joules}
                                         for t, joules in enumerate([0, 1, 52, 103, 104])])
        self.assertEqual(R.read_run(self.root)["blocks"][0]["energy_j"], 100)
        b = json.loads((self.path / "block.json").read_text())
        write(self.path / "block.json", dict(b, size_vram=9))
        with self.assertRaisesRegex(R.InvalidRun, "GPU residency"):
            R.read_run(self.root)

    def test_fails_closed_on_bad_json_or_budget(self):
        args = ["repeat-report", self.root, "--verdicts", self.scores]
        self.assertEqual(self.cli(*args, "--budgets", "nan")[0], 2)
        self.scores.write_text('{"text":"PRIVATE DATA"')
        code, out, err = self.cli(*args)
        self.assertEqual((code, out), (2, ""))
        self.assertNotIn("PRIVATE DATA", err)

    def test_score_worker_no_confirmation_and_writable_inputs(self):
        out = self.root.parent / "scores.json"
        with patch.object(scoring, "Scorer", side_effect=AssertionError("no execution")):
            code, _, _ = self.cli("repeat-score", self.root, "--out", out)
            self.assertEqual(code, 2)
            with patch.object(sys, "platform", "linux"), patch.object(os, "geteuid", return_value=42), \
                    patch.object(R.socket, "if_nameindex", return_value=[(1, "lo")]), \
                    patch.object(os, "statvfs", return_value=Mock(f_flag=0)):
                with self.assertRaisesRegex(R.InvalidRun, "read-only"):
                    R.score_worker(self.root, out, True)
        self.assertFalse(out.exists())

    def test_worker_with_fake_scorer_scores_each_distinct_task_answer_once(self):
        out = self.root.parent / "scores.json"
        fake = Mock()
        fake.dataset.return_value = ({}, {}, R.T.P1_DATASET_HASH["humaneval"])
        fake.ids.return_value = ["HumanEval/0", "HumanEval/1"]
        fake.selftest.return_value = (2, 2, [], [])
        fake.sanitize.side_effect = lambda ds, tid, raw: raw
        def lookup(ds, tid, raw):
            return next(v for v in self.bundle["scores"] if v["task_id"] == tid
                        and v["solution_sha256"] == R.digest(raw.encode()))
        fake.evaluate.side_effect = lookup
        with patch.object(scoring, "Scorer", return_value=fake), \
                patch.object(scoring, "evalplus_version", return_value="0.3.1"), \
                patch.object(sys, "platform", "linux"), patch.object(os, "geteuid", return_value=42), \
                patch.object(R.socket, "if_nameindex", return_value=[(1, "lo")]), \
                patch.object(os, "statvfs", return_value=Mock(f_flag=os.ST_RDONLY)):
            R.score_worker(self.root, out, True)
        provenance = json.loads(out.read_text())
        self.assertEqual(provenance["worker"]["platform"], "linux")
        with self.assertRaisesRegex(R.InvalidRun, "worker provenance"):
            provenance["worker"]["reference_check"] = "other"
            R.summarize(R.read_run(self.root), provenance, [1])
        self.assertEqual(fake.evaluate.call_count, 3)
        self.assertEqual(fake.sanitize.call_count, 3)
        self.assertEqual(R.report(self.root, out, [1])["files"], self.report()["files"])

    def test_deferred_measurement_never_enters_legacy_scoring_even_on_resume(self):
        path = self.root.parent / "new-run"
        args = ["run", "a", "b", "--out", path, "--repeats", 2, "--defer-scoring"]
        fake = Mock()
        fake.ids.return_value = ["HumanEval/0"]
        meter = Mock(kind="power", interval_ms=1000)
        meter.name = "mock"
        meter.describe.return_value = {"source": "mock", "interval_ms": 1000}
        info = {"files": {t: {"listed_gb": 1} for t in ("a:latest", "b:latest")}}
        with patch.object(scoring, "Scorer", return_value=fake), \
                patch.object(runner, "Ollama"), patch.object(runner.P, "build", return_value=meter), \
                patch.object(runner, "preflight", return_value=(info, [])), \
                patch.object(runner, "check_power_source"), patch.object(runner, "keep_awake"), \
                patch.object(runner, "run_block") as measure, \
                patch.object(runner, "score_block", side_effect=AssertionError("legacy scoring")):
            self.assertEqual(self.cli(*args)[0], 0)
            self.assertEqual(measure.call_count, 4)
            self.assertEqual([c.args[3] for c in measure.call_args_list],
                             ["a:latest", "b:latest", "b:latest", "a:latest"])
            self.assertTrue(measure.call_args.args[6]["defer_scoring"])
            rc, _, err = self.cli("report", path)
            self.assertEqual(rc, 2)
            self.assertIn("repeat-report", err)
            with self.assertRaisesRegex(SystemExit, "resume with --defer-scoring"):
                self.cli(*args[:-1])
