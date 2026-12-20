"""Synthetic reports in private paths. No model, grader or live meter required."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from examples.repeat_demo import lines, make_fixture, write  # noqa: E402
from joulepick import cli, report, repeats  # noqa: E402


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

    def paired(self, *options, ok=False):
        csv_path = self.target / "results" / "per_task_energy.csv"
        script = Path(__file__).resolve().parents[1] / "examples" / "paired_csv.py"
        proc = subprocess.run([sys.executable, "-ISB", str(script), str(csv_path), "A", "B", "2", *options],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0 if ok else 2, proc.stderr)
        self.assertNotIn(str(self.root), proc.stdout + proc.stderr)
        if ok:
            self.assertEqual(proc.stderr, "")
            return json.loads(proc.stdout)
        self.assertEqual(proc.stdout, "")
        self.assertTrue(proc.stderr)

    def test_handoff_checks_content_even_when_totals_match(self):
        receipt = self.root / "trusted receipt.json"
        receipt.write_text(json.dumps(self.command()))
        ready = self.target / "results"
        args = ("--receipt", str(receipt))
        before = hashes(ready)
        clean = self.paired(*args, ok=True)
        self.assertIs(clean.pop("receipt_checked"), True)
        self.assertIs(clean["mock_meter_reported"], True)
        self.assertEqual(clean["score_coverage"], "report_counts_match")
        self.assertNotIn("private_csv_lines", clean)
        self.assertIn("private_csv_lines", self.paired(*args, "--locations", ok=True))
        self.assertEqual(hashes(ready), before)
        csv_path = ready / "per_task_energy.csv"
        original = csv_path.read_bytes()
        csv_path.write_bytes(original.replace(b"HumanEval/0", b"HumanEval/200"))
        self.assertNotEqual(original, csv_path.read_bytes())
        # Aggregate checks alone cannot see this substitution in both configs.
        self.assertEqual(self.paired("--result", str(ready / "result.json"), ok=True), clean)
        self.paired(*args)
        manifest = ready / "SHA256SUMS"
        manifest.write_bytes(manifest.read_bytes().replace(before[csv_path.name].encode(),
                                                         hashlib.sha256(csv_path.read_bytes()).hexdigest().encode()))
        self.paired(*args)

    def test_idle_subtraction_can_make_one_counter_task_negative(self):
        session = json.loads((self.run_dir / "session.json").read_text())
        session["sampler"].update(kind="counter", source="mockctr")
        write(self.run_dir / "session.json", session)
        for folder in (self.run_dir / "blocks").iterdir():
            block = json.loads((folder / "block.json").read_text())
            block.update(measurement_id=repeats.measurement_id(session), size_vram=10, size_loaded=10)
            write(folder / "block.json", block)
            # At 10 W idle the two one-second intervals contribute -1 J and 21 J.
            lines(folder / "power.jsonl", [dict(t=t, e_mj=1000 * j) for t, j in enumerate([0, 10, 19, 50, 60])])
        receipt = self.root / "receipt.json"
        receipt.write_text(json.dumps(self.command()))
        ready = self.target / "results"
        csv_path = ready / "per_task_energy.csv"
        data = csv_path.read_text()
        self.assertIn(",-1.000000,", data)
        for flag, path in (("--receipt", receipt), ("--result", ready / "result.json")):
            res = self.paired(flag, str(path), ok=True)
            self.assertEqual(res["a"]["joules_per_solve"], 10.0)
            self.assertEqual(res["below_idle_tasks"], {"a": 1, "b": 1})
        # A counter still needs positive total energy. Power rows cannot be signed.
        for invalid in (data.replace("21.000000", "1.000000"), data.replace("mockctr", "mock")):
            csv_path.write_text(invalid)
            self.paired("--csv-only")

    def test_receipt_checks_each_file_and_requires_original_receipt(self):
        receipt = self.root / "receipt.json"
        data = self.command()
        receipt.write_text(json.dumps(data))
        args = ("--receipt", str(receipt))
        ready = self.target / "results"
        for path in ready.iterdir():
            with self.subTest(path.name):
                original = path.read_bytes()
                path.write_bytes(original + b" ")
                self.paired(*args)
                path.write_bytes(original)
        self.paired(*args, "--csv-only")
        self.paired(*args, "--result", str(ready / "result.json"))
        for raw in ("", "{}", "[]", "null", json.dumps(dict(data, status="failed")),
                    '{"status":"failed",' + json.dumps(data)[1:], json.dumps(data) + " " * 4096,
                    json.dumps(data) + json.dumps(data)):
            receipt.write_text(raw)
            self.paired(*args)
        receipt.write_text(json.dumps(data))
        (ready / "report.md").unlink()
        self.paired(*args)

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
