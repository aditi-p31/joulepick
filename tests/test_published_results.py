"""Offline checks on the bundled paper data and its compact derived JSON."""
import csv
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from joulepick import cli, p1check
from joulepick.published import SHA256, published_results


class PublishedResultsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.snapshot = published_results()
        cls.files = {row["config"]: row for row in cls.snapshot["files"]}

    def test_frozen_example_and_citation(self):
        saved = json.loads((Path(__file__).parents[1] / "examples/published/published_results.json").read_text())
        self.assertEqual(saved, self.snapshot)
        self.assertEqual(saved["source"]["author"], "Aditi Patodiya")
        self.assertIn("/by/4.0/", saved["source"]["data_license"])
        self.assertIn("pooled idle", saved["scope"]["energy"])

    def test_command_matches_snapshot_without_text_messages(self):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            self.assertEqual(cli.main(["p1-check", "--json"]), 0)
        self.assertEqual(json.loads(out.getvalue()), self.snapshot)
        self.assertEqual(self.snapshot["schema"], "joulepick.published.v1")
        self.assertEqual(err.getvalue(), "")
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["p1-check"]), 0)
        self.assertIn("P1 CHECK PASS", out.getvalue())

    def test_do_not_report_unverified_inputs_or_mix_in_logs(self):
        with patch.object(p1check, "level1", return_value=(False, [])), \
                redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            self.assertEqual(cli.main(["p1-check", "--json"]), 1)
        self.assertIn("cannot confirm", err.getvalue())
        self.assertEqual(out.getvalue(), "")
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as bad:
            cli.main(["p1-check", "--json", "--logs", "not-used"])
        self.assertEqual(bad.exception.code, 2)

    def test_all_24_sums_independently_in_decimal(self):
        panel = {}
        with (Path(p1check.DATA) / "p1_per_task_energy.csv").open(newline="") as handle:
            for r in csv.DictReader(handle):
                tasks = panel.setdefault(r["config"], {})
                task = (r["dataset"], r["task_id"])
                self.assertNotIn(task, tasks)
                tasks[task] = (Decimal(r["marginal_rail_j_count_rule"]), int(r["solved_serial"]))
        sizes = json.loads((Path(p1check.DATA) / "p1_listed_gb.json").read_text())["listed_gb"]
        self.assertEqual(len(panel), 24)
        self.assertEqual(set(self.files), set(panel))
        same_tasks = set(next(iter(panel.values())))
        self.assertEqual(len(same_tasks), 542)
        for name, tasks in panel.items():
            row = self.files[name]
            self.assertEqual(set(tasks), same_tasks)
            self.assertEqual((row["tasks"], row["listed_gb"]), (542, sizes[name]))
            total = sum(e for e, _ in tasks.values())
            solved = sum(s for _, s in tasks.values())
            self.assertEqual(row["solved"], solved)
            self.assertEqual(Decimal(str(row["marginal_rail_j"])), total)
            self.assertEqual(row["j_per_attempt"], float(round(total / 542, 4)))
            self.assertEqual(row["j_per_solved"], float(round(total / solved, 4)))

    def test_five_comparisons_against_paper_table_ii(self):
        rows = self.snapshot["budgets"]
        self.assertEqual([r["budget_gb"] for r in rows], [0.5, 1, 2, 4, 8])
        self.assertEqual([self.files[r["pick"]]["solved"] for r in rows], [232, 316, 366, 388, 403])
        self.assertEqual([round(self.files[r["pick"]]["j_per_solved"], 1) for r in rows],
                         [41.3, 39.3, 69.4, 187.0, 183.1])
        self.assertEqual([r["solve_lead"] for r in rows],
                         ["unresolved", "unresolved", "significant", "unresolved", "unresolved"])
        self.assertLess(rows[2]["p_holm"], 0.001)
        self.assertLess(rows[3]["p_raw"], 0.05)
        self.assertGreater(rows[3]["p_holm"], 0.05)

    def test_refuse_changed_panel_size_or_reference(self):
        with tempfile.TemporaryDirectory() as path:
            for name in SHA256:
                original = (Path(p1check.DATA) / name).read_bytes()
                target = Path(path) / name
                target.write_bytes(original + b" ")
                with patch.object(p1check, "DATA", path), self.assertRaisesRegex(ValueError, name):
                    published_results()
                target.write_bytes(original)

    def test_refuse_changed_selection_logic(self):
        with patch.object(p1check, "level1", return_value=(False, [])):
            with self.assertRaisesRegex(ValueError, "did not reproduce"):
                published_results()


if __name__ == "__main__":
    unittest.main()
