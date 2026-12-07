"""End to end without a model or a power meter: the stand-in Ollama server and simulated energy.

Generation, logging, serial EvalPlus scoring, energy, picks and every output file are the real code.
"""
import csv
import glob
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
from joulepick import cli, report  # noqa: E402
from joulepick.mockollama import MOCK_MODELS  # noqa: E402

SMALL, MEDIUM, LARGE = list(MOCK_MODELS)


def run(argv):
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = cli.main(argv)
    return rc, buf.getvalue()


def busy_s(out, tag):
    """Seconds the mock spent answering this file's tasks, as it reports them (total_duration_ns). On a slow
    machine each answer takes longer than delay_s, and the simulated energy grows with it."""
    sl = tag.replace(":", "_").replace("/", "_")
    secs = 0.0
    for p in glob.glob(os.path.join(out, "blocks", sl, "*.metrics.jsonl")):
        with open(p) as f:
            secs += sum(json.loads(line)["total_duration_ns"] / 1e9 for line in f if line.strip())
    return secs


class MockRun(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="joulepick-test-")
        cls.out = os.path.join(cls.tmp, "power")
        cls.rc, cls.txt = run(["run", "--mock", "--out", cls.out, "--limit", "6", "--reference", MEDIUM])
        cls.res = json.load(open(os.path.join(cls.out, "results", "result.json")))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_completes_and_prints_the_tables(self):
        self.assertEqual(self.rc, 0)
        self.assertIn("Pick per listed-size budget", self.txt)
        self.assertIn("idle baseline 3.00 W subtracted", self.txt)

    def test_output_files_have_p1_columns(self):
        r = os.path.join(self.out, "results")
        with open(os.path.join(r, "per_task_energy.csv")) as f:
            rows = list(csv.reader(f))
        self.assertEqual(rows[0], report.PER_TASK_COLS + report.PER_TASK_EXTRA)
        self.assertEqual(rows[1][5:], ["mock", "simulated", "dt", "pooled"])
        self.assertEqual(len(rows) - 1, 3 * 12)                      # 3 files x (6 + 6) tasks
        with open(os.path.join(r, "per_file_summary.csv")) as f:
            rows = list(csv.reader(f))
        self.assertEqual(rows[0], report.PER_FILE_COLS)
        self.assertEqual(len(rows) - 1, 3 * 2)
        for name in ("picks.csv", "report.md", "result.json"):
            self.assertTrue(os.path.exists(os.path.join(r, name)))

    def test_energy_matches_simulated_power(self):
        # marginal energy of a file is busy watts x the seconds the mock was busy, and never below zero
        for tag, m in MOCK_MODELS.items():
            s = self.res["summary"][tag]
            secs = busy_s(self.out, tag)
            self.assertGreaterEqual(secs, 0.99 * m["delay_s"] * s["n"])
            want = m["busy_w"] * secs
            self.assertLess(abs(s["energy_j"] / want - 1), 0.10, (tag, s["energy_j"], want))
        e = {t: self.res["summary"][t]["energy_j"] for t in MOCK_MODELS}
        self.assertLess(e[SMALL], e[LARGE])

    def test_solves_follow_the_scorer_and_picks_follow_the_rule(self):
        s = self.res["summary"]
        for row in self.res["picks"]:
            fits = [t for t in s if self.res["files"][t]["listed_gb"] <= row["budget_gb"]]
            if not fits:
                self.assertIsNone(row["pick"])
                continue
            best = max(fits, key=lambda t: (s[t]["solves"], -s[t]["jps"]))
            self.assertEqual(row["pick"], best)
        self.assertAlmostEqual(self.res["ratios"][MEDIUM], 1.0)

    def test_resume_skips_complete_blocks(self):
        rc, txt = run(["run", "--mock", "--out", self.out, "--limit", "6", "--reference", MEDIUM])
        self.assertEqual(rc, 0)
        self.assertEqual(txt.count("already complete, skipped"), 3)

    def test_other_settings_refused_in_same_folder(self):
        with self.assertRaises(SystemExit):
            run(["run", "--mock", "--out", self.out, "--limit", "5"])

    def test_report_recomputes_with_block_idle(self):
        rc, txt = run(["report", self.out, "--idle", "block", "--reference", SMALL])
        self.assertEqual(rc, 0)
        self.assertIn(f"vs {SMALL}", txt)


class MockCounterRun(unittest.TestCase):
    def test_counter_path(self):
        tmp = tempfile.mkdtemp(prefix="joulepick-test-")
        try:
            out = os.path.join(tmp, "counter")
            rc, txt = run(["run", "--mock", "counter", "--out", out, "--limit", "4", "--datasets", "humaneval"])
            self.assertEqual(rc, 0)
            res = json.load(open(os.path.join(out, "results", "result.json")))
            self.assertEqual(res["kind"], "counter")
            for tag, m in MOCK_MODELS.items():
                s = res["summary"][tag]
                secs = busy_s(out, tag)
                self.assertGreaterEqual(secs, 0.99 * m["delay_s"] * s["n"])
                want = m["busy_w"] * secs
                self.assertLess(abs(s["energy_j"] / want - 1), 0.10, (tag, s["energy_j"], want))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class NoDownloads(unittest.TestCase):
    def test_missing_model_is_refused_without_pull(self):
        tmp = tempfile.mkdtemp(prefix="joulepick-test-")
        try:
            with self.assertRaises(SystemExit) as cm:
                run(["run", "--mock", "--out", os.path.join(tmp, "x"), "--limit", "2", "not-a-model:7b"])
            self.assertIn("ollama pull not-a-model:7b", str(cm.exception))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
