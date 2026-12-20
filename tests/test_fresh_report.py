"""Synthetic reports in private paths. No model, grader or live meter required."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from examples.repeat_demo import lines, make_fixture, write  # noqa: E402
from joulepick import cli, report  # noqa: E402


def hashes(root):
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file()}


class FreshReport(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.run_dir = self.root / "private run[2]"
        self.target = self.root / "try 7"
        make_fixture(self.run_dir)
        for tag in ("A", "B"):
            lines(self.run_dir / "blocks" / tag / (tag + ".humaneval.serial.jsonl"),
                  [dict(task_id="HumanEval/" + str(i), **{"pass": True},
                        base_status="pass", plus_status="pass") for i in (0, 1)])

    def command(self, rc=0, target=None, *extra):
        stdout, stderr = io.StringIO(), io.StringIO()
        args = ["report", str(self.run_dir), "--budgets", "1", "--fresh-output", str(target or self.target)]
        with redirect_stdout(stdout), redirect_stderr(stderr):
            self.assertEqual(cli.main(args + list(extra)), rc)
        if rc:
            self.assertEqual(stdout.getvalue(), "")
            return None
        self.assertEqual(stderr.getvalue(), "")
        self.assertNotIn("private", stdout.getvalue())
        return json.loads(stdout.getvalue())

    def test_literal_paths_ignore_nearby_runs(self):
        make_fixture(self.root / "private run2")
        for path in (self.root / "private run2/blocks").glob("A*/power.jsonl"):
            lines(path, [dict(t=i + 0.5, w=w) for i, w in enumerate([1, 6, 6, 1])])
        with redirect_stdout(io.StringIO()):
            res = report.write_all(str(self.run_dir), budgets=(1,))
        self.assertEqual(res["summary"]["A"]["energy_j"], 100)
        self.assertEqual(res["picks"][0]["pick"], "B")

    def test_receipt_covers_all_files_and_never_overwrites(self):
        prior = self.run_dir / "results"
        prior.mkdir()
        (prior / "result.json").write_text("prior")
        before = hashes(self.run_dir)
        receipt = self.command()
        self.assertEqual(before, hashes(self.run_dir))
        ready = self.target / "results"
        completed = hashes(ready)
        self.assertEqual(receipt, {"status": "exported", "sha256sums_sha256": completed.pop("SHA256SUMS")})
        self.assertEqual(set(completed), {"result.json", "report.md", "per_file_summary.csv",
                                          "per_task_energy.csv", "picks.csv"})
        self.assertEqual(completed, {r[66:]: r[:64] for r in (ready / "SHA256SUMS").read_text().splitlines()})
        self.command(2)
        self.command(2, self.run_dir / "sandbox")
        self.assertEqual(before, hashes(self.run_dir))
        self.assertEqual(receipt["sha256sums_sha256"], hashes(ready)["SHA256SUMS"])

    def test_interruption_and_io_failure_do_not_complete_an_attempt(self):
        for i, (problem, code) in enumerate(((KeyboardInterrupt, 130), (OSError, 2))):
            target = self.root / str(i)
            with patch.object(report.json, "dump", side_effect=problem):
                self.command(code, target)
            self.assertFalse((target / "results").exists())
        self.command()

    def test_missing_or_deferred_session(self):
        for data in ({}, {"defer_scoring": True}):
            write(self.run_dir / "session.json", data)
            self.command(2)
            self.assertFalse(self.target.exists())

    def test_invalid_budgets_never_start_a_job(self):
        commands = (["run"], ["report", str(self.run_dir), "--fresh-output", str(self.target)],
                    ["repeat-report", str(self.run_dir), "--verdicts", "scores.json"])
        with patch.object(cli, "cmd_run") as run, patch.object(cli, "cmd_report") as export, \
                patch.object(cli, "cmd_repeats") as repeat, redirect_stderr(io.StringIO()):
            for command in commands:
                for value in ("", "6,,7", "6GiB", "4,", "4", "0", "-1", "inf", "nan", "6,6.0"):
                    args = command + ["--budgets", value]
                    if value == "4":
                        args.extend(["--budgets", "8"])
                    with self.subTest(args=args):
                        try:
                            code = cli.main(args)
                        except SystemExit as exc:
                            code = exc.code
                        self.assertEqual(code, 2)
            for job in run, export, repeat:
                job.assert_not_called()

    def test_distinct_thresholds_file_bytes_and_loaded_snapshot(self):
        for path in (self.run_dir / "blocks").glob("B*/block.json"):
            write(path, dict(json.loads(path.read_text()), size_loaded=2**31))
        with redirect_stdout(io.StringIO()):
            res = report.write_all(self.run_dir, budgets=(0.9999999, 1, 6.442450944))
        self.assertEqual([r["pick"] for r in res["picks"]], [None, "B", "B"])
        text = (self.run_dir / "results/report.md").read_text()
        for value in ("0.9999999 GB", "1 GB", "6.442450944 GB", "1000000000", "2147483648"):
            self.assertIn(value, text)
        for value in (None, 0, True, "100"):
            self.assertEqual(report.byte_count(value), "-")

    def test_zero_solves_keep_descriptive_order_without_evidence(self):
        for tag in ("A", "B"):
            lines(self.run_dir / "blocks" / tag / (tag + ".humaneval.serial.jsonl"),
                  [dict(task_id="HumanEval/" + str(i), **{"pass": False},
                        base_status="fail", plus_status="fail") for i in (0, 1)])
        self.command()
        folder = self.target / "results"
        pick = json.loads((folder / "result.json").read_text())["picks"][0]
        self.assertIsNotNone(pick["pick"])
        self.assertEqual(pick["label"], "withheld (zero solves)")
        self.assertIsNone(pick["energy_note"])
        for path in ("report.md", "picks.csv"):
            self.assertIn(pick["label"], (folder / path).read_text())
