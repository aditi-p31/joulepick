"""What `joulepick own-tasks` reports: the notes, the budget decision, the JSON and CSV files, another server,
and the guide. The energy logs are simulated."""
import csv
import http.server
import io
import json
import math
import os
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
from joulepick import analyze as A, cli, ownchecks as C, ownserver as V, owntasks as O, power as P, select as S  # noqa: E402
import own_tasks_folder as F  # noqa: E402

GUIDE = ROOT / "docs/own-tasks-reference.md"
SHORT_GUIDE = ROOT / "docs/own-tasks.md"


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def report(self, models, *args, n=12, rows=None):
        """The report on a written folder. Answers are given as "yyn": y is right."""
        rows = rows or [{"id": f"t{i}", "prompt": f"p{i}", "reference": "yes"} for i in range(n)]
        for m in models.values():
            if isinstance(m["answers"], str):
                m["answers"] = [{"y": "yes", "n": "no"}[c] for c in m["answers"]]
        shutil.rmtree(self.root / "run", ignore_errors=True)
        tasks, self.out = F.make(self.root, rows, models)
        with redirect_stdout(io.StringIO()) as buf:
            self.rc = cli.main(["own-tasks", "--tasks", str(tasks), "--match", "contains", "--rescore", "--out",
                                str(self.out), *args])
        self.text = buf.getvalue()
        return json.loads((self.out / "results/own_tasks_result.json").read_text())


class Notes(Case):
    def test_a_note_of_several_files_is_one_line_in_the_text_and_stays_with_each_file_in_the_json(self):
        r = self.report({"a:1": {"answers": "yn" * 6}, "b:1": {"answers": "ny" * 6}})
        self.assertIn("  - J/solved rests on only a few solved tasks: a:1 6, b:1 6\n", self.text + "\n")
        self.assertEqual(self.text.count("rests on only"), 1)
        for f in r["files"].values():
            self.assertIn("J/solved rests on only 6 solved tasks", f["notes"])
        self.report({"a:1": {"answers": "yn" * 6}, "b:1": {"answers": "y" * 12}})
        self.assertIn("  - a:1: J/solved rests on only 6 solved tasks", self.text)

    def test_tasks_that_separate_nothing(self):
        r = self.report({"a:1": {"answers": "yyn" * 4}, "b:1": {"answers": "ynn" * 4}})
        self.assertIn("of 12 tasks, 4 were solved by no model and 4 by every model. These tasks do not separate the files "
                      "by tasks solved", r["notes"])
        r = self.report({"a:1": {"answers": "yyn" * 4}})
        self.assertNotIn("by every model", " ".join(r["notes"]))

    def test_pairs_the_run_cannot_tell_apart(self):
        r = self.report({"a:1": {"answers": "n" + "y" * 11, "busy_w": 6.0}, "b:1": {"answers": "y" * 11 + "n", "busy_w": 6.1},
                         "c:1": {"answers": "y" * 12, "busy_w": 30.0}})
        line = next(n for n in r["notes"] if n.startswith("this run cannot tell these files apart on J/solved: "))
        self.assertRegex(line, r"b:1 against a:1 \(95% interval of the ratio 0\.\d+ to 1\.\d+\)")
        self.assertNotIn("c:1", line)
        for tag, f in r["files"].items():                                      # the note and the ratio column agree
            if f["ratio_ci95"]:
                self.assertEqual(f["ratio_ci95"][0] <= 1 <= f["ratio_ci95"][1], f"{tag} against a:1" in line)

    def test_fewer_than_ten_tasks_show_no_difference(self):
        r = self.report({"a:1": {"answers": "y" * 9}, "b:1": {"answers": "y" * 9, "busy_w": 60.0}}, n=9)
        self.assertIn("fewer than 10 tasks: no 95% interval is computed", " ".join(r["notes"]))
        self.assertEqual(r["files"]["b:1"]["ratio_ci95"], None)

    def test_a_window_that_was_not_quiet(self):
        def noted(idle_a, idle_b=None):
            r = self.report({"a:1": {"answers": "y" * 12, "idle": idle_a}, "b:1": {"answers": "y" * 12, "idle": idle_b}})
            return [any("was not quiet" in n for n in f["notes"]) for f in r["files"].values()]
        self.assertEqual(noted([3.0] * 100), [False, False])
        # the middle half of the readings spreads by 40% and by 60% of the median, the medians are equal
        self.assertEqual(noted([2.4, 3.0, 3.0, 3.6] * 25), [False, False])
        self.assertEqual(noted([2.0] * 30 + [3.0] * 40 + [3.8] * 30), [True, False])
        self.assertIn("Close other programs and run again", self.text)
        # steady, 9% and 12% above the quietest window
        self.assertEqual(noted([3.0] * 100, [3.27] * 100), [False, False])
        self.assertEqual(noted([3.0] * 100, [3.36] * 100), [False, True])
        self.assertIn("3.36 W, and 3.00 W before the quietest file", self.text)

    def test_a_simulated_table_says_so_in_its_header(self):
        self.report({"a:1": {"answers": "y" * 12}}, "--budget-gb", "2")
        header = next(x for x in self.text.splitlines() if x.startswith("file "))
        self.assertEqual(header.count("(simulated)"), 2)
        for line in self.text.splitlines():
            if "J/solved" in line and re.search(r"\d J/solved", line):
                self.assertIn("(simulated)", line)
        self.assertIn(O.SIMULATED, (self.out / "results/own_tasks_report.md").read_text())


