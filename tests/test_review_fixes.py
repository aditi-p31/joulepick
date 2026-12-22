"""Tests for the fixes from code review round 1 (2026-12-06): each blocker and should-fix item has
a test that fails on the old code. Runs use the stand-in server, so no model and no power meter."""
import io
import json
import os
import platform
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
from joulepick import analyze as A, cli, power as P, runner, select as S, tasks as T  # noqa: E402
from joulepick.mockollama import MOCK_MODELS, MockOllama  # noqa: E402
from joulepick.ollama import Ollama, OllamaError  # noqa: E402

SMALL, MEDIUM, LARGE = list(MOCK_MODELS)


def run(argv):
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = cli.main(argv)
    return rc, buf.getvalue()


def quiet(fn, *a, **k):
    with redirect_stdout(io.StringIO()):
        return fn(*a, **k)


class Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="joulepick-test-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def mock_run(self, name, *extra, limit="2", models=()):
        out = os.path.join(self.tmp, name)
        rc, txt = run(["run", "--mock", *extra, "--out", out, "--limit", limit, "--datasets", "humaneval", *models])
        return out, rc, txt


class B1WarmLoad(Tmp):
    def server(self):
        return MockOllama(P.Busy(), {}, {}).start()

    def test_load_with_chat_context_means_no_reload(self):
        srv = self.server()
        try:
            c = Ollama(srv.host)
            c.load(SMALL, num_ctx=2048)
            resp, _ = c.chat(SMALL, "def f(): pass", num_ctx=2048)
            self.assertEqual(resp["load_duration"], 0)
            c.unload(SMALL)
            c.load(SMALL)                                  # the old warm load: server default context
            resp, _ = c.chat(SMALL, "def f(): pass", num_ctx=2048)
            self.assertGreater(resp["load_duration"], 0)   # Ollama reloads inside the first task
        finally:
            srv.stop()

    def test_a_reload_inside_a_task_is_flagged_and_withholds_the_label(self):
        real = Ollama.load
        with mock.patch.object(Ollama, "load", lambda self, model, num_ctx=None, keep_alive="30m":
                               real(self, model, None, keep_alive)):
            out, rc, txt = self.mock_run("reload")
        self.assertEqual(rc, 0)
        self.assertIn("reloaded inside 1 timed task", txt)
        res = json.load(open(os.path.join(out, "results", "result.json")))
        for r in res["picks"]:
            if r["pick"]:
                self.assertEqual(r["label"], "not valid: see flags")

    def test_fixed_run_has_no_reload_flag(self):
        out, rc, txt = self.mock_run("noreload")
        self.assertEqual(rc, 0)
        self.assertNotIn("reloaded", txt)


