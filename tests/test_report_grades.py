"""A missing grade and a recorded failure can look identical in the historical CSV."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from joulepick import analyze, runner  # noqa: E402
from examples.repeat_demo import lines, make_fixture  # noqa: E402


class ReportGradeTests(unittest.TestCase):
    def test_incomplete_verdicts_withhold_a_valid_label(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "trial"
            make_fixture(root)
            passed = {"dataset": "humaneval", "task_id": "HumanEval/0", "pass": True,
                      "base_status": "pass", "plus_status": "pass"}
            failed = {"dataset": "humaneval", "task_id": "HumanEval/1", "pass": False,
                      "base_status": "fail", "plus_status": "fail"}
            lines(root / "blocks/A/A.humaneval.serial.jsonl", [passed, failed])
            for change, doubtful in (({}, False), ({"plus_status": "timeout"}, False),
                                     ({"base_status": "pass"}, False), ({"plus_status": "error"}, True),
                                     ({"error": "ungraded"}, True), ({"pass": 0}, True),
                                     ({"pass": True}, True), ({"pass": None}, True)):
                with self.subTest(change=change):
                    verdict = dict(failed, **change)
                    if verdict["pass"] is None:
                        del verdict["pass"]
                    lines(root / "blocks/B/B.humaneval.serial.jsonl", [passed, verdict])
                    data = analyze.analyze(str(root), budgets=[1])
                    self.assertFalse(data["files"]["A"]["solves_doubtful"])
                    self.assertIs(data["files"]["B"]["solves_doubtful"], doubtful)
                    self.assertEqual(bool(data["files"]["B"]["warnings"]), doubtful)
                    if doubtful:
                        self.assertIn("B", data["picks"][0]["not_valid_because"])

    def test_ambiguous_task_grades_withhold_validity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "trial"
            make_fixture(root)
            passed = {"task_id": "HumanEval/0", "pass": True,
                      "base_status": "pass", "plus_status": "pass"}
            failed = {"task_id": "HumanEval/1", "pass": False,
                      "base_status": "fail", "plus_status": "fail"}
            lines(root / "blocks/A/A.humaneval.serial.jsonl", [passed, failed])
            for rows, problem in (
                ([passed, failed], None),
                ([passed, failed, failed], "duplicate"),
                ([passed, failed, dict(passed, task_id=failed["task_id"])], "duplicate"),
                ([passed, dict(failed, dataset="mbpp")], "conflicting datasets"),
                ([passed, dict(failed, dataset=None)], "conflicting datasets"),
                ([passed, failed, dict(failed, task_id="HumanEval/9")], "outside measured tasks"),
                ([passed, failed, {"task_id": []}], "invalid task IDs"),
                ([passed, failed, None], "invalid task IDs"),
            ):
                with self.subTest(records=rows):
                    lines(root / "blocks/B/B.humaneval.serial.jsonl", rows)
                    data = analyze.analyze(str(root), budgets=[1])
                    self.assertFalse(data["files"]["A"]["solves_doubtful"])
                    item = data["files"]["B"]
                    self.assertIs(item["solves_doubtful"], bool(problem))
                    self.assertEqual("B" in data["picks"][0]["not_valid_because"], bool(problem))
                    if problem:
                        self.assertIn(problem, " ".join(item["warnings"]))

    def test_damaged_grading_lines_are_visible_without_exposing_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "grades.serial.jsonl"
            first = {"task_id": "first", "pass": False}
            last = {"task_id": "last", "pass": True}
            for damaged in (b'{"error":"PRIVATE"', b'{"note":"\xff"}', b'{"pass":false,"pass":true}',
                            b'{"value": NaN}', b'{"value": Infinity}', b"[" * 2000):
                with self.subTest(damaged=damaged[:20]):
                    path.write_bytes(json.dumps(first).encode() + b"\r\n" + damaged + b"\n" +
                                     json.dumps(last).encode())
                    warnings = []
                    self.assertEqual(analyze.read_verdicts(path, warnings=warnings), [first, last])
                    self.assertEqual(len(warnings), 1)
                    self.assertIn("malformed grading lines: 1", warnings[0])
                    self.assertNotIn("PRIVATE", warnings[0])
            for separator in (b"\n", b"\r", b"\r\n"):
                path.write_bytes(separator.join((json.dumps(first).encode(), b"  ", json.dumps(last).encode())))
                warnings = []
                self.assertEqual(analyze.read_verdicts(path, warnings=warnings), [first, last])
                self.assertEqual(warnings, [])

    def test_resumed_append_cannot_erase_a_damaged_grade(self):
        passed = {"task_id": "HumanEval/0", "pass": True, "base_status": "pass", "plus_status": "pass"}
        final = dict(passed, task_id="HumanEval/1")

        class FixedGrades:
            def sanitize(self, dataset, task, answer):
                return None

            def evaluate(self, dataset, task, unused):
                calls.append(task)
                return final

        for ending in (b"", b'\n{"task_id":"HumanEval/1","pass":false,"note":"PRIVATE', b'\n{"note":"\xff'):
            with self.subTest(ending=ending), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp) / "run"
                make_fixture(root)
                lines(root / "blocks/A/A.humaneval.serial.jsonl", [passed, final])
                folder = root / "blocks/B"
                path = folder / "B.humaneval.serial.jsonl"
                original = json.dumps(passed).encode() + ending
                path.write_bytes(original)
                calls, output = [], io.StringIO()
                with redirect_stdout(output):
                    self.assertEqual(runner.score_block(FixedGrades(), str(folder)), (2, 2))
                self.assertEqual(calls, ["HumanEval/1"])
                self.assertTrue(path.read_bytes().startswith(original))
                self.assertEqual("malformed grading lines" in output.getvalue(), bool(ending))
                self.assertNotIn("PRIVATE", output.getvalue())
                result = analyze.analyze(str(root), budgets=[1])
                self.assertFalse(result["files"]["A"]["solves_doubtful"])
                self.assertIs(result["files"]["B"]["solves_doubtful"], bool(ending))
                self.assertEqual("B" in result["picks"][0]["not_valid_because"], bool(ending))
                self.assertNotIn("PRIVATE", str(result["files"]["B"]["warnings"]))
