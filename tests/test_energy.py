"""Known answers for the energy rules, on synthetic logs."""
import json
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
from joulepick import analyze as A, energy as E, power as P  # noqa: E402


class CountRule(unittest.TestCase):
    def test_count_rule_first_window_wins_and_idle_clipped(self):
        # 1 Hz samples at t = 0..9; power 5 W, idle 2 W; sample at t=3 sits in both windows
        power = [(float(t), 5.0) for t in range(10)]
        power[6] = (6.0, 1.0)                    # below idle: contributes 0, not -1
        mets = [{"task_id": "A", "ts": 3.0, "wall_s": 2.0},   # [1, 3]: samples 1, 2, 3
                {"task_id": "B", "ts": 7.0, "wall_s": 4.0}]   # [3, 7]: 3 is taken, so 4, 5, 6, 7
        got = E.per_task_count(power, mets, 2.0, 1.0)
        self.assertAlmostEqual(got["A"], 3 * 3.0)
        self.assertAlmostEqual(got["B"], 3 * 3.0 + 0.0)

    def test_dt_rule_on_jittered_grid(self):
        # constant 3 W above idle in 40 windows of 2 to 6 s on a jittered 0.209 s grid (a cadence seen in P1's power logs)
        rng = random.Random(7)
        power, t = [], 1000.0
        for _ in range(4000):
            t += 0.209 + rng.uniform(-0.004, 0.004)
            power.append((t, 3.5))
        mets, a = [], 1003.0
        for k in range(40):
            w = rng.uniform(2, 6)
            mets.append({"task_id": f"T{k}", "ts": a + w, "wall_s": w})
            a += w + rng.uniform(0.5, 1.5)
        got = E.per_task_dt(power, mets, 0.5)
        for m in mets:                           # each window holds its time to within one sample gap
            self.assertLess(abs(got[m["task_id"]] - 3.0 * m["wall_s"]), 3.0 * 0.22)
        total = sum(got.values())
        self.assertLess(abs(total / (3.0 * sum(m["wall_s"] for m in mets)) - 1), 0.01)
        self.assertGreater(E.coverage(power, mets), 0.97)
        # the nominal-interval count rule at 0.2 s undercounts by about 4%, which is why dt is the default
        cnt = sum(E.per_task_count(power, mets, 0.5, 0.2).values())
        self.assertLess(cnt / total, 0.97)

    def test_gap_cap(self):
        power = [(0.0, 4.0), (0.2, 4.0), (5.0, 4.0)]          # a 4.8 s hole is capped at 1 s
        g = E.gaps(power, cap=1.0)                             # the first sample gets the median gap
        self.assertEqual([round(x, 6) for x in g], [0.6, 0.2, 1.0])

    def test_macmon_scopes(self):
        s = {"timestamp": "2026-08-08T16:50:45.927439+00:00", "cpu_power": 1.0, "gpu_power": 2.0,
             "ram_power": 0.5, "gpu_ram_power": 0.25, "sys_power": 9.0}
        self.assertEqual(E.macmon_power(s, "rails"), 3.5)
        self.assertEqual(E.macmon_power(s, "gpu_mem"), 2.75)
        self.assertEqual(E.macmon_power(s, "gpu"), 2.0)
        self.assertAlmostEqual(E.macmon_ts(s), 1786207845.927439, places=5)