class ShortTasks(Case):
    """The simulated meter gives one reading per 20 ms. Every task here draws 50 W above idle."""

    def one(self, seconds, *args, **more):
        n = len(seconds)
        r = self.report({"a:1": dict({"answers": "y" * n, "busy_w": 50.0, "task_s": seconds}, **more)}, *args, n=n)
        with open(self.out / "results/own_tasks_per_task.csv", newline="") as f:
            return r, r["files"]["a:1"], list(csv.DictReader(f))

    def test_all_tasks_long(self):
        r, f, rows = self.one([0.1] * 12, "--budget-gb", "2")
        self.assertEqual((f["tasks_without_reading"], f["meter_readings"]), (0, 60))
        self.assertEqual({(x["meter_readings"], x["no_meter_reading"]) for x in rows}, {("5", "0")})
        self.assertEqual(r["budgets"][0]["file"], "a:1")
        self.assertNotIn("meter reading", self.text)
        self.assertNotIn("*", self.text)
        _, f, _ = self.one([0.05] * 12)                                  # long enough each, few readings in all
        self.assertIn("all tasks together last about 30 meter readings, so the energy is rough", " ".join(f["notes"]))

    def test_some_tasks_short(self):
        r, f, rows = self.one([0.005] * 4 + [0.1] * 8, "--budget-gb", "2")
        zero = [x for x in rows if x["no_meter_reading"] == "1"]
        self.assertEqual(f["tasks_without_reading"], len(zero))
        self.assertEqual(len(zero), 3)
        for x, t in zip(rows, f["per_task"]):
            self.assertEqual(int(x["meter_readings"]), t["meter_readings"])
            self.assertEqual(x["no_meter_reading"], str(int(t["meter_readings"] == 0)))
            self.assertEqual(x["joules"] == "0.000000", x["no_meter_reading"] == "1")
        self.assertEqual(sum(t["meter_readings"] for t in f["per_task"]), f["meter_readings"])
        note = next(n for n in f["notes"] if "meter reading" in n)
        self.assertTrue(note.startswith("3 of 12 tasks (25%) had no meter reading of their own, so their 0 J is not a measurement"))
        self.assertIn(f"rests on {f['meter_readings']} readings in all, which is few, so it is rough too", note)
        self.assertNotIn("all tasks together last about", self.text)              # one note, not two
        d = r["budgets"][0]
        self.assertEqual(d["file"], "a:1")
        self.assertIn("tasks without a meter reading of their own, so the energy is rough: a:1 3 of 12 tasks", d["cautions"])
        row = next(x for x in self.text.splitlines() if x.startswith("a:1 "))
        self.assertRegex(row, r"\d\* +[\d.]+\* +1\.00\*")                    # the mark stands beside the figures
        self.assertIn("* rough: tasks without a meter reading of their own (a:1: 3 of 12)", self.text)

    def test_most_tasks_short_withholds_the_decision(self):
        r, f, _ = self.one([0.005] * 40 + [0.1] * 12, "--budget-gb", "0.5,2")
        self.assertGreater(2 * f["tasks_without_reading"], 52)
        self.assertIn("which is few", " ".join(self.one([0.005] * 40)[1]["notes"]))
        none, d = r["budgets"]
        self.assertEqual((none["file"], none["withheld_because"]), (None, "no file fits"))
        self.assertEqual((d["file"], d["withheld_because"]), (None, "more than half of the tasks had no meter reading of their "
                                                              f"own (a:1: {f['tasks_without_reading']} of 52 tasks)"))
        half = self.one([0.005] * 8 + [0.1] * 4, "--budget-gb", "2")               # exactly half still gets one
        self.assertEqual((half[1]["tasks_without_reading"], half[0]["budgets"][0]["file"]), (6, "a:1"))

    def test_the_file_energy_is_not_lower_because_tasks_are_short(self):
        """Tasks that follow each other: a reading always falls into one of them. Only the ends can be missed."""
        for seconds in (0.003, 0.005, 0.011, 0.02, 0.1):
            with self.subTest(seconds=seconds):
                n = round(1.2 / seconds)
                _, f, _ = self.one([seconds] * n)
                self.assertAlmostEqual(f["energy_j"], 50.0 * seconds * n, delta=2 * 50.0 * F.STEP)

    def test_readings_between_two_tasks_are_named(self):
        _, f, _ = self.one([0.005] * 60, gap_s=0.004)
        self.assertRegex(" ".join(f["notes"]), r"\d+ more fell between two tasks and are not counted, so the energy of the file "
                                               "is counted too low")
        self.assertLess(f["energy_j"], 0.75 * 50.0 * 0.005 * 60)
        self.one([0.005] * 60)
        self.assertNotIn("fell between two tasks", self.text)

    def test_tasks_with_one_reading_each_get_a_note(self):
        """No task is without a reading, so the other note does not appear. One reading does not resolve a task."""
        r, f, rows = self.one([F.STEP] * 60, "--budget-gb", "2")
        self.assertEqual(f["tasks_without_reading"], 0)
        single = sum(1 for x in rows if x["meter_readings"] == "1")
        self.assertGreater(2 * single, 60)
        self.assertIn(f"{single} of 60 tasks had only one meter reading, so joules per task and the 95% interval are rough",
                      f["notes"])
        self.assertEqual(r["budgets"][0]["file"], "a:1")                         # the decision stays: the file total is sound
        self.assertNotIn("had no meter reading of their own", self.text)
        self.one([5 * F.STEP] * 12)
        self.assertNotIn("only one meter reading", self.text)

    def test_readings_between_two_tasks_are_named_when_every_task_has_a_reading(self):
        _, f, _ = self.one([1.2 * F.STEP] * 60, gap_s=F.STEP)
        self.assertEqual(f["tasks_without_reading"], 0)
        self.assertRegex(" ".join(f["notes"]), r"\d+ meter readings fell between two tasks and are not counted, so the energy "
                                               "of the file is counted too low")
        self.assertLess(f["energy_j"], 0.75 * 50.0 * 1.2 * F.STEP * 60)
        self.one([1.2 * F.STEP] * 60)
        self.assertNotIn("fell between two tasks", self.text)

    def test_counts_of_an_energy_counter(self):
        """NVML format. A task without a reading gets an interpolated figure, which the note names."""
        bdir = self.root / "blocks/a_1"
        bdir.mkdir(parents=True)
        (bdir / "power.jsonl").write_text("".join(json.dumps({"t": i / 10, "e_mj": 1000 * i}) + "\n" for i in range(11)))
        mets = [{"task_id": t, "ts": z, "wall_s": z - a} for t, a, z in (("x", 0.12, 0.18), ("y", 0.19, 0.45), ("z", 0.45, 0.55))]
        self.assertEqual(O.reading_counts(str(self.root), "a:1", "counter", mets), ({"x": 0, "y": 3, "z": 1}, 0))
        self.assertIn("interpolated between two readings", O.reading_note("counter", 3, 1, 4, 0))