class B2DegenerateEnergy(Tmp):
    @classmethod
    def setUpClass(cls):
        cls.base_tmp = tempfile.mkdtemp(prefix="joulepick-test-")
        cls.base = os.path.join(cls.base_tmp, "base")
        rc, _ = run(["run", "--mock", "--out", cls.base, "--limit", "3", "--datasets", "humaneval"])
        assert rc == 0
        cls.cbase = os.path.join(cls.base_tmp, "cbase")
        rc, _ = run(["run", "--mock", "counter", "--out", cls.cbase, "--limit", "3", "--datasets", "humaneval"])
        assert rc == 0

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.base_tmp, ignore_errors=True)

    def copy(self, src):
        dst = os.path.join(self.tmp, os.path.basename(src))
        shutil.copytree(src, dst)
        return dst

    def blockfile(self, run_dir, tag, name):
        return os.path.join(run_dir, "blocks", A.slug(tag), name)

    def test_empty_power_log_excludes_the_file(self):
        d = self.copy(self.base)
        open(self.blockfile(d, SMALL, "power.jsonl"), "w").close()
        res = quiet(A.analyze, d)
        self.assertIn(SMALL, res["excluded"])
        self.assertIn("no readable samples", res["excluded"][SMALL][0])
        self.assertNotIn(SMALL, res["summary"])
        self.assertTrue(all(r["pick"] != SMALL and r["runner_up"] != SMALL for r in res["picks"]))

    def test_unparseable_power_log_excludes_the_file(self):
        d = self.copy(self.base)
        with open(self.blockfile(d, MEDIUM, "power.jsonl"), "w") as f:
            f.write('{"t": "x", "w": null}\nnot json\n')
        res = quiet(A.analyze, d)
        self.assertIn(MEDIUM, res["excluded"])

    def test_no_idle_samples_anywhere_refuses(self):
        d = self.copy(self.base)
        for tag in MOCK_MODELS:
            p = self.blockfile(d, tag, "block.json")
            b = json.load(open(p))
            b["t_idle"] = [0.0, 1.0]                    # a window with no samples
            json.dump(b, open(p, "w"))
        with self.assertRaises(SystemExit) as cm:
            quiet(A.analyze, d)
        self.assertIn("idle baseline cannot be measured", str(cm.exception))

    def test_counter_that_misses_the_tasks_never_wins(self):
        d = self.copy(self.cbase)
        p = self.blockfile(d, LARGE, "power.jsonl")
        b = json.load(open(self.blockfile(d, LARGE, "block.json")))
        rows = [json.loads(x) for x in open(p) if x.strip()]
        keep = [r for r in rows if r["t"] <= b["t_start"] + 0.05]   # log stops right after the first task began
        with open(p, "w") as f:
            f.writelines(json.dumps(r) + "\n" for r in keep)
        res = quiet(A.analyze, d)
        self.assertIn(LARGE, res["excluded"])
        self.assertNotIn(LARGE, res["frontier"])

    def test_run_block_refuses_a_dead_sampler(self):
        class Dead(P.MockSampler):
            def healthy(self):
                return False
        busy = P.Busy()
        srv = MockOllama(busy, {}, {}).start()
        try:
            client = Ollama(srv.host)
            sc = mock.Mock()
            sc.prompt.return_value = "def f(): pass"
            args = mock.Mock(cooldown_s=0, idle_s=0.3, num_ctx=2048, max_tokens=50, seed=42, retry_wait_s=0.1)
            info = {"files": {SMALL: {"size_bytes": 1, "listed_gb": 1.0, "digest": "d"}}}
            bdir = os.path.join(self.tmp, "blk")
            with self.assertRaises(SystemExit):
                quiet(runner.run_block, client, Dead(busy), sc, SMALL, [("humaneval", "HumanEval/0")], bdir, info, args)
            self.assertFalse(json.load(open(os.path.join(bdir, "block.json")))["complete"])
        finally:
            srv.stop()


class B3PartlyOnCpu(Tmp):
    def test_partial_offload_under_a_gpu_meter_is_refused(self):
        # since r2 (NS6) the run stops right after the load instead of measuring the file and excluding it
        with mock.patch.dict(MOCK_MODELS[LARGE], {"vram": 0.6}):
            with self.assertRaises(SystemExit) as cm:
                self.mock_run("offload", "counter")
        self.assertIn("runs on the CPU", str(cm.exception))
        res = json.load(open(os.path.join(self.tmp, "offload", "results", "result.json")))
        self.assertIn(LARGE, res["excluded"])
        self.assertNotIn(LARGE, res["summary"])

    def test_partial_offload_on_a_mac_style_meter_is_kept(self):
        with mock.patch.dict(MOCK_MODELS[LARGE], {"vram": 0.6}):
            out, rc, _ = self.mock_run("offload-power")
        res = json.load(open(os.path.join(out, "results", "result.json")))
        self.assertNotIn(LARGE, res["excluded"])


