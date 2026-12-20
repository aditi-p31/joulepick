"""Every grade used by the all-pairs correction must be trustworthy."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from joulepick import analyze  # noqa: E402
from examples.repeat_demo import lines, write  # noqa: E402


def make_run(root, case):
    # A vs B has six discordant tasks. Whether B vs C has six or seven
    # discordant tasks moves A vs B across the 0.05 adjusted threshold.
    sizes = {"A": 0.5, "B": 1.0, "C": 2.0}
    if case == "unknown-size":
        sizes["C"] = None
    files = {tag: {"digest": "mock-" + tag, "listed_gb": size} for tag, size in sizes.items()}
    write(root / "session.json", {
        "files": files, "models_order": list(files), "repeats": 1,
        "analysis": {"rule": "dt", "idle": "pooled"},
        "sampler": {"source": "mock", "kind": "power", "scope": "simulated", "interval_ms": 1000},
        "settings": {"suite": "synthetic", "n_tasks": 15, "datasets": ["humaneval"], "limit": 0}})
    for tag, solved in (("A", 15), ("B", 9), ("C", 3)):
        folder = root / "blocks" / tag
        folder.mkdir(parents=True)
        write(folder / "block.json", dict(files[tag], tag=tag, slug=tag, datasets=["humaneval"],
                                          complete=True, n_tasks=15, t_idle=[0, 0.9]))
        watts = 6 if tag == "B" else 21
        power = [{"t": i + 0.5, "w": watts if 0 < i <= 15 else 1} for i in range(17)]
        lines(folder / "power.jsonl", [] if case == "excluded" and tag == "C" else power)
        jobs = [{"task_id": "HumanEval/" + str(i), "dataset": "humaneval"} for i in range(15)]
        metrics = [dict(job, ts=2 + i, wall_s=1, load_duration_ns=0) for i, job in enumerate(jobs)]
        if tag == "C" and case == "retry":
            metrics[0]["retried"] = True
        lines(folder / (tag + ".humaneval.metrics.jsonl"), metrics)
        lines(folder / (tag + ".humaneval.samples.jsonl"), [dict(job, solution="inert") for job in jobs])
        grades = []
        for i, job in enumerate(jobs):
            status = "pass" if i < solved else "fail"
            grades.append({**job, "pass": i < solved, "base_status": status, "plus_status": status})
        path = folder / (tag + ".humaneval.serial.jsonl")
        if tag == "C" and case in ("missing", "resumed", "unknown-size", "excluded"):
            grades.pop(2)
        lines(path, grades)
        if tag == "C" and case == "resumed":
            with path.open("a") as f:
                f.write('{"task_id":"HumanEval/2","pass":true\n')
                f.write(json.dumps(dict(grades[-1], task_id="HumanEval/2")) + "\n")


class HolmTests(unittest.TestCase):
    def check(self, case):
        with tempfile.TemporaryDirectory() as tmp:
            make_run(Path(tmp), case)
            return analyze.analyze(tmp, budgets=[0.25, 0.5, 1, 2], sensitivity=False)

    def test_missing_or_damaged_grade_above_budget(self):
        for case in ("missing", "resumed", "unknown-size"):
            with self.subTest(case=case):
                result = self.check(case)
                self.assertTrue(result["files"]["C"]["solves_doubtful"])
                none, single, small, large = result["picks"]
                self.assertEqual(none["label"], "no file fits")
                self.assertEqual(single["label"], "only file that fits")
                for row in (small, large):
                    self.assertEqual(row["not_valid_because"], ["C"])
                    self.assertEqual(row["label"], "not valid: see flags")
                    self.assertIsNone(row["energy_note"])
                    self.assertIsNone(row["p_holm_all_pairs"])
                    self.assertEqual(row["p_raw"], 0.03125)

    def test_unaffected_grades_keep_the_adjusted_comparison(self):
        for case in ("complete", "retry"):
            with self.subTest(case=case):
                result = self.check(case)
                row = result["picks"][2]
                self.assertEqual(bool(result["files"]["C"]["warnings"]), case == "retry")
                self.assertEqual(row["p_holm_all_pairs"], 0.0625)
                self.assertEqual(row["label"], "lead unresolved")
                self.assertEqual(row["energy_note"]["file"], "B")

    def test_excluded_file_only_affects_budgets_where_it_fits(self):
        result = self.check("excluded")
        self.assertIn("C", result["excluded"])
        self.assertNotIn("C", result["summary"])
        small, large = result["picks"][2:]
        self.assertEqual(small["label"], "significant lead")
        self.assertEqual(small["not_valid_because"], [])
        self.assertEqual(small["p_holm_all_pairs"], 0.03125)
        self.assertEqual(large["not_valid_because"], ["C"])
