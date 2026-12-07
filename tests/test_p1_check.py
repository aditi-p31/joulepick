"""joulepick's selection and energy code against P1's published results.

Level 1 runs always. Level 2 needs P1's raw logs: set JOULEPICK_P1_LOGS to the Zenodo package's results/
folder (doi:10.5281/zenodo.24016482); it is skipped otherwise.
"""
import io
import os
import sys
import unittest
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
