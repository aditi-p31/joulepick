"""A missing reading must not become a cheap file, even with complete times."""
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest

from examples.repeat_demo import lines, make_fixture
from joulepick import analyze as A, energy as E, runner


class RailTests(unittest.TestCase):
    def test_only_selected_rails_required_and_zero_is_real(self):
        self.assertEqual(E.macmon_power({"cpu_power": None, "gpu_power": 0}, "gpu"), 0)
        for scope, keys in E.SCOPE_KEYS.items():
            for field in keys:
                for value in (None, False, True, "", "2", -1, float("inf"), float("nan")):
                    with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                        E.macmon_power({**dict.fromkeys(keys, 1), field: value}, scope)

    def test_probe_catches_one_null_among_good_samples(self):
        class Meter:
            kind = "power"

            def start(self, path):
                lines(Path(path), [{"timestamp": f"2026-01-01T00:00:0{i}Z", "cpu_power": 1,
                                     "gpu_power": None if i == 3 else 0, "ram_power": 2} for i in range(5)])

            def stop(self):
                pass

        with self.assertRaisesRegex(SystemExit, "invalid power reading"):
            runner.live_probe(Meter(), seconds=0)


class IntegrityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "run"
        make_fixture(self.root)
        self.block = self.root / "blocks/A"
        self.path = self.block / "power.jsonl"
        for tag in ("A", "B"):
            lines(self.root / f"blocks/{tag}/{tag}.humaneval.serial.jsonl", [
                dict(task_id=f"HumanEval/{i}", base_status="pass", plus_status="pass",
                     **{"pass": True}) for i in (0, 1)])

    def report(self):
        return A.analyze(str(self.root), budgets=[1])

    def test_single_invalid_rail_excludes_the_model_not_just_the_row(self):
        data = [{"timestamp": datetime.fromtimestamp(i + .5, timezone.utc).isoformat(),
                 "cpu_power": 1 if i == 0 else 5, "gpu_power": 0, "ram_power": 0}
                for i in range(4)]
        lines(self.path, data)
        self.assertNotIn("A", self.report()["excluded"])
        for idx in (0, 1, 2):
            with self.subTest(index=idx):
                rows = data.copy()
                rows[idx] = dict(rows[idx], gpu_power=None)
                lines(self.path, rows)
                report = self.report()
                self.assertIn("invalid meter reading", report["excluded"]["A"][0])
                self.assertEqual(report["picks"][0]["label"], "not valid: see flags")
                self.assertIn("B", report["files"])

    def test_live_block_checks_task_keys_before_assigning_energy(self):
        path = self.block / "A.humaneval.metrics.jsonl"
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        block = json.loads((self.block / "block.json").read_text())
        self.assertEqual(A.block_problems(self.block, block, "power"), [])
        for value in ("", "  ", [], False, None, 5, rows[0]["task_id"]):
            lines(path, [rows[0], dict(rows[1], task_id=value)])
            self.assertIn("task identifier", A.block_problems(self.block, block, "power")[0])
        rows[1].pop("task_id")
        lines(path, rows)
        self.assertIn("task identifier", A.block_problems(self.block, block, "power")[0])
        lines(path, rows[:1])
        self.assertIn("task count", A.block_problems(self.block, dict(block, n_tasks=2), "power")[0])

    def test_damaged_task_window_cannot_make_a_file_cheaper(self):
        path = self.block / "A.humaneval.metrics.jsonl"
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        for field in ("ts", "wall_s"):
            for value in (None, 0, -0.01, False, True, "PRIVATE", float("nan"), float("inf"), 10**400):
                with self.subTest(field=field, value=value):
                    lines(path, [rows[0], dict(rows[1], **{field: value})])
                    result = self.report()
                    self.assertIn("invalid task window", result["excluded"]["A"][0])
                    self.assertNotIn("A", result["per_task"])
                    self.assertEqual(result["picks"][0]["label"], "not valid: see flags")
                    self.assertNotIn("PRIVATE", str(result["excluded"]))
        for field in ("ts", "wall_s"):
            row = dict(rows[1])
            row.pop(field)
            lines(path, [rows[0], row])
            self.assertIn("A", self.report()["excluded"])

    def test_bad_repeat_cannot_lower_a_valid_first_pass(self):
        path = self.root / "blocks/A@2/A.humaneval.metrics.jsonl"
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        lines(path, [rows[0], dict(rows[1], wall_s=0)])
        result = self.report()
        self.assertEqual(result["per_task"]["A"][("humaneval", "HumanEval/1")]["j"], 50)
        self.assertIn("incomplete measurement", str(result["files"]["A"]["warnings"]))
        self.assertEqual(result["picks"][0]["label"], "not valid: see flags")

    def test_duplicate_metric_keys_bad_objects_and_malformed_rows(self):
        path = self.block / "A.humaneval.metrics.jsonl"
        raw = path.read_bytes()
        for payload in (raw.replace(b'"wall_s": 1', b'"wall_s": 2, "wall_s": 1'), raw + b'null\n',
                        raw + b'[]\n', raw + b'bad\n'):
            self.assertNotEqual(raw, payload)
            path.write_bytes(payload)
            self.assertIn("A", self.report()["excluded"])

    def test_unreadable_metrics_stop_without_echoing_input(self):
        path = self.block / "A.humaneval.metrics.jsonl"
        for payload in (b'{"private": "\xff"}\n', b"[" * 200000):
            path.write_bytes(payload)
            with self.assertRaisesRegex(SystemExit, "is damaged") as message:
                self.report()
            self.assertNotIn("private", str(message.exception))

    def test_blocks_require_usable_idle_and_task_boundaries(self):
        d = dict(block=dict(t_idle=[0, .9]), idle=[1], power=[(.5, 1), (1.5, 10), (2.5, 10)],
                 mets=[dict(task_id="a", ts=2, wall_s=1), dict(task_id="b", ts=3, wall_s=1)])
        for kind in ("power", "counter"):
            for field, value in (("t_idle", [1, 0]), ("t_idle", "private"), ("t_start", 1.1),
                                 ("t_end", 2.9), ("t_end", True), ("t_idle", [0, 1.1])):
                bad = dict(d, block=dict(d["block"], **{field: value}))
                self.assertTrue(A._problems(bad, kind))
            for duration in (1e-18, 0, True):
                bad = dict(d, mets=[dict(d["mets"][0], wall_s=duration)])
                self.assertIn("invalid task window", A._problems(bad, kind)[0])
        valid = dict(d, mets=d["mets"][::-1], block=dict(d["block"], t_start=1.0003, t_end=3))
        self.assertEqual(A._problems(valid, "power"), [])

    def test_unsampled_task_inside_the_log_withholds_the_label(self):
        # The last task lasts one meter interval. A later idle reading keeps
        # the whole task inside the log even though it earned a spurious 0 J.
        lines(self.path, [dict(t=t, w=w) for t, w in [(.5, 1), (1.5, 51), (3.5, 1)]])
        report = self.report()
        self.assertNotIn("A", report["excluded"])
        self.assertIn("hold no energy sample", str(report["files"]["A"]["warnings"]))
        self.assertEqual(report["picks"][0]["label"], "not valid: see flags")

    def test_unsampled_window_uses_recorded_seconds_and_meter_kind(self):
        # Subtracting the endpoints at this epoch gives less than 0.1 s.
        end = 1_800_000_000.0
        power = [(end - .5, 5), (end + .5, 5)]

        def check(seconds, readings=power, kind="power"):
            row = dict(task_id="t", ts=end, wall_s=seconds)
            return A._stalls(dict(power=readings, mets=[row]), kind, .1)

        for seconds in (.1, .2, .3, .4):
            with self.subTest(seconds=seconds):
                self.assertIn("hold no energy sample", str(check(seconds)))
        self.assertEqual(check(.099), [])
        self.assertEqual(check(.2, [power[0], (end - .05, 0), power[-1]]), [])
        self.assertEqual(check(.2, kind="counter"), [])

    def test_one_task_outside_the_meter_despite_high_coverage(self):
        power = [(.5, 1)] + [(i + 1.5, 10) for i in range(24)]
        mets = [dict(task_id=str(i), ts=2+i, wall_s=1) for i in range(25)]
        self.assertGreater(E.coverage(power, mets), .95)
        d = dict(block=dict(t_idle=[0, .9]), idle=[1], power=power, mets=mets)
        self.assertIn("outside the power log", A._problems(d, "power")[0])

    def test_bad_complete_samples_and_a_torn_trailing_line(self):
        data = self.path.read_text()
        for line in ("{}\n", "null\n", "{broken}\n", '{"w": false, "t": 0}\n', '{"w": 1e400, "t": 0}\n'):
            with self.subTest(line=line):
                self.path.write_text(data + line)
                self.assertIn("A", self.report()["excluded"])
        self.path.write_text(data + '{"w":')
        self.assertNotIn("A", self.report()["excluded"])

    def test_unreadable_meter_stops_before_overwriting_an_earlier_report(self):
        block = json.loads((self.block / "block.json").read_text())
        for payload in (b'{"private":"\xff"}\n', b'[' * 200000):
            self.path.write_bytes(payload)
            for kind in ("power", "counter"):
                with self.assertRaisesRegex(SystemExit, "meter file is damaged") as message:
                    A.block_problems(self.block, block, kind)
                self.assertNotIn("private", str(message.exception))
            with self.assertRaisesRegex(SystemExit, "No report was written"):
                self.report()

    def test_invalid_counter_does_not_interpolate_past_an_invalid_row(self):
        b = json.loads((self.block / "block.json").read_text())
        for value in (None, True, -1, "10", float("inf")):
            with self.subTest(value=value):
                lines(self.path, [dict(t=i, e_mj=value if i == 2 else 1000 * i) for i in range(5)])
                errors = A.block_problems(self.block, b, "counter")
                self.assertIn("invalid meter reading", errors[0])

    def test_meter_keys_must_be_unique_even_without_a_final_newline(self):
        b = json.loads((self.block / "block.json").read_text())
        for kind, key in (("power", "w"), ("counter", "e_mj")):
            for ending in ("", "\n"):
                with self.subTest(kind=kind, ending=ending):
                    self.path.write_text('{"t":1,"%s":null,"%s":3}' % (key, key) + ending)
                    self.assertIn("invalid meter reading", A.block_problems(self.block, b, kind)[0])
        # Non-meter logs retain their original loader semantics.
        self.assertEqual(E.read_jsonl(self.path), [{"t": 1, "e_mj": 3}])

    def test_clock_rollback_and_duplicate_time_cannot_be_sorted_away(self):
        b = json.loads((self.block / "block.json").read_text())
        for kind, key in (("power", "w"), ("counter", "e_mj")):
            for seq in ([(0, 0), (1, 100), (2, 250), (2, 200), (3, 350)],
                        [(0, 0), (2, 250), (1, 100), (3, 350)]):
                with self.subTest(kind=kind, seq=seq):
                    lines(self.path, [{"t": t, key: n} for t, n in seq])
                    self.assertIn("invalid meter reading", A.block_problems(self.block, b, kind)[0])
        rows = [dict(timestamp=f"2026-01-01T00:00:0{i}Z", cpu_power=1, gpu_power=2, ram_power=0)
                for i in (1, 2, 2, 3)]
        lines(self.path, rows)
        self.assertIn("invalid meter reading", A.block_problems(self.block, b, "power")[0])

    def test_live_counter_probe_rejects_a_rollback_at_a_repeated_time(self):
        class Meter:
            kind = "counter"

            def start(self, path):
                lines(Path(path), [dict(t=i, e_mj=j) for i, j in [(0, 0), (1, 10), (1, 5), (2, 30)]])

            def stop(self):
                pass

        with self.assertRaisesRegex(SystemExit, "invalid or decreasing counter"):
            runner.live_probe(Meter(), seconds=0)

    def test_power_overlap_cannot_hide_behind_good_coverage(self):
        data = dict(block=dict(t_idle=[0, .9]), idle=[1], power=[(.5, 1), (1.5, 10), (2.5, 10)],
                    mets=[dict(task_id="a", ts=2, wall_s=1), dict(task_id="b", ts=3, wall_s=1.009)])
        self.assertGreater(E.coverage(data["power"], data["mets"]), .95)
        self.assertIn("overlapping task windows", A._problems(data, "power", .2)[0])
        warnings = []
        self.assertEqual(A._problems(data, "power", .2, source="macmon", warnings=warnings), [])
        self.assertEqual(warnings, ["legacy task windows overlap between power samples"])
        for changed in (dict(data, block=dict(data["block"], measurement_id="x")),
                        dict(data, power=[(.5, 1), (1.5, 10), (1.995, 10), (2.5, 10)]),
                        dict(data, mets=data["mets"][::-1])):
            self.assertIn("overlapping task windows", A._problems(changed, "power", .2, source="macmon")[0])
        data["mets"][1]["wall_s"] = 1.0004
        self.assertEqual(A._problems(data, "power", .2), [])

    def test_old_mac_log_with_jitter_can_be_described_but_cannot_win(self):
        session = json.loads((self.root / "session.json").read_text())
        session["sampler"]["source"] = "macmon"
        (self.root / "session.json").write_text(json.dumps(session))
        for folder in (self.root / "blocks").iterdir():
            block = json.loads((folder / "block.json").read_text())
            block.pop("measurement_id")
            (folder / "block.json").write_text(json.dumps(block))
            samples = [json.loads(s) for s in (folder / "power.jsonl").read_text().splitlines()]
            lines(folder / "power.jsonl", [
                dict(timestamp=datetime.fromtimestamp(r["t"], timezone.utc).isoformat(),
                     cpu_power=r["w"], gpu_power=0, ram_power=0) for r in samples])
        path = self.block / "A.humaneval.metrics.jsonl"
        rows = [json.loads(s) for s in path.read_text().splitlines()]
        rows[1]["wall_s"] += .009
        lines(path, rows)
        result = self.report()
        self.assertIn("pass 1: legacy task windows overlap between power samples", result["files"]["A"]["warnings"])
        self.assertEqual(result["picks"][0]["label"], "not valid: see flags")

    def test_overlap_must_not_double_charge_a_board(self):
        counter = E.Counter([(-1, 4), (0, 5), (1, 105), (2, 255), (3, 355)])
        a = dict(task_id="A", ts=2, wall_s=2)
        b = dict(task_id="B", ts=3, wall_s=2)
        data = dict(block=dict(t_idle=[-1, 0]), counter=counter, idle_w=1, mets=[a, b])
        self.assertEqual(sum(r[1] for r in E.per_task_counter(counter, data["mets"], 0).values()), 500)
        self.assertEqual(counter.window(0, 3)[0], 350)
        self.assertIn("overlapping task windows", A._problems(data, "counter")[0])
        # A serial run stores wall_s to millisecond precision. Dataset order may differ too.
        for seconds in (1, 1.0004):
            data["mets"] = [dict(b, wall_s=seconds), a]
            self.assertEqual(A._problems(data, "counter"), [])