class Counter(unittest.TestCase):
    def test_mock_source_matches_resume_and_repeat_identity(self):
        for cls, source, kind in ((P.MockSampler, "mock", "power"),
                                  (P.MockCounterSampler, "mockctr", "counter")):
            with self.subTest(source=source):
                sampler = cls(P.Busy())
                self.assertEqual(sampler.describe()["source"], sampler.name)
                self.assertEqual((sampler.name, sampler.kind), (source, kind))
                self.assertEqual(sampler.describe()["scope"], "simulated")

    def test_counter_interpolation_and_marginal(self):
        # 50 W from t=0 to 10, then 150 W from 10 to 20; counter sampled every 0.1 s, updated every 0.1 s
        rows, e = [], 0.0
        for i in range(201):
            t = i * 0.1
            rows.append((t, e))
            e += (50.0 if t < 10 else 150.0) * 0.1
        c = E.Counter(rows)
        j, gap = c.window(10.05, 12.05)
        self.assertAlmostEqual(j, 300.0, places=6)
        self.assertAlmostEqual(gap, 0.1, places=6)
        self.assertAlmostEqual(c.mean_power(1.0, 9.0), 50.0, places=6)
        res = E.per_task_counter(c, [{"task_id": "T", "ts": 15.0, "wall_s": 4.0}], 50.0)
        self.assertAlmostEqual(res["T"][0], 400.0, places=6)       # (150 - 50) W x 4 s
        self.assertAlmostEqual(res["T"][1], 600.0, places=6)
        self.assertTrue(c.monotonic())

    def test_window_outside_log_is_nan(self):
        c = E.Counter([(0.0, 0.0), (1.0, 10.0)])
        j, gap = c.window(0.5, 2.0)
        self.assertNotEqual(j, j)                                    # nan
        self.assertEqual(gap, float("inf"))

    def test_change_points_keep_first_sample_of_each_value(self):
        c = E.Counter([(0.0, 0.0), (0.05, 0.0), (0.1, 1.0), (0.15, 1.0), (0.2, 2.0)])
        self.assertEqual(c.t, [0.0, 0.1, 0.2])



class CoverageBar(unittest.TestCase):
    @staticmethod
    def problems(n_samples, interval_s, window_s):
        power = [(i * interval_s, 5.0) for i in range(n_samples)]
        d = {"block": {"t_idle": [-6.0, -1.0]}, "mets": [{"task_id": "T", "ts": window_s, "wall_s": window_s}],
             "power": power, "idle": [1.0], "idle_w": 1.0}
        return A._problems(d, "power", interval_s)

    def test_just_under_the_bar_is_refused_and_says_so_without_rounding_up(self):
        got = self.problems(379, 0.25, 100.0)              # 379 x 0.25 s of a 100 s window: 94.75%
        self.assertEqual(got, ["energy samples cover 94.7% of task time (needs 95%)"])

    def test_at_the_bar_passes(self):
        self.assertEqual(self.problems(380, 0.25, 100.0), [])  # exactly 95%

    def test_a_window_too_short_for_50_samples_is_held_to_the_floor(self):
        self.assertEqual(self.problems(12, 0.5, 10.0), [])     # 20 samples by request, 60% covered
        self.assertEqual(self.problems(8, 0.5, 10.0), ["energy samples cover 40.0% of task time (needs 50%)"])


class MockMeter(unittest.TestCase):
    def test_a_late_wake_still_writes_every_tick_with_the_exact_energy(self):
        busy = P.Busy()
        busy.t, busy.j, busy.w = [0.0, 0.25, 0.55], [0.0, 0.0, 1.8], [0.0, 6.0, 0.0]   # 6 W from 0.25 to 0.55 s
        self.assertAlmostEqual(busy.energy(1.0), 1.8)
        self.assertAlmostEqual(busy.energy(0.4), 0.9)
        rows = []
        th = P._Ticks(lambda a, b: {"w": (busy.energy(b) - busy.energy(a)) / (b - a)}, os.devnull, 0.1)
        th.t0 = 0.0
        th.fh.write = lambda line: rows.append(line)
        th._write_until(1.0)                                # one wake, 1 s late: all ten ticks, on the grid
        th.fh.close()
        got = [json.loads(r) for r in rows]
        self.assertEqual([g["t"] for g in got], [round(0.1 * k, 4) for k in range(1, 11)])
        self.assertAlmostEqual(sum(g["w"] * 0.1 for g in got), 1.8)


if __name__ == "__main__":
    unittest.main()
