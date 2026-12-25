"""Exercise the offline window reader. All numbers are synthetic."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import math
from pathlib import Path
import random
import tempfile
import unittest

from joulepick import cli
from joulepick.windows import audit


def window(name, a, b):
    return dict(task_id=name, start_s=a, end_s=b)


def write(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


class WindowTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.log, self.times = root / "log.jsonl", root / "times.jsonl"
        write(self.log, [{"t": t, "w": 36} for t in range(4)])
        write(self.times, [window("request", 0, 3)])

    def command(self, meter="power", gap=1000, status=0, extra=()):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                result = cli.main(["windows", str(self.log), str(self.times), "--meter", meter,
                                   "--max-gap-ms", str(gap), *extra])
            except SystemExit as exc:
                result = exc.code
        self.assertEqual(result, status, (out.getvalue(), err.getvalue()))
        if result == 2:
            self.assertEqual(out.getvalue(), "")
            self.assertNotIn("PRIVATE", err.getvalue())
            return err.getvalue()
        self.assertEqual(err.getvalue(), "")
        self.assertNotIn("PRIVATE", out.getvalue())
        return json.loads(out.getvalue())

    def test_point_samples_include_both_edges_and_do_not_change_interval_means(self):
        # Linear ramp from 0 W to 40 W in one second. The first 250 ms
        # consume 1.25 J. A 40 W interval mean would give 10 J instead.
        write(self.log, [dict(t=0, w=0), dict(t=1, w=40)])
        write(self.times, [window("pre", 0, .25), window("rest", .25, 1)])
        out = self.command("point")
        self.assertEqual(out["meter"], "point")
        self.assertIn("linear", out["method"])
        self.assertEqual([r["energy_j"] for r in out["results"]], [1.25, 18.75])
        self.assertEqual(out["union_j"], 20)
        self.assertTrue(all(r["boundary_range_j"] is None for r in out["results"]))
        interval = self.command("power")
        self.assertEqual(interval["union_j"], 40)
        self.assertEqual([r["energy_j"] for r in interval["results"]], [10, 30])

    def test_point_clips_inside_one_interval_and_preserves_zero(self):
        write(self.log, [dict(t=0, w=40, label="PRIVATE"), dict(t=1, w=0), dict(t=2, w=0)])
        write(self.times, [window("falling", .25, .5), window("idle", 1, 2)])
        out = self.command("point")
        self.assertEqual([r["energy_j"] for r in out["results"]], [6.25, 0])
        self.assertEqual(out["union_j"], 6.25)
        self.assertEqual([r["partial_intervals"] for r in out["results"]], [1, 0])
        strict = self.command("point", status=1, extra=("--min-whole-intervals", "1"))
        self.assertEqual(strict["results"][0]["reason"], "insufficient_intervals")
        self.assertIsNone(strict["results"][0]["energy_j"])
        self.assertEqual(strict["with_estimate"], 1)
        self.assertEqual(strict["union_j"], 6.25)

    def test_point_offset_does_not_shorten_a_request(self):
        write(self.log, [dict(t=i / 10, w=100) for i in range(9)])
        for first in (.01, .09):
            write(self.times, [window("same duration", first, first + .64)])
            result = self.command("point", gap=100)
            self.assertEqual(result["union_j"], 64)
            self.assertEqual(result["results"][0]["energy_j"], 64)

    def test_point_respects_coverage_and_does_not_double_count(self):
        write(self.log, [dict(t=0, w=0), dict(t=.25, w=10), dict(t=1, w=40)])
        write(self.times, [window("one", .125, .5), window("two", .375, .75)])
        result = self.command("point", status=1)
        self.assertEqual([r["reason"] for r in result["results"]], ["overlap", "overlap"])
        self.assertAlmostEqual(result["union_j"], 20 * (.75 ** 2 - .125 ** 2))
        self.assertIsNone(self.command("point", gap=600, status=1)["union_j"])
        write(self.times, [window("before", -.25, .2), window("gap", .3, .5), window("after", .8, 1.1)])
        result = self.command("point", gap=600, status=1)
        self.assertEqual([r["reason"] for r in result["results"]], ["outside_log", "sampling_gap", "outside_log"])
        self.assertIsNone(result["union_j"])

    def test_point_disallows_bad_readings_even_at_first_sample(self):
        for watts in (None, False, -1, math.nan, math.inf, "PRIVATE"):
            write(self.log, [dict(t=0, w=watts), dict(t=1, w=0)])
            self.command("point", status=2)

    def test_shifted_prefill_boundary(self):
        # Independent 1 s trace at 36 W. Sweep all 100 offsets in milliseconds.
        write(self.times, [window("prefill", 1, 1.37), window("decode", 1.37, 2)])
        for ms in range(100):
            write(self.log, [dict(t=i / 10 + (ms + .5) / 1000, w=36) for i in range(8, 23)])
            report = audit(self.log, self.times, "power", 100)
            self.assertAlmostEqual(report["union_j"], 36)
            for row, j in zip(report["results"], [13.32, 22.68]):
                self.assertAlmostEqual(row["energy_j"], j)
                low, high = row["boundary_range_j"]
                self.assertLess(low, j)
                self.assertLess(j, high)
                self.assertEqual(row["partial_intervals"], 2)

    def test_single_partial_interval_is_not_counted_twice(self):
        # 70 ms of a 100 ms interval at 30 W. The 3 J interval does not identify its phase split.
        write(self.log, [dict(t=.3, w=800), dict(t=.4, w=30)])
        write(self.times, [window("first", .3, .37), window("second", .37, .4)])
        data = self.command(gap=100)
        self.assertAlmostEqual(data["union_j"], 3)
        for row, j in zip(data["results"], [2.1, .9]):
            self.assertAlmostEqual(row["energy_j"], j)
            self.assertEqual(row["whole_intervals"], 0)
            self.assertEqual(row["partial_intervals"], 1)
            self.assertEqual(row["boundary_range_j"][0], 0)
            self.assertAlmostEqual(row["boundary_range_j"][1], 3)
        write(self.times, [window("inside", .31, .32)])
        inner = self.command()["results"][0]
        self.assertEqual(inner["partial_intervals"], 1)
        self.assertAlmostEqual(inner["energy_j"], .3)

    def test_overlapping_requests_and_large_integer_counter_origin(self):
        write(self.log, [dict(t=i, e_mj=10**19 + 1000 * value) for i, value in enumerate((0, 100, 250, 350))])
        write(self.times, [window("A", 0, 2), window("B", 1, 3)])
        data = self.command("counter", status=1)
        self.assertEqual((data["windows"], data["with_estimate"], data["union_j"]), (2, 0, 350))
        for row in data["results"]:
            self.assertIsNone(row["energy_j"])
            self.assertEqual(row["reason"], "overlap")

    def test_nested_chain_identical_bounds_and_touching(self):
        write(self.times, [window("outer", 0, 1), window("child", .1, .5), window("child2", .1, .5),
                           window("chain", .8, 2), window("free", 2, 2.5)])
        data = self.command(status=1)
        self.assertEqual(data["union_j"], 90)
        self.assertEqual([r["energy_j"] for r in data["results"]], [None] * 4 + [18])

    def test_gap_missing_edges_and_valid_zero(self):
        write(self.log, [dict(t=i, w=0) for i in (1, 2, 4, 5)])
        write(self.times, [window("start", .9, 1), window("zero", 1, 2), window("gap", 2.3, 3),
                           window("end", 4, 6)])
        data = self.command(status=1)
        self.assertIsNone(data["union_j"])
        self.assertEqual(data["with_estimate"], 1)
        self.assertEqual([r.get("reason") for r in data["results"]],
                         ["outside_log", None, "sampling_gap", "outside_log"])
        self.assertEqual([r["energy_j"] for r in data["results"]], [None, 0, None, None])
        write(self.times, [window("a", 1, 2), window("b", 4, 5)])
        self.assertEqual(self.command()["union_j"], 0)

    def test_decimal_duration_does_not_create_an_overlap(self):
        write(self.log, [dict(t=t, w=10) for t in (.1, .2, .3)])
        rows = [dict(task_id=name, ts=t, wall_s=.1) for name, t in (("a", .2), ("b", .3))]
        write(self.times, rows)
        report = self.command(gap=100)
        self.assertEqual(report["union_j"], 2)
        self.assertEqual([r["energy_j"] for r in report["results"]], [1, 1])
        self.assertEqual([r["partial_intervals"] for r in report["results"]], [0, 0])
        rows[1]["wall_s"] = .1000001
        write(self.times, rows)
        self.assertEqual(self.command(gap=100, status=1)["with_estimate"], 0)

    def test_counter_plateau_and_rollback(self):
        write(self.log, [dict(t=i, e_mj=4) for i in range(4)])
        data = self.command("counter", status=1)
        self.assertIsNone(data["union_j"])
        self.assertEqual(data["results"][0]["reason"], "counter_unchanged")
        write(self.log, [dict(t=0, e_mj=123), dict(t=1, e_mj=2)])
        self.command("counter", status=2)

    def test_crosscheck_irregular_power_against_independent_counter(self):
        rng = random.Random(20261225)
        t, watts, mj = [0], [0], [0]
        for _ in range(80):
            step = rng.randint(10, 600)
            watts.append(rng.randint(1, 200))
            t.append(t[-1] + step)
            mj.append(mj[-1] + step * watts[-1])
        edges = sorted(rng.sample(range(t[-1]), 40))
        pairs = list(zip(edges[::2], edges[1::2]))
        write(self.times, [window(str(i), a / 1000, b / 1000) for i, (a, b) in enumerate(pairs)])
        want = [sum(w * max(0, min(b, y) - max(a, x)) for w, x, y in zip(watts[1:], t, t[1:])) / 1000
                for a, b in pairs]
        for meter, key, values in (("power", "w", watts), ("counter", "e_mj", mj)):
            write(self.log, [{"t": tick / 1000, key: v} for tick, v in zip(t, values)])
            data = self.command(meter)
            self.assertAlmostEqual(data["union_j"], sum(want))
            for row, j in zip(data["results"], want):
                self.assertAlmostEqual(row["energy_j"], j)
                self.assertGreaterEqual(row["energy_j"], row["boundary_range_j"][0])
                self.assertLessEqual(row["energy_j"], row["boundary_range_j"][1])

    def test_macmon_native_metrics_privacy_and_scope(self):
        rows = [dict(timestamp=f"2026-01-01T00:00:0{i}.000000000Z", cpu_power=2, gpu_power=0, ram_power=3,
                     ane_power=100, sensitive="PRIVATE") for i in range(4)]
        write(self.log, rows)
        write(self.times, [dict(task_id="預填", ts=1767225602, wall_s=1, secret="PRIVATE")])
        data = self.command("macmon")
        self.assertEqual(data["zero_throughout"], ["gpu_power"])
        self.assertEqual(data["union_j"], 5)
        self.assertEqual(data["results"][0]["task_id"], "預填")
        for change in ({"gpu_power": None}, {"ram_power": False}, {"timestamp": "2026-01-01T00:00:01"}):
            write(self.log, [rows[0], dict(rows[1], **change), *rows[2:]])
            self.command("macmon", status=2)
        write(self.log, [dict(r, cpu_power=0, ram_power=0) for r in rows])
        self.command("macmon", status=2)

    def test_one_timestamp_is_not_a_complete_interval(self):
        write(self.times, [window("start", .8, 1.35), window("rest", 1.35, 3)])
        base = self.command()
        opt = "--min-whole-intervals"
        self.assertNotIn("min_whole_intervals", base)
        self.assertEqual(base, self.command(extra=(opt, "0")))
        result = self.command(status=1, extra=(opt, "1"))
        first, second = result["results"]
        self.assertEqual(result["min_whole_intervals"], 1)
        self.assertEqual((first["whole_intervals"], first["partial_intervals"]), (0, 2))
        self.assertEqual(first["reason"], "insufficient_intervals")
        self.assertIsNone(first["energy_j"])
        self.assertEqual(first["boundary_range_j"], base["results"][0]["boundary_range_j"])
        self.assertEqual(second, base["results"][1])
        self.assertEqual(second["whole_intervals"], 1)
        self.assertEqual(result["with_estimate"], 1)
        both = self.command(status=1, extra=(opt, "2"))
        self.assertEqual(both["with_estimate"], 0)
        self.assertEqual(both["union_j"], base["union_j"])
        self.assertEqual(result["union_j"], base["union_j"])

    def test_exact_boundaries_and_invalid_thresholds(self):
        opt = "--min-whole-intervals"
        self.assertEqual(self.command(extra=(opt, "3"))["with_estimate"], 1)
        self.assertEqual(self.command(status=1, extra=(opt, "4"))["union_j"], 108)
        for extra in [(opt, "-1"), (opt, "1.2"), (opt, "invalid"), (opt, "0", opt, "1")]:
            self.command(status=2, extra=extra)
        for bad in (False, None, -1, 1.0, math.nan):
            with self.assertRaises(ValueError):
                audit(self.log, self.times, "power", 1000, bad)

    def test_minimum_never_hides_existing_reasons(self):
        args = ("--min-whole-intervals", "10")
        write(self.log, [dict(t=t, e_mj=x) for t, x in enumerate((1, 1, 20, 60))])
        write(self.times, [window("flat", 0, 1), window("first", 1, 2.1), window("second", 2, 3), window("past", 4, 5)])
        r = self.command("counter", status=1, extra=args)
        self.assertEqual([x["reason"] for x in r["results"]], ["counter_unchanged", "overlap", "overlap", "outside_log"])
        write(self.times, [window("short", 1.25, 1.75)])
        self.assertEqual(self.command("counter", gap=990, status=1, extra=args)["results"][0]["reason"], "sampling_gap")
        one = self.command("counter", status=1, extra=args)
        self.assertEqual(one["results"][0]["reason"], "insufficient_intervals")
        self.assertAlmostEqual(one["union_j"], .0095)

    def test_invalid_meter_or_windows(self):
        for gap in (0, -100, "nan", "inf"):
            self.command(gap=gap, status=2)
        self.command(extra=("--meter", "counter"), status=2)
        self.command(extra=("--max-gap-ms", "10"), status=2)
        for rows in ([], [window("a", 0, 1), window("a", 1, 2)], [window("", 0, 1)], [window("x", 1, 1)],
                     [window("a", 1, 0)], [window("x", math.inf, 1)], [window("a", 1, True)],
                     [dict(window("a", 0, 1), ts=2, wall_s=1)], [dict(task_id="a", wall_s=-5, ts=1)]):
            write(self.times, rows)
            self.command(status=2)
        write(self.times, [window("A", 0, 1)])
        for rows in ([], [dict(t=1, w=0)], [dict(t=1, w=1), dict(t=1, w=2)], [dict(t=2, w=1), dict(t=1, w=2)],
                     [dict(t=1, w=None)], [dict(t=1, w=False)], [dict(t=1, w=-4)], [dict(t=1, w="PRIVATE")]):
            write(self.log, rows)
            self.command(status=2)
        self.log.write_text('{"PRIVATE":"test","t":0,"t":1,"w":2}\n{"t":2,"w":1}\n')
        self.command(status=2)
        self.log.write_text('{"t":0,"w":2}\n{"t":2,"w":1}\n{"PRIVATE":')
        self.command(status=2)
        self.log.unlink()
        self.command(status=2)