class ShouldFix(Tmp):
    def test_s1_dropped_connection_is_retried_and_flagged(self):
        with mock.patch.dict(MOCK_MODELS[SMALL], {"drop_first": True}):
            out, rc, txt = self.mock_run("drop")
        self.assertEqual(rc, 0)
        self.assertIn("retrying once", txt)
        self.assertIn("were retried", txt)

    def test_s1_timeouts_become_ollama_errors(self):
        srv = MockOllama(P.Busy(), {}, {}, {LARGE: dict(MOCK_MODELS[LARGE], delay_s=30)}).start()
        try:
            c = Ollama(srv.host)
            body = {"model": LARGE, "messages": [{"role": "user", "content": "```python\nx\n```"}]}
            with self.assertRaises(OllamaError) as cm:        # the answer takes 30 s, the client waits 0.05 s
                c.api("/api/chat", body, timeout=0.05)
            self.assertIn("timed out", str(cm.exception))
        finally:
            srv.stop()
        with self.assertRaises(OllamaError):
            Ollama("http://127.0.0.1:9").api("/api/version", timeout=2)   # nothing listens there

    def test_s2_options_reach_the_sampler(self):
        m = P.build("macmon", 500, "/x/macmon")
        self.assertEqual((m.interval_ms, m.binary), (500, "/x/macmon"))
        self.assertAlmostEqual(P.build("nvml", 250).interval_s, 0.25)
        if platform.system() == "Darwin" and platform.machine() == "arm64":
            a = P.build("auto", 300, "/y/macmon")
            self.assertEqual((a.interval_ms, a.binary), (300, "/y/macmon"))

    def test_s3_quick_suite_skips_the_unpassable_task(self):
        ids = {"humaneval": [f"HumanEval/{i}" for i in range(164)], "mbpp": [f"Mbpp/{i}" for i in range(378)]}
        quick = T.select(ids, "quick")
        self.assertNotIn(("humaneval", "HumanEval/32"), quick)
        self.assertEqual(len(quick), 50)
        self.assertIn(("humaneval", "HumanEval/32"), T.select(ids, "full"))

    def test_s4_changed_file_is_measured_again_and_unlisted_blocks_left_out(self):
        out, rc, _ = self.mock_run("resume")
        with mock.patch.dict(MOCK_MODELS[SMALL], {"digest": "sha256:new"}):
            rc, txt = run(["run", "--mock", "--out", out, "--limit", "2", "--datasets", "humaneval"])
        self.assertEqual(txt.count("measuring again"), 1)
        self.assertEqual(txt.count("already complete, skipped"), 2)
        self.assertIn("not repeated", txt)                   # cached self-test (review N3)
        rc, txt = run(["run", "--mock", "--out", out, "--limit", "2", "--datasets", "humaneval", SMALL, MEDIUM])
        res = json.load(open(os.path.join(out, "results", "result.json")))
        self.assertNotIn(LARGE, res["summary"])
        self.assertTrue(any("not named in this run" in n for n in res["notes"]))

    def test_s4_interrupted_block_is_measured_again(self):
        out, rc, _ = self.mock_run("interrupt")
        p = os.path.join(out, "blocks", A.slug(MEDIUM), "block.json")
        b = json.load(open(p))
        b["complete"] = False
        json.dump(b, open(p, "w"))
        rc, txt = run(["run", "--mock", "--out", out, "--limit", "2", "--datasets", "humaneval"])
        self.assertEqual(txt.count("already complete, skipped"), 2)
        self.assertIn(f"{MEDIUM} (", txt)

    def test_s9_report_keeps_the_runs_rule(self):
        out, rc, _ = self.mock_run("rule", "--rule", "count")
        rc, txt = run(["report", out])
        res = json.load(open(os.path.join(out, "results", "result.json")))
        self.assertEqual(res["rule"], "count")

    def test_s8_s10_holm_column_and_self_describing_csv(self):
        out, rc, txt = self.mock_run("cols")
        self.assertIn("Holm p", txt)
        self.assertIn("TEST RUN", txt)
        head = open(os.path.join(out, "results", "per_task_energy.csv")).readline().strip().split(",")
        self.assertEqual(head[:5], ["config", "dataset", "task_id", "marginal_rail_j_count_rule", "solved_serial"])
        self.assertEqual(head[5:], ["energy_source", "energy_scope", "energy_rule", "idle_rule"])
        json.load(open(os.path.join(out, "results", "result.json")),
                  parse_constant=lambda c: self.fail(f"result.json holds {c}"))   # review N8

    def test_s11_scoring_errors_are_recorded_not_fatal(self):
        bdir = os.path.join(self.tmp, "score")
        os.makedirs(bdir)
        json.dump({"slug": "m", "datasets": ["humaneval"]}, open(os.path.join(bdir, "block.json"), "w"))
        with open(os.path.join(bdir, "m.humaneval.samples.jsonl"), "w") as f:
            for i in range(3):
                f.write(json.dumps({"task_id": f"HumanEval/{i}", "solution": "x"}) + "\n")
        with open(os.path.join(bdir, "m.humaneval.serial.jsonl"), "w") as f:
            f.write(json.dumps({"task_id": "HumanEval/0", "pass": True}))     # torn: no newline (review N13)

        class Boom:
            def sanitize(self, ds, tid, raw):
                if tid == "HumanEval/1":
                    raise RecursionError("strange answer")
                return raw

            def evaluate(self, ds, tid, sol):
                return {"task_id": tid, "dataset": ds, "pass": True, "base_status": "pass", "plus_status": "pass"}
        p, n = runner.score_block(Boom(), bdir)
        self.assertEqual((p, n), (2, 3))
        rows = [json.loads(x) for x in open(os.path.join(bdir, "m.humaneval.serial.jsonl"))]
        self.assertEqual(rows[1]["base_status"], "error")