class Budget(Case):
    MODELS = {"small:1": {"answers": "y" * 7 + "n" * 5, "gb": 1.0, "busy_w": 2.0},
              "mid:1": {"answers": "y" * 9 + "n" * 3, "gb": 2.0, "busy_w": 9.0},
              "big:1": {"answers": "y" * 6 + "n" * 6, "gb": 3.0, "busy_w": 1.0}}

    def rows(self, *args):
        r = self.report({k: dict(v) for k, v in self.MODELS.items()}, *args)
        return r, {d["budget_gb"]: d for d in r["budgets"]}

    def test_strict_mode_withholds_ties_regardless_of_order_and_preserves_estimates(self):
        for names in (("a", "b"), ("b", "a")):
            models = {name: {"answers": "y" * 12} for name in names}
            estimated = self.report(models, "--budget-gb", "2", "--require-decision")
            self.assertEqual(self.rc, 0)
            self.assertIn(estimated["budgets"][0]["file"], names)
            with redirect_stderr(io.StringIO()):
                strict = self.report(models, "--budget-gb", "2", "--strict-decision")
            self.assertEqual(self.rc, 3)
            self.assertTrue(strict["strict_decision"])
            self.assertIsNone(strict["budgets"][0]["file"])
            self.assertIn("no clear energy advantage", strict["budgets"][0]["withheld_because"])
            self.assertEqual(strict["files"], estimated["files"])

    def test_strict_mode_checks_each_budget_and_all_competitors(self):
        models = {"a": {"answers": "y" * 12, "gb": 1},
                  "b": {"answers": "y" * 12, "gb": 2, "busy_w": 9},
                  "c": {"answers": "y" * 12, "gb": 3, "busy_w": [4, 8.2] * 6}}
        with redirect_stderr(io.StringIO()):
            r = self.report(models, "--budget-gb", "1,2,3", "--strict-decision")
        self.assertEqual(self.rc, 3)
        self.assertEqual([d["file"] for d in r["budgets"]], [None, "a", None])
        self.assertIn("fewer than two", r["budgets"][0]["withheld_because"])
        self.assertIn("no clear energy advantage", r["budgets"][-1]["withheld_because"])
        self.report(models, "--budget-gb", "2", "--strict-decision")
        self.assertEqual(self.rc, 0)

    def test_strict_mode_requires_enough_readings_and_solves(self):
        for kw, reason in (({"task_s": [0.001] * 6 + [0.2] * 6}, "meter readings"),
                           ({"answers": "y" * 9 + "nnn"}, "solved fewer"),
                           ({"idle": [4.0] * 100}, "unsteady idle")):
            models = {"a": {"answers": "y" * 12}, "b": {"answers": "y" * 12, "busy_w": 12, **kw}}
            with redirect_stderr(io.StringIO()):
                r = self.report(models, "--budget-gb", "2", "--strict-decision")
            self.assertEqual(self.rc, 3)
            self.assertIn(reason, r["budgets"][0]["withheld_because"])

    def test_lowest_joules_among_files_that_fit_and_solved_enough(self):
        r, d = self.rows("--budget-gb", "0.5,1", "--budget-gb", "2,4")
        self.assertEqual(r["min_solved"], 7)                                    # more than half of 12
        self.assertEqual({b: x["file"] for b, x in d.items()}, {0.5: None, 1: "small:1", 2: "small:1", 4: "small:1"})
        self.assertEqual(d[0.5]["withheld_because"], "no file fits")
        self.assertIn("only file that fits", d[1]["cautions"])
        self.assertTrue(any(c.startswith("mid:1 solved more tasks (9 against 7) and is the pick of the rule `joulepick run` "
                                         "uses, most tasks solved first; the two are not separable on solves")
                            for c in d[2]["cautions"]), d[2])
        self.assertIn("it rests on only 7 solved tasks", d[2]["cautions"])
        self.assertIn("  2 GB: small:1, ", self.text)
        self.assertIn("Check disk and memory limits separately.", self.text)

    def test_min_solved(self):
        _, d = self.rows("--budget-gb", "4", "--min-solved", "6")
        self.assertEqual(d[4]["file"], "big:1")
        _, d = self.rows("--budget-gb", "4", "--min-solved", "9")
        self.assertEqual(d[4]["file"], "mid:1")
        self.assertIn("it also solved the most tasks of the files that fit (lead unresolved)", d[4]["cautions"])
        _, d = self.rows("--budget-gb", "1", "--min-solved", "8")
        self.assertEqual((d[1]["file"], d[1]["withheld_because"]), (None, "no file that fits solved at least 8 tasks"))

    def test_a_decision_that_depends_on_a_loud_idle_window_is_withheld(self):
        """Another program uses 2 W while a:1 is measured, and is gone before b:1. a:1 needs less energy."""
        loud = {"answers": "y" * 12, "gb": 1.0, "idle": [5.0] * 100}
        quiet = {"answers": "y" * 12, "gb": 1.0, "busy_w": 6.5}
        r = self.report({"a:1": dict(loud, busy_w=8.0), "b:1": dict(quiet)}, "--budget-gb", "2")
        self.assertLess(r["files"]["b:1"]["ratio_ci95"][1], 1)                  # the table alone says the opposite
        d = r["budgets"][0]
        self.assertIsNone(d["file"])
        self.assertIn("the cheapest file depends on it: b:1 uses less energy than a:1 with one idle baseline for the whole run, "
                      "and more with the idle window before each file", d["withheld_because"])
        self.assertIn("  2 GB: no decision, the idle power changed during the run", self.text)
        self.assertTrue(any(n.startswith("the idle power changed during the run, so it cannot show whether b:1 or a:1 uses less "
                                         "energy: the ratio is 0.79 with") for n in r["notes"]), r["notes"])

        r = self.report({"a:1": dict(loud, busy_w=30.0), "b:1": dict(quiet)}, "--budget-gb", "2")
        self.assertEqual(r["budgets"][0]["file"], "b:1")                        # the same file with both baselines
        self.assertIn("another program may have been active in the idle window before a:1, so the energy figures of this run "
                      "are less certain. See the notes", r["budgets"][0]["cautions"])
        self.assertNotIn("cannot show whether", " ".join(r["notes"]))

        r = self.report({"a:1": dict(quiet, busy_w=8.0), "b:1": dict(quiet)}, "--budget-gb", "2")
        self.assertEqual(r["budgets"][0]["file"], "b:1")
        self.assertNotIn("less certain", " ".join(r["budgets"][0]["cautions"]))

    def test_a_third_file_that_turns_around_withholds_the_decision_too(self):
        """d:1 and b:1 are measured while another program uses 2 W, a:1 is not. a:1 and d:1 cannot be told apart."""
        wave, loud = [1, 1.1, .9, 1.05, .95] * 4, {"gb": 1.0, "idle": [5.0] * 100}
        r = self.report({"d:1": dict(loud, answers="y" * 18 + "nn", busy_w=[4.0 * w + 2 for w in wave]),
                         "b:1": dict(loud, answers="y" * 20, busy_w=[5.4 * w + 2 for w in wave[::-1]]),
                         "a:1": {"answers": "nn" + "y" * 18, "gb": 1.0, "busy_w": [5.8 * w for w in wave]}},
                        "--budget-gb", "2", n=20)
        self.assertIsNone(r["budgets"][0]["file"])
        self.assertIn("a:1 uses less energy than b:1 with one idle baseline", r["budgets"][0]["withheld_because"])

    def test_a_flagged_or_excluded_file_that_fits_withholds_the_decision(self):
        real = A.analyze

        def flagged(*a, **kw):
            res = real(*a, **kw)
            res["files"]["mid:1"]["warnings"].append("something is wrong")
            return res
        with patch.object(A, "analyze", flagged):
            _, d = self.rows("--budget-gb", "1,2")
        self.assertEqual((d[1]["file"], d[2]["file"]), ("small:1", None))
        self.assertEqual(d[2]["withheld_because"], "not valid: see flags (mid:1)")

    def test_a_file_above_the_budget_without_verdicts_is_named_with_its_reason(self):
        rows = [{"id": f"t{i}", "prompt": "p"} for i in range(3)]
        tasks, out = F.make(self.root, rows, {"a:1": {"answers": ["yes"] * 3, "gb": 1.0}, "b:1": {"answers": ["yes"] * 3, "gb": 2.0},
                                              "big:1": {"answers": ["yes", "yes", "odd"], "gb": 9.0}},
                            (None, "true"))
        prog = "import sys; sys.exit('odd' in open(sys.argv[1]).read() and 3)"
        with redirect_stdout(io.StringIO()) as buf:
            cli.main(["own-tasks", "--tasks", str(tasks), "--check", f'"{sys.executable}" -c "{prog}"', "--rescore",
                      "--out", str(out), "--budget-gb", "1,2,10"])
        self.assertIn("  1 GB: a:1, ", buf.getvalue())
        self.assertIn("  2 GB: no decision, not valid: see flags (big:1); big:1 is not among the files that fit, but it has "
                      "answers without a verdict\n", buf.getvalue())
        self.assertIn("  10 GB: no decision, not valid: see flags (big:1)\n", buf.getvalue())

    def test_bad_values(self):
        for args in (["--budget-gb", "0"], ["--budget-gb", "x"], ["--budget-gb", "nan"], ["--budget-gb", "2,2"],
                     ["--budget-gb", "2", "--min-solved", "0"], ["--min-solved", "2"], ["--strict-decision"]):
            with self.subTest(args=args), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as e:
                O.parse(["--mock", "--tasks", "t", "--match", "exact", *args])
            self.assertEqual(e.exception.code, 2)
        self.report({"a:1": {"answers": "y" * 12}})
        with redirect_stderr(io.StringIO()) as err, redirect_stdout(io.StringIO()):
            rc = cli.main(["own-tasks", "--rescore", "--out", str(self.out), "--tasks", str(self.root / "tasks.jsonl"),
                           "--match", "contains", "--budget-gb", "1", "--min-solved", "13"])
        self.assertEqual(rc, 2)
        self.assertIn("more than the 12 tasks", err.getvalue())

    def test_against_select_on_random_inputs(self):
        """The file is the plain minimum over what select.picks says fits, on many made-up summaries."""
        rng = random.Random(1)
        for _ in range(300):
            keys = [("own-tasks", str(i)) for i in range(9)]
            per = {f"f{i}": {k: {"j": rng.choice((1.0, 2.0, 5.0)), "solved": rng.random() < 0.6} for k in keys}
                   for i in range(rng.randint(1, 5))}
            summary, sizes = S.summarize(per), {f: rng.choice((0.5, 1.0, 2.0, None)) for f in per}
            budgets = (0.4, 1, 2)
            picks = S.picks(summary, sizes, budgets)
            for row in picks:
                row.update(not_valid_because=[], label="lead unresolved", energy_note=None)
            res = {"summary": summary, "per_task": per, "picks": picks, "files": {f: {"listed_gb": sizes[f]} for f in per}}
            for d, row in zip(O.decisions(res, {f: {"warnings": []} for f in per}, 3), picks):
                ok = [f for f in per if sizes[f] is not None and sizes[f] <= d["budget_gb"] and summary[f]["solves"] >= 3]
                self.assertEqual(d["files_that_fit"], row["n_fit"])
                self.assertEqual(d["file"] is None, not ok)
                if ok:
                    self.assertEqual(summary[d["file"]]["jps"], min(summary[f]["jps"] for f in ok))
                    self.assertEqual(d["most_solved"], row["pick"])


