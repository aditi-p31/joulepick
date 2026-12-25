"""joulepick's selection and energy code against P1's published results.

Level 1 runs always. Level 2 needs P1's raw logs: set JOULEPICK_P1_LOGS to the Zenodo package's results/
folder (doi:10.5281/zenodo.24016482); it is skipped otherwise.
"""
import io
import json
import os
import sys
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
from contextlib import redirect_stdout

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
from joulepick import p1check  # noqa: E402

LOGS = os.environ.get("JOULEPICK_P1_LOGS", "")


class P1Level1(unittest.TestCase):
    def test_picks_runners_up_p_values_and_ratio(self):
        with redirect_stdout(io.StringIO()):
            ok, checks = p1check.level1()
        bad = [c for c in checks if not c[3]]
        self.assertTrue(ok, f"mismatches: {bad}")
        self.assertEqual(len(checks), 1 + 15 + 2 + 2 + 1)


class SmallLevel2(unittest.TestCase):
    """Two real energy windows with a tiny replacement for the bundled reference."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.idle = self.root / "idle_baseline.jsonl"
        self.metrics = self.root / "small.humaneval.metrics.jsonl"
        self.power = self.root / "small.humaneval.power.jsonl"
        self.rows = [{"task_id": "A", "ts": 2, "wall_s": 1}, {"task_id": "B", "ts": 3, "wall_s": 1}]
        self.samples = [{"cpu_power": w, "gpu_power": 0, "ram_power": 0,
                         "timestamp": f"1970-01-01T00:00:0{i}.500Z"} for i, w in enumerate((1, 2, 3))]
        self.write(self.idle, self.samples[:1])
        self.write(self.metrics, self.rows)
        self.write(self.power, self.samples[1:])
        self.refs = {("humaneval", "A"): {"j": 1.0}, ("humaneval", "B"): {"j": 2.0}}

    @staticmethod
    def write(path, rows):
        path.write_text("".join(json.dumps(r) + "\n" for r in rows))

    def check(self):
        with patch.object(p1check, "P1_ROWS", 2), \
                patch.object(p1check, "load_bundled", return_value=({"small": self.refs}, {}, {})):
            return p1check.level2(self.root, verbose=False)

    def test_complete_panel(self):
        ok, info = self.check()
        self.assertTrue(ok, info)
        self.assertEqual(info, {"n": 2, "max_abs_diff_j": 0.0, "idle_w": 1.0, "missing": []})

    def test_literal_directory_name_does_not_read_a_different_panel(self):
        folder = self.root / "panel[1]"
        folder.mkdir()
        for p in (self.idle, self.metrics, self.power):
            p.rename(folder / p.name)
        self.root = folder
        self.assertTrue(self.check()[0])

    def test_duplicate_file_task_cannot_replace_a_missing_task(self):
        self.write(self.metrics, self.rows[:1])
        split = self.root / "metrics"
        split.mkdir()
        self.write(split / self.metrics.name, self.rows[:1])
        ok, info = self.check()
        self.assertFalse(ok)
        self.assertLess(info["n"], 2)
        self.assertIn(("small", "humaneval", "B"), info["missing"])

    def test_duplicate_row_inside_one_metrics_file(self):
        self.write(self.metrics, self.rows + self.rows[:1])
        ok, info = self.check()
        self.assertFalse(ok)
        self.assertIn(("small", "humaneval", "A"), info["missing"])

    def test_nonfinite_recomputed_or_reference_values(self):
        for value in (float("nan"), float("inf"), -float("inf")):
            with self.subTest(value=value), patch.object(p1check.E, "per_task_count",
                                                        return_value={"A": value, "B": 2.0}):
                self.assertFalse(self.check()[0])
        self.refs[("humaneval", "B")]["j"] = float("nan")
        self.assertFalse(self.check()[0])

    def test_nonfinite_raw_values_cannot_become_plausible_zeroes(self):
        self.refs[("humaneval", "A")]["j"] = 0.0
        self.write(self.power, [dict(self.samples[1], cpu_power=float("nan")), self.samples[2]])
        self.assertFalse(self.check()[0])
        self.write(self.power, self.samples[1:])
        self.write(self.metrics, [dict(self.rows[0], ts=float("nan")), self.rows[1]])
        self.assertFalse(self.check()[0])
        self.write(self.metrics, self.rows)
        self.refs[("humaneval", "A")]["j"] = 1.0
        self.write(self.idle, [self.samples[0], self.samples[0], dict(self.samples[0], cpu_power=float("nan"))])
        self.assertFalse(self.check()[0])

    def test_bad_raw_task_cannot_leave_a_matching_energy(self):
        for field in ("task_id", "ts", "wall_s"):
            for value in (True, None, [], " ", 10**400):
                with self.subTest(field=field, kind=type(value).__name__):
                    self.write(self.metrics, [dict(self.rows[0], **{field: value}), self.rows[1]])
                    self.assertFalse(self.check()[0])
            self.write(self.metrics, [{k: v for k, v in self.rows[0].items() if k != field}, self.rows[1]])
            self.assertFalse(self.check()[0])

    def test_bad_json_in_an_otherwise_valid_raw_file(self):
        for path in (self.idle, self.metrics, self.power):
            raw = path.read_bytes()
            for extra in (b'broken\n', b'\xff\n', b'[' * 200000):
                with self.subTest(path=path.name):
                    path.write_bytes(raw + extra)
                    self.assertFalse(self.check()[0])
            path.write_bytes(raw)
        raw = self.metrics.read_text()
        self.metrics.write_text(raw.replace('"wall_s": 1', '"wall_s": 2, "wall_s": 1'))
        self.assertFalse(self.check()[0])

    def test_raw_clock_reset_and_duplicates_do_not_survive_sorting(self):
        self.write(self.power, self.samples[:0:-1])
        self.assertFalse(self.check()[0])
        self.write(self.power, [dict(self.samples[1], cpu_power=1), *self.samples[1:]])
        self.assertFalse(self.check()[0])

    def test_order_is_per_capture_file_and_split_times_must_be_unique(self):
        other = self.root / "small.humaneval.power2.jsonl"
        self.write(self.power, self.samples[2:])
        self.write(other, self.samples[1:2])
        self.assertTrue(self.check()[0])
        self.write(other, [self.samples[1], dict(self.samples[2], cpu_power=1)])
        self.assertFalse(self.check()[0])

    def test_reject_duplicate_reference_row_before_dict_overwrite(self):
        (self.root / "p1_per_task_energy.csv").write_text(
            "config,dataset,task_id,marginal_rail_j_count_rule,solved_serial\n" +
            "small,humaneval,A,1.0,1\n" * 2)
        with patch.object(p1check, "DATA", self.root), self.assertRaisesRegex(ValueError, "duplicate"):
            p1check.load_bundled()


@unittest.skipUnless(LOGS and os.path.isdir(LOGS), "set JOULEPICK_P1_LOGS to P1's results/ folder")
class P1Level2(unittest.TestCase):
    def test_raw_logs_reproduce_all_per_task_energies(self):
        with redirect_stdout(io.StringIO()):
            ok, info = p1check.level2(LOGS)
        self.assertTrue(ok, info)
        self.assertEqual(info["n"], 13008)
        self.assertLess(info["max_abs_diff_j"], 1e-5)


if __name__ == "__main__":
    unittest.main()