class Rulings(Tmp):
    def test_repeats_run_reverse_order_and_report_spread(self):
        out, rc, txt = self.mock_run("abba", "--repeats", "2", limit="6")
        self.assertEqual(rc, 0)
        self.assertIn(f"[pass 2, 1/3] {LARGE}", txt)            # pass 2 runs the files in reverse order
        self.assertTrue(os.path.exists(os.path.join(out, "blocks", A.slug(SMALL) + "@2", "block.json")))
        res = json.load(open(os.path.join(out, "results", "result.json")))
        for f in MOCK_MODELS:
            self.assertEqual(res["files"][f]["passes"], 2)
            if res["summary"][f]["solves"]:
                self.assertIsNotNone(res["files"][f]["pass_spread"])
        self.assertIn("pass spread", txt)

    def test_energy_note_names_a_cheaper_file_the_solves_cannot_separate(self):
        summary = {"a": {"solves": 30, "jps": 10.0}, "b": {"solves": 29, "jps": 7.5}, "c": {"solves": 10, "jps": 1.0}}
        sizes = {"a": 2.0, "b": 1.6, "c": 0.5}
        hp = {("a", "b"): 0.6, ("a", "c"): 0.001, ("b", "c"): 0.002}
        get = lambda x, y: hp.get((x, y), hp.get((y, x)))  # noqa: E731
        n = S.energy_note({"pick": "a", "budget_gb": 2}, summary, sizes, get)
        self.assertEqual(n["file"], "b")
        self.assertAlmostEqual(n["saving"], 0.25)
        self.assertIsNone(S.energy_note({"pick": "a", "budget_gb": 1.5}, summary, sizes, get))  # b does not fit

    def test_bootstrap_interval(self):
        pt = {"r": {}, "x": {}}
        for i in range(60):
            pt["r"][("d", i)] = {"j": 1.0 + (i % 7) * 0.1, "solved": i % 3 != 0}
            pt["x"][("d", i)] = {"j": 2.0 * (1.0 + (i % 7) * 0.1), "solved": i % 3 != 0}
        lo, hi = A.bootstrap_ratio(pt, "x", "r")
        self.assertAlmostEqual(lo, 2.0, places=6)
        self.assertAlmostEqual(hi, 2.0, places=6)
        pt["x"] = {k: {"j": v["j"] * (1.5 if k[1] % 2 else 2.5), "solved": v["solved"]} for k, v in pt["r"].items()}
        lo, hi = A.bootstrap_ratio(pt, "x", "r")
        self.assertLess(lo, 2.0)
        self.assertGreater(hi, 2.0)

    def test_screening_note_and_threshold(self):
        self.assertLess(S.mcnemar_p(6, 0), 0.05)
        self.assertGreater(S.mcnemar_p(5, 0), 0.05)
        out = os.path.join(self.tmp, "screen")
        with mock.patch.object(T, "QUICK", {"humaneval": 3, "mbpp": 3}):
            rc, txt = run(["run", "--mock", "--out", out, "--datasets", "humaneval"])
        self.assertIn("Screening run on 3 tasks", txt)
        self.assertIn("at least 6 tasks", txt)


if __name__ == "__main__":
    unittest.main()