class Files(Case):
    def run_marked(self, *args):
        rows = [{"id": f"t{i}", "prompt": f"PROMPTMARK {i}", "reference": "yes", "note": "NOTEMARK"} for i in range(3)]
        prog = "import sys; t = open(sys.argv[1]).read(); print(t, file=sys.stderr); sys.exit('yes' not in t and 5)"
        tasks, self.out = F.make(self.root, rows, {"a:1": {"answers": ["yes ANSWERMARK\n", 'x,"y" ANSWERMARK \0', "yes"]}})
        with redirect_stdout(io.StringIO()) as buf:
            rc = cli.main(["own-tasks", "--tasks", str(tasks), "--check", f'"{sys.executable}" -c "{prog}"', "--rescore",
                           "--out", str(self.out), "--budget-gb", "2", *args])
        self.assertEqual(rc, 1)
        self.text = buf.getvalue()
        res = self.out / "results"
        return (res / "own_tasks_result.json").read_text(), (res / "own_tasks_per_task.csv").read_text()

    def test_no_prompt_or_answer_text_without_the_option(self):
        j, c = self.run_marked()
        for blob in (j, c, self.text, (self.out / "results/own_tasks_report.md").read_text()):
            for mark in ("PROMPTMARK", "ANSWERMARK", "NOTEMARK"):
                self.assertNotIn(mark, blob)
        self.assertIn("exit code 5", self.text)
        self.assertIn("ANSWERMARK", next((self.out / "blocks").glob("*/*.serial.jsonl")).read_text())

    def test_include_text(self):
        j, c = self.run_marked("--include-text")
        self.assertNotIn("ANSWERMARK", self.text + (self.out / "results/own_tasks_report.md").read_text())
        r = json.loads(j)["files"]["a:1"]["per_task"]
        self.assertEqual((r[1]["prompt"], r[1]["answer"]), ("PROMPTMARK 1", 'x,"y" ANSWERMARK \0'))
        rows = list(csv.DictReader(io.StringIO(c, newline="")))
        self.assertEqual((rows[0]["prompt"], rows[0]["answer"]), ("PROMPTMARK 0", "yes ANSWERMARK\n"))

    def test_contents(self):
        j, c = self.run_marked()
        r = json.loads(j, parse_constant=self.fail)
        self.assertEqual((r["schema"], r["schema_version"], r["simulated"]), ("joulepick-own-tasks", 1, True))
        self.assertRegex(r["tasks_sha256"], "^[0-9a-f]{64}$")
        self.assertEqual((r["check"]["kind"], r["energy"]["source"], r["energy"]["scope"]), ("command", "mock", "simulated"))
        self.assertEqual(r["settings"]["max_tokens"], 768)
        f = r["files"]["a:1"]
        self.assertEqual((f["listed_gb"], f["solved"], f["joules_per_solved_task"]), (1.0, 2, None))
        self.assertEqual([t["verdict"] for t in f["per_task"]], ["pass", "no verdict", "pass"])
        self.assertTrue(math.isclose(sum(t["joules"] for t in f["per_task"]), f["energy_j"]))
        self.assertAlmostEqual(f["energy_j"], 3 * 0.2 * 6.0, delta=0.4)
        rows = list(csv.DictReader(io.StringIO(c, newline="")))
        self.assertEqual(list(rows[0]), O.CSV_COLS)
        for row, t in zip(rows, f["per_task"]):
            self.assertEqual((row["schema"], row["schema_version"], row["simulated"], row["energy_scope"]),
                             ("joulepick-own-tasks", "1", "1", "simulated"))
            self.assertEqual((row["task_id"], row["verdict"], float(row["seconds"])), (t["id"], t["verdict"], t["seconds"]))
            self.assertAlmostEqual(float(row["joules"]), t["joules"], places=5)
            self.assertEqual((row["tasks_sha256"], row["check_id"]), (r["tasks_sha256"], r["check"]["id"]))
            self.assertEqual((row["file_solved"], row["file_joules_per_solved_task"]), ("2", ""))
        for p in (self.out / "results").iterdir():
            self.assertNotIn(b"\r", p.read_bytes(), p)


