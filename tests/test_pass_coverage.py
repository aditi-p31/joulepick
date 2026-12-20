"""Legacy energy panels must not mix single-task fragments with complete passes."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from examples.repeat_demo import lines, make_fixture, write  # noqa: E402
from joulepick import analyze  # noqa: E402


class PassCoverage(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "run"
        make_fixture(self.root)
        self.block = self.root / "blocks/A@2"
        for name in ("A", "B"):
            grades = [dict(task_id=f"HumanEval/{i}", base_status="pass", plus_status="pass",
                           **{"pass": True}) for i in range(2)]
            lines(self.root / f"blocks/{name}/{name}.humaneval.serial.jsonl", grades)

    def report(self):
        return analyze.analyze(str(self.root), budgets=[1])

    def assertHeld(self):
        res = self.report()
        self.assertEqual(res["files"]["A"]["passes"], 1)
        self.assertFalse(res["files"]["A"]["passes_complete"])
        self.assertTrue(res["files"]["B"]["passes_complete"])
        self.assertEqual(res["picks"][0]["not_valid_because"], ["A"])
        self.assertEqual(res["picks"][0]["label"], "not valid: see flags")
        self.assertIsNone(res["picks"][0]["energy_note"])
        self.assertEqual({r["config"]: r["complete"] for r in res["dataset_rows"]},
                         {"A.humaneval": False, "B.humaneval": True})

    def test_metrics_must_match_first_pass(self):
        p = self.block / "A.humaneval.metrics.jsonl"
        a, b = map(json.loads, p.read_text().splitlines())
        for rows in ([a], [a, a], [a, dict(b, task_id="HumanEval/5")], [a, dict(b, dataset="mbpp")]):
            with self.subTest(rows=rows):
                lines(p, rows)
                self.assertHeld()
        lines(p, [b, a])
        res = self.report()
        self.assertEqual(res["files"]["A"]["passes"], 2)
        self.assertTrue(all(r["complete"] for r in res["dataset_rows"]))

    def test_interrupted_or_inconsistent_repeats(self):
        p = self.block / "block.json"
        block = json.loads(p.read_text())
        for changes in ({"pass": 3}, {"pass": False}, {"complete": False}, {"digest": "other"},
                        {"measurement_id": "other"}, {"n_tasks": 1}):
            with self.subTest(changes=changes):
                write(p, {**block, **changes})
                self.assertHeld()
        write(p, {**block, "pass": 1})
        res = self.report()
        self.assertIn("A", res["excluded"])
        self.assertEqual(res["picks"][0]["not_valid_because"], ["A"])

    def test_matching_counts_across_passes_can_hide_unpaired_files(self):
        for name in ("A", "A@2"):
            for path in (self.root / "blocks" / name).glob("*.jsonl"):
                path.write_text(path.read_text().replace("HumanEval/1", "HumanEval/4"))
        with self.assertRaisesRegex(SystemExit, "did not measure the same tasks"):
            self.report()

    def test_invalid_plan(self):
        p = self.root / "session.json"
        session = json.loads(p.read_text())
        for repeats in (None, "2", 0, False):
            write(p, dict(session, repeats=repeats))
            with self.assertRaisesRegex(SystemExit, "positive integer repeat count"):
                self.report()
