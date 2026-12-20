"""Offline checks of the two-config CSV example."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "examples" / "paired_csv.py"
BASE = "config,dataset,task_id,marginal_rail_j_count_rule,solved_serial"
EXTRA = ",energy_source,energy_scope,energy_rule,idle_rule"
A, B = "PRIVATE_A", "PRIVATE_B"
ROWS = [A + ",ds,PRIVATE_1,6,1", A + ",ds,PRIVATE_2,4,0",
        B + ",ds,PRIVATE_2,6,1", B + ",ds,PRIVATE_1,14,0"]


class PairedCsvTests(unittest.TestCase):
    def read(self, rows, expected=2, names=(A, B), header=BASE, invalid=False, options=()):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "PRIVATE table.csv"
            path.write_text("\n".join([header] + rows), encoding="utf-8")
            p = subprocess.run([sys.executable, "-ISB", str(SCRIPT), str(path), *names, str(expected), *options],
                               capture_output=True, text=True, timeout=10)
        self.assertNotIn("PRIVATE", p.stdout + p.stderr)
        self.assertEqual(p.returncode, 2 if invalid else 0, p.stderr)
        if invalid:
            self.assertFalse(p.stdout)
            self.assertTrue(p.stderr)
        else:
            return json.loads(p.stdout)

    def test_equal_totals_can_hide_different_solved_tasks(self):
        result = self.read(ROWS)
        self.assertEqual(result["scope"], "descriptive_only")
        self.assertEqual((result["only_a_solved"], result["only_b_solved"]), (1, 1))
        self.assertEqual(result["a"], {"solved": 1, "joules_per_solve": 10})
        self.assertEqual(result["b_over_a_joules_per_solve"], 2)
        self.assertFalse(result["meter_fields_present"])
        self.assertFalse(result["paired_counts_checked"])
        self.assertEqual(result["score_coverage"], "unknown_csv_only")
        self.assertEqual(result, self.read(ROWS[::-1]))

    def test_zero_solves(self):
        result = self.read([ROWS[0][:-1] + "0", *ROWS[1:]])
        self.assertIsNone(result["a"]["joules_per_solve"])
        self.assertIsNone(result["b_over_a_joules_per_solve"])

    def test_consistent_meter(self):
        rows = [row + ",mock,simulated,dt,pooled" for row in ROWS]
        self.read(rows, header=BASE + EXTRA, invalid=True)
        options = ("--csv-only",)
        result = self.read(rows, header=BASE + EXTRA, options=options)
        self.assertTrue(result["mock_meter_reported"])
        self.assertEqual(result["score_coverage"], "unknown_csv_only")
        for old, new in (("mock", "mockctr"), ("simulated", "rails"), ("dt", "count"), ("pooled", "block")):
            changed = rows[:-1] + [rows[-1].replace(old, new)]
            self.read(changed, header=BASE + EXTRA, invalid=True, options=options)
        for source in ("macmon", "other"):
            self.read([r.replace("mock", source) for r in rows], header=BASE + EXTRA,
                      invalid=True, options=options)

    def report_fixture(self):
        rows = [row + ",mock,simulated,dt,pooled" for row in ROWS]
        data = {"kind": "power", "scope": "rails", "rule": "dt", "idle_mode": "pooled",
                "session": {"repeats": 1, "settings": {"n_tasks": 2}, "sampler": {"source": "mock", "kind": "power"}},
                "files": {name: {"slug": name, "solves_doubtful": False, "warnings": [], "passes": 1} for name in (A, B)},
                "summary": {name: {"n": 2, "solves": 1, "energy_j": j} for name, j in ((A, 10), (B, 20))},
                "dataset_rows": [{"config": name + ".ds", "dataset": "ds", "complete": True,
                                  "n_tasks": 2, "n_scored": 2, "pass1_plus": 0.5} for name in (A, B)]}
        return rows, data

    def test_private_csv_locations_use_physical_lines_by_task(self):
        rows, data = self.report_fixture()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "PRIVATE.json"
            options = ("--result", str(path))
            path.write_text(json.dumps(data))
            # Insert an unrelated record to ensure these are actual file positions.
            rows.insert(1, "other,ds,t,1,0,mock,simulated,dt,pooled")
            plain = self.read(rows, header=BASE + EXTRA, options=options)
            seen = self.read(rows, header=BASE + EXTRA, options=options + ("--locations",))
            self.assertEqual(seen.pop("private_csv_lines"), {"only_a_solved": [[2, 6]], "only_b_solved": [[4, 5]]})
            self.assertEqual(seen, plain)
            self.assertNotIn("private_csv_lines", plain)
            self.read(rows, header=BASE + EXTRA, options=("--csv-only", "--locations"), invalid=True)
            data["scope"] = "nonsense"
            path.write_text(json.dumps(data))
            self.read(rows, header=BASE + EXTRA, options=options + ("--locations",), invalid=True)

    def test_report_pair_counts_by_role_at_every_budget(self):
        rows, data = self.report_fixture()
        # B solves both and A solves only task one.
        rows[3] = rows[3].replace(",14,0,", ",14,1,")
        data["summary"][B]["solves"] = 2
        data["dataset_rows"][1]["pass1_plus"] = 1.0
        match = {"pick": B, "runner_up": A, "pick_only": 1, "runner_only": 0}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "PRIVATE.json"

            def check(picks, names=(A, B), invalid=False):
                path.write_text(json.dumps(dict(data, picks=picks)))
                return self.read(rows, names=names, header=BASE + EXTRA,
                                 options=("--result", str(path)), invalid=invalid)

            partial = [{"pick": B, "runner_up": None, "pick_only": None, "runner_only": None},
                       dict(match, runner_up="PRIVATE_C", pick_only=2)]
            self.assertFalse(check(partial)["paired_counts_checked"])
            for names in ((A, B), (B, A)):
                result = check(partial + [match, match], names)
                self.assertTrue(result["paired_counts_checked"])
                self.assertEqual(result["only_a_solved"], int(names[0] == B))
                for edit in ({"pick_only": 0}, {"runner_only": 1}, {"pick_only": True},
                             {"runner_only": 0.0}, {"pick_only": None}):
                    check([match, dict(match, **edit)], names, invalid=True)
                check([{"pick": B, "runner_up": A}], names, invalid=True)
            check({}, invalid=True)

    def test_explicit_pass_completeness_must_agree_with_counts(self):
        rows, data = self.report_fixture()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "PRIVATE.json"
            for value in (True, False, None, 1, "false"):
                with self.subTest(value=value):
                    data["files"][B]["passes_complete"] = value
                    path.write_text(json.dumps(data))
                    self.read(rows, header=BASE + EXTRA, options=("--result", str(path)),
                              invalid=value is not True)

    def test_report_counts_and_warnings(self):
        rows, data = self.report_fixture()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "PRIVATE.json"
            options = ("--result", str(path))
            path.write_text(json.dumps(data))
            result = self.read(rows, header=BASE + EXTRA, options=options)
            self.assertEqual(result["score_coverage"], "report_counts_match")
            self.assertFalse(result["paired_counts_checked"])
            for target, key, value in ((data["files"][B], "solves_doubtful", True),
                                       (data["files"][A], "warnings", ["PRIVATE"]),
                                       (data["files"][A], "passes", 2),
                                       (data["summary"][B], "energy_j", 20.01),
                                       (data["summary"][B], "solves", True),
                                       (data["session"]["settings"], "n_tasks", 3),
                                       (data, "rule", "count"), (data, "kind", "counter"),
                                       (data["dataset_rows"][1], "n_scored", 1),
                                       (data["dataset_rows"][1], "pass1_plus", 1)):
                old = target[key]
                target[key] = value
                path.write_text(json.dumps(data))
                self.read(rows, header=BASE + EXTRA, invalid=True, options=options)
                target[key] = old
            for bad in ('{"kind":"power",' + json.dumps(data)[1:], '{"private":', '{}'):
                path.write_text(bad)
                self.read(rows, header=BASE + EXTRA, invalid=True, options=options)

    def test_complete_pairs_only(self):
        self.read(ROWS, names=(A, A), invalid=True)
        self.read(ROWS, expected=3, invalid=True)
        self.read(ROWS, header=BASE + ",config", invalid=True)
        for last in (ROWS[2], ROWS[3].replace("ds", "other"), ROWS[3] + ",extra", ""):
            self.read(ROWS[:-1] + [last], invalid=True)

    def test_numeric_validation(self):
        for value in ("-1,1", "nan,1", "inf,0", "0,True", "1,2", "1,"):
            self.read([ROWS[0].replace("6,1", value), *ROWS[1:]], invalid=True)
        self.read([r.replace(",6,", ",0,").replace(",4,", ",0,") for r in ROWS], invalid=True)