class OtherServer(Case):
    """--api openai against a stand-in. No llama.cpp, LM Studio or vLLM was run."""

    def serve(self, busy, answer="yes", why="stop", special=None, fingerprints=(), listed=("org/a", "b"), reported=None):
        """special: {prompt: (message, finish reason)} for replies that differ from the usual one.
        fingerprints: the system_fingerprint of each reply in turn, the last one repeated. Without it replies have none."""
        self.bodies, outer = [], self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def reply(self, obj):
                b = json.dumps(obj).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                try:
                    self.wfile.write(b)
                except ConnectionError:
                    pass

            def do_GET(self):
                self.reply({"data": [{"id": x} for x in listed]} if self.path == "/v1/models" else {})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.bodies.append((self.path, body))
                busy.set(+1, 10.0)
                time.sleep(0.1)
                busy.set(-1)
                message, end = (special or {}).get(body["messages"][0]["content"], ({"content": answer}, why))
                n = len(outer.bodies) - 1
                extra = {"system_fingerprint": fingerprints[min(n, len(fingerprints) - 1)]} if fingerprints else {}
                name = (reported or {}).get(n, body["model"])
                self.reply({**extra, "model": name, "choices": [{"message": dict({"role": "assistant"}, **message),
                                                              "finish_reason": end}],
                            "usage": {"completion_tokens": 5, "prompt_tokens": 7}})
        s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=s.serve_forever, daemon=True).start()
        self.addCleanup(s.server_close)
        self.addCleanup(s.shutdown)
        return f"http://127.0.0.1:{s.server_address[1]}/v1"

    def go(self, *models, meter=P.MockSampler, url=None, **server):
        class Meter(meter):
            name = "fakemeter"

            def describe(self):
                return dict(super().describe(), source=self.name)
        busy = self.busy = self.busy if url else P.Busy()           # url: the server of the command before
        tasks = self.root / "tasks.jsonl"
        tasks.write_text("".join(json.dumps({"id": i, "prompt": "p " + i, "reference": "yes"}) + "\n" for i in "ab"))
        a = O.parse([*models, "--tasks", str(tasks), "--match", "exact", "--api", "openai", "--base-url",
                     url or self.serve(busy, **server) + "/", "--out", str(self.root / "run"), "--allow-battery",
                     "--budget-gb", "2", "--max-tokens", "50"])
        a.idle_s, a.cooldown_s, a.retry_wait_s = 0.3, 0, 0.1
        with patch.object(O.P, "build", return_value=Meter(busy)), patch.object(O.runner, "live_probe", return_value="fake"), \
                redirect_stdout(io.StringIO()) as buf:
            try:
                return O.run(a)
            finally:
                self.text = buf.getvalue()

    def test_a_name_that_is_a_path(self):
        """A server that was started with a path can list that path as the name of its model."""
        names = ("./m", "../models/x.gguf", ".hidden/y")
        r = self.go(*(n + "=1" for n in names), listed=names)
        self.assertEqual({t: f["solved"] for t, f in r["files"].items()}, dict.fromkeys(names, 2))
        self.assertEqual(r["excluded"], {})
        self.assertFalse([p.name for p in (self.root / "run/blocks").iterdir() if p.name.startswith(".")])

    def test_fallback_on_load_or_on_one_task_stops_without_retry(self):
        for n, name in ((0, "fallback"), (2, "fallback"), (1, None)):
            with self.subTest(request=n, model=name):
                shutil.rmtree(self.root / "run", ignore_errors=True)
                with self.assertRaisesRegex(SystemExit, "server reported 'fallback'|did not identify"):
                    self.go("org/a=1", "b=1", reported={n: name})
                self.assertEqual(len(self.bodies), n + 1)
                block = json.loads(next((self.root / "run/blocks").glob("*/block.json")).read_text())
                self.assertFalse(block["complete"])
                self.assertFalse((self.root / "run/results/own_tasks_result.json").exists())

    def test_wrong_role_stops_the_run(self):
        with self.assertRaisesRegex(SystemExit, "one assistant reply"):
            self.go("org/a=1", special={"p a": ({"role": "user", "content": "yes"}, "stop")})
        self.assertEqual(len(self.bodies), 2)

    def test_fallback_to_completed_model_does_not_create_a_winner(self):
        with self.assertRaisesRegex(SystemExit, "requested model 'b' but the server reported 'org/a'"):
            self.go("org/a=1", "b=1", reported={4: "org/a"})
        r = json.loads((self.root / "run/results/own_tasks_result.json").read_text())
        self.assertEqual(list(r["files"]), ["org/a"])
        decision = r["budgets"][0]
        self.assertIsNone(decision["file"])
        self.assertIsNone(decision["most_solved"])
        self.assertIn("not valid: see flags (b)", decision["withheld_because"])
        self.assertIn("not measured yet", " ".join(r["excluded"]["b"]))

    def test_rescore_withholds_unattributed_or_mixed_model_metrics(self):
        r = self.go("org/a=1")
        self.assertEqual(r["budgets"][0]["file"], "org/a")
        run = self.root / "run"
        path = next((run / "blocks").glob("*/*.metrics.jsonl"))
        rows = [json.loads(x) for x in path.read_text().splitlines()]
        self.assertTrue(all(row["model"] == row["requested_model"] == "org/a" for row in rows))
        for key in ("model", "requested_model"):
            changed = [dict(row) for row in rows]
            if key == "requested_model":
                del changed[-1][key]
            else:
                changed[-1][key] = "fallback"
            path.write_text("".join(json.dumps(row) + "\n" for row in changed))
            args = O.parse(["--rescore", "--out", str(run), "--tasks", str(self.root / "tasks.jsonl"),
                            "--match", "exact", "--budget-gb", "2"])
            with redirect_stdout(io.StringIO()):
                result = O.run(args)
            self.assertIsNone(result["budgets"][0]["file"])
            self.assertIn("which model", result["files"]["org/a"]["undefined_because"])

    def test_names_that_would_share_a_folder(self):
        with self.assertRaisesRegex(SystemExit, "would share one folder"):
            self.go("Qwen=1", "qwen=2", listed=("Qwen", "qwen"))
        self.go("org/a=1", listed=("org/a", "org_a"))
        if (self.root / "run/BLOCKS").exists():                                 # a disk that ignores the case
            (self.root / "run/blocks/org_a").rename(self.root / "run/blocks/ORG_a")
            (self.root / "run/blocks/ORG_a/block.json").rename(self.root / "saved.json")
            with self.assertRaisesRegex(SystemExit, "a model with the same name in other letter case"):
                self.go("org/a=1", listed=("org/a", "org_a"))
            (self.root / "saved.json").rename(self.root / "run/blocks/ORG_a/block.json")
            (self.root / "run/blocks/ORG_a").rename(self.root / "run/blocks/org_a")
        with self.assertRaisesRegex(SystemExit, "already holds org/a, and org_a would use the same folder"):
            self.go("org_a=1", listed=("org/a", "org_a"))

    def test_a_run_with_and_without_a_size(self):
        r = self.go("org/a=1.5", "b")
        self.assertEqual({t: (f["listed_gb"], f["solved"]) for t, f in r["files"].items()}, {"org/a": (1.5, 2), "b": (None, 2)})
        self.assertGreater(r["files"]["b"]["energy_j"], 0.7 * 10 * 0.2)
        self.assertEqual(r["budgets"][0]["files_that_fit"], 1)
        notes = " ".join(r["notes"])
        self.assertIn("no listed size was given for b, so the budget lines leave it out", notes)
        self.assertIn("JoulePick does not ask this server to unload a model", notes)
        self.assertEqual([(p, b["model"], b["messages"][0]["content"], b["max_tokens"]) for p, b in self.bodies[:3]],
                         [("/v1/chat/completions", "org/a", "Hi", 1), ("/v1/chat/completions", "org/a", "p a", 50),
                          ("/v1/chat/completions", "org/a", "p b", 50)])
        self.assertEqual((self.bodies[1][1]["temperature"], self.bodies[1][1]["seed"]), (0.0, 42))

    def recorded(self, r):
        """The field of the JSON result, checked against session.json."""
        s = json.loads((self.root / "run/session.json").read_text())
        self.assertEqual(s["own_tasks"]["server_reported_fingerprints"], r["server_reported_fingerprints"])
        return r["server_reported_fingerprints"]

    def test_the_fingerprint_of_the_replies_is_recorded(self):
        r = self.go("org/a", "b", fingerprints=["b1-c0ffee"])
        self.assertEqual(self.recorded(r), {"org/a": ["b1-c0ffee"], "b": ["b1-c0ffee"]})
        head = self.text.split("Notes:")[0]
        self.assertIn("\nServer: system_fingerprint b1-c0ffee (reported by the server in its replies, not checked)\n", head)
        self.assertEqual({p for p, _ in self.bodies}, {"/v1/chat/completions"})    # nothing new is asked
        self.assertEqual(len(self.bodies), 6)                                     # a load and two tasks per model

    def test_replies_without_a_fingerprint(self):
        for given in ((), [None], [7], [""]):
            with self.subTest(given=given):
                shutil.rmtree(self.root / "run", ignore_errors=True)
                self.assertEqual(self.recorded(self.go("org/a", fingerprints=given)), {"org/a": [None]})
                self.assertIn("Server: its replies carried no system_fingerprint, so this report cannot say which server it was",
                              self.text)

    def test_a_fingerprint_that_changes(self):
        r = self.go("org/a", "b", fingerprints=["one", "one", "one", "one", "two\x1b[2J"])
        self.assertEqual(self.recorded(r), {"org/a": ["one"], "b": ["one", "two\x1b[2J"]})
        self.assertIn("system_fingerprint one, two\\x1b[2J (reported by the server in its replies, not checked). It changed "
                      "during the run", self.text)
        shutil.rmtree(self.root / "run")
        self.assertEqual(self.recorded(self.go("org/a", fingerprints=["one", None])), {"org/a": ["one", None]})
        self.assertIn("system_fingerprint one, none (reported", self.text)

    def test_a_continued_run_keeps_the_fingerprints_of_finished_models(self):
        self.go("org/a", fingerprints=["one", "one", "one", "two"])
        url = json.loads((self.root / "run/session.json").read_text())["settings"]["base_url"]
        r = self.go("org/a", "b", url=url)
        self.assertEqual(self.recorded(r), {"org/a": ["one"], "b": ["two"]})
        self.assertIn("system_fingerprint one, two (reported", self.text)

    def test_a_folder_from_before_the_record(self):
        self.assertIn("no system_fingerprint was recorded", O.server_line(None, ["a"]))
        self.assertIn("None was recorded for b", O.server_line({"a": ["one"]}, ["a", "b"]))

    def test_a_reply_without_finished_text_stops_the_file(self):
        with self.assertRaisesRegex(SystemExit, "org/a: the server failed to load the model: .*finish_reason 'tool_calls'"):
            self.go("org/a", why="tool_calls")

    def test_a_reply_the_token_limit_ended_before_any_text(self):
        """Reasoning in a field of its own and no text. The model loads, and the task counts as not solved."""
        for message in ({"content": None, "reasoning_content": "Okay"}, {"reasoning_content": "Okay"}, {"content": ""}):
            with self.subTest(message=message):
                shutil.rmtree(self.root / "run", ignore_errors=True)
                f = self.go("org/a", special={"Hi": (message, "length"), "p b": (message, "length")})["files"]["org/a"]
                self.assertEqual([t["verdict"] for t in f["per_task"]], ["pass", "fail"])
                self.assertIn("50% of answers stopped at the token cap, which then decides solves", f["notes"])

    def test_replies_that_still_stop_the_file(self):
        call = {"content": None, "tool_calls": [{"id": "x"}]}
        for message, why in ((call, "length"), (call, "tool_calls"), ({"content": None}, "stop"), ({"content": 5}, "length"),
                             ("text", "stop")):
            with self.subTest(message=message, why=why):
                shutil.rmtree(self.root / "run", ignore_errors=True)
                with patch.object(V.OpenAIClient, "api", lambda c, path, payload=None, timeout=0: {
                        "choices": [{"message": message, "finish_reason": why}]}), self.assertRaises(V.OllamaError):
                    V.OpenAIClient("http://127.0.0.1:1/v1").chat("m", "p")

    def test_a_gpu_meter_gives_no_budget_decision_and_says_why(self):
        r = self.go("org/a=1.0", "b=2.0", meter=P.MockCounterSampler)
        self.assertEqual(r["budgets"][0]["file"], None)
        self.assertIn("warning: with --api openai JoulePick cannot tell whether a model is fully on the GPU", self.text)
        self.assertIn("--budget-gb names no file", " ".join(r["notes"]))
        for f in r["files"].values():
            self.assertIn("could not confirm that the model was fully on the GPU (JoulePick does not read it from this "
                          "server)", f["warnings"])
        self.assertNotIn("Ollama", self.text)

    def test_a_name_the_server_does_not_list(self):
        with self.assertRaisesRegex(SystemExit, "does not list c. It lists: org/a, b"):
            self.go("c")

    def test_addresses_and_names(self):
        for url in ("http://127.0.0.1:8080/v1", "http://localhost:1234/v1/", "http://[::1]:8000/v1"):
            self.assertEqual(V.base_url(url), url.rstrip("/"))
        for url in ("", "https://api.example.com/v1", "http://192.168.0.2/v1", "http://localhost.example.com/v1",
                    "http://user@127.0.0.1/v1", "ftp://127.0.0.1", "http://127.0.0.1:99999/v1"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                V.base_url(url)
        self.assertEqual(V.named_sizes(["a=1.9", "b", "c=d", "e=f=2"]), {"a": 1.9, "b": None, "c=d": None, "e=f": 2.0})
        for bad in (["a=0"], ["a=nan"], ["=2"], ["a", "a=2"]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                V.named_sizes(bad)


class Guide(Case):
    def blocks(self, guide=GUIDE):
        """The ```sh blocks of a guide. A block for a real model is marked with a comment as not run here."""
        text = re.sub(r"^<!-- not run by the tests -->\n```sh\n", "```sh\n# Not run\n", guide.read_text(encoding="utf-8"),
                      flags=re.M)
        return re.findall(r"^```sh\n(.*?)^```$", text, re.S | re.M)

    def run_blocks(self, guide, at_least):
        """What each block prints when it is run as printed, one after the other in an empty folder."""
        blocks = [b for b in self.blocks(guide) if not b.startswith("# Not run")]
        self.assertGreaterEqual(len(blocks), at_least)
        bin_ = self.root / "bin"
        bin_.mkdir()
        (bin_ / "joulepick").write_text(f'#!/bin/sh\nPYTHONPATH="{ROOT / "src"}" exec "{sys.executable}" -B -m joulepick "$@"\n')
        (bin_ / "joulepick").chmod(0o755)
        os.symlink(sys.executable, bin_ / "python3")
        work = self.root / "work"
        work.mkdir()
        env = {k: v for k, v in os.environ.items() if not k.endswith("_KEY")}
        env["PATH"] = f"{bin_}{os.pathsep}{env['PATH']}"
        outputs = []
        for i, b in enumerate(blocks):
            with self.subTest(block=i):
                p = subprocess.run(["sh", "-e", "-c", b], cwd=work, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   universal_newlines=True, timeout=300)
                self.assertEqual(p.returncode, 0, b + p.stdout + p.stderr)
                outputs.append(p.stdout)
        return outputs

    def test_the_example_of_the_short_guide_gives_its_table(self):
        got = {x.split()[0]: x.split()[2] for x in self.run_blocks(SHORT_GUIDE, 1)[0].splitlines() if x.startswith("mock-coder")}
        shown = re.findall(r"^\| (mock-coder\S+) \| (\S+) \|", SHORT_GUIDE.read_text(encoding="utf-8"), re.M)
        self.assertEqual(len(shown), 3)
        self.assertEqual(got, dict(shown))

    def test_every_example_runs_as_printed_in_an_empty_folder(self):
        outputs = self.run_blocks(GUIDE, 6)
        # the printed result of the first example, apart from the simulated energy figures
        shown = re.search(r"^```\n(joulepick: energy per solved task.*?)^```$", GUIDE.read_text(encoding="utf-8"), re.S | re.M)
        got = outputs[0][outputs[0].index("joulepick: energy per solved task"):]
        self.assertEqual(self.lines(got), self.lines(shown.group(1)))

    def test_simulated_report_allows_only_the_documented_timing_note(self):
        report = "mock-coder:small-q4_K_M  0.986  1/3  2.3"
        note = ("  - mock-coder:small-q4_K_M: 1 meter readings fell between two tasks and are not counted, "
                "so the energy of the file is counted too low")
        self.assertEqual(self.lines(report + "\n" + note), self.lines(report))
        for other in (note.replace("small-q4_K_M", "unknown"), note + " extra", "  - no meter readings"):
            self.assertNotEqual(self.lines(report + "\n" + other), self.lines(report))
        self.assertNotEqual(self.lines(report.replace("1/3", "0/3") + "\n" + note), self.lines(report))

    @staticmethod
    def lines(text):
        """Every line of a report. In a table row keep the name, the size and the solved count."""
        out = []
        for x in text.strip().splitlines():
            # The simulated meter samples on a separate thread. A reading can land
            # between tasks. The reporting tests above check this warning directly.
            if re.fullmatch(r"  - mock-coder:(?:small-q4_K_M|medium-q4_K_M|large-q2_K): [1-9]\d* meter readings "
                            r"fell between two tasks and are not counted, so the energy of the file is counted too low", x):
                continue
            if x.startswith("mock-coder"):
                x = " ".join(x.split()[:3])
            x = "Run:" if x.startswith("Run: started ") else x           # the date and the machine
            # simulated: the counts differ from run to run, and on a slow computer fewer files are named
            x = re.sub(r"(Meter readings of all tasks together:).*", r"\1 N", x)
            out.append(re.sub(r"about \d+ meter", "about N meter", x.rstrip()))
        return out

    def test_the_test_running_check(self):
        """run_tests.py of the guide on right answers, wrong ones and some that would fool a simple exit status."""
        block = next(b for b in self.blocks() if "run_tests.py" in b)
        for name in ("run_tests.py", "test_add.py"):
            (self.root / name).write_text(re.search(rf"cat > {name} <<'EOF'\n(.*?)^EOF$", block, re.S | re.M).group(1))
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        os.chdir(self.root)
        good = "def add(a, b):\n    return a + b\n"
        for answer, test, want in (
                (good, "test_add.py", "pass"), (f"Here:\n```python\n{good}```\nDone.", "test_add.py", "pass"),
                (good.replace("+", "-"), "test_add.py", "fail"), ("I cannot do that", "test_add.py", "fail"),
                ("import sys\nsys.exit(0)\n" + good, "test_add.py", "fail"), ("import os\nos._exit(0)", "test_add.py", "fail"),
                ("import os\nassert 'MARK_KEY' not in os.environ\n" + good, "test_add.py", "pass"),
                ("while True: pass", "test_add.py", "fail"), (good, "missing.py", "error")):
            with self.subTest(answer=answer, test=test), patch.dict(os.environ, MARK_KEY="x"):
                r = C.run_check([sys.executable, "run_tests.py", "test_add.py"], {"id": "add", "test": test}, answer, 60)
                self.assertEqual(r["status"], want, r)
        # an answer that prints without end: the 10 s limit holds and the output is not collected
        (self.root / "loop.txt").write_text('while True:\n    print("x" * 1000)\n' + good)
        (self.root / "t.json").write_text('{"id": "add", "test": "test_add.py"}')
        meter = ("import resource, subprocess, sys\nrc = subprocess.run([sys.executable, 'run_tests.py', 'loop.txt']).returncode\n"
                 "print(rc, resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)")
        t0 = time.monotonic()
        p = subprocess.run([sys.executable, "-c", meter], env=dict(os.environ, JOULEPICK_TASK_FILE="t.json"),
                           stdout=subprocess.PIPE, timeout=120)
        rc, peak = map(int, p.stdout.split())
        self.assertEqual(rc, 1)
        self.assertLess(time.monotonic() - t0, 100)       # the answer never ends by itself
        self.assertLess(peak * (1 if sys.platform == "darwin" else 1024), 300e6)

    def test_words(self):
        text = GUIDE.read_text(encoding="utf-8")
        for f in (GUIDE, ROOT / "README.md"):
            for line in f.read_text(encoding="utf-8").splitlines():
                if "own-tasks" in line and f != GUIDE:
                    self.assertNotIn("0.1.0", line)
        self.assertNotIn("0.1.0", text)
        self.assertNotIn("a measured run is pending", text)
        self.assertIn("ran twice with real models and a real meter, on 2026-12-22, on a machine that was not quiet", text)
        self.assertIn("`session.json` holds the full path of the meter program", text)
        for f in (GUIDE, SHORT_GUIDE, *(ROOT / "src/joulepick").glob("own*.py"), *(ROOT / "tests").glob("*own_tasks*.py")):
            self.assertNotRegex(f.read_text(encoding="utf-8"), "[\u2013\u2014]", str(f))

    def test_every_option_is_in_the_guide_and_every_option_of_the_guide_exists(self):
        have = {s for a in O.parser()._actions for s in a.option_strings if s.startswith("--")}
        text = GUIDE.read_text(encoding="utf-8")
        self.assertEqual({x for x in have - {"--help"} if x not in text}, set())
        used = set(re.findall(r"(?<![\w-])--[a-z][a-z-]+", text))
        self.assertEqual(used - have - {"--no-deps", "--fresh-output", "--own-tasks"}, set())     # of pip, report, doctor


if __name__ == "__main__":
    unittest.main()
