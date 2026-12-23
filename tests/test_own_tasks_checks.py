"""The checks of `joulepick own-tasks`: the built-in matches, and which check a solved count belongs to."""
import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
from joulepick import cli, ownchecks as C, owntasks as O, runner  # noqa: E402
import own_tasks_folder as F  # noqa: E402

PY = sys.executable


def solved(kind, answer, reference="", timeout=30, **fields):
    task = dict({"id": "t", "prompt": "p"}, **({"reference": reference} if kind != "regex" else {}), **fields)
    return C.Check(None, kind, timeout, [task], "sha").verdict(task, answer)["status"]


class Matches(unittest.TestCase):
    def table(self, kind, reference, right, wrong):
        for want, answers in (("pass", right), ("fail", wrong)):
            for a in answers:
                with self.subTest(kind=kind, answer=a):
                    self.assertEqual(solved(kind, a, reference), want)

    def test_exact(self):
        self.table("exact", " Paris\n", ["Paris", "\n  Paris \t\n"], ["paris", "Paris.", "Pa ris", "", "```\nParis\n```"])

    def test_contains(self):
        self.table("contains", " 42 ", ["42", "It is 42.", "```\n42\n```", "142"], ["4 2", "forty-two", ""])
        self.table("contains", "Paris", ["It is Paris"], ["It is paris", "PARIS"])

    def test_regex(self):
        for pattern, answer, want in ((r"\b42\b", "it is 42.", "pass"), (r"\b42\b", "it is 142", "fail"),
                                      (r"(?i)^paris\W*$", "PARIS.\n", "pass"), (r"^b$", "a\nb", "fail"),
                                      (r"(?m)^b$", "a\nb", "pass"), ("caf\u00e9", "un caf\u00e9", "pass"), (r"a\r\nb", "a\r\nb", "pass")):
            with self.subTest(pattern=pattern, answer=answer):
                self.assertEqual(solved("regex", answer, pattern=pattern), want)

    def test_regex_that_does_not_end_is_a_timeout(self):
        t0 = time.monotonic()
        self.assertEqual(solved("regex", "a" * 64 + "b", timeout=1, pattern=r"(a|aa)+$"), "timeout")
        self.assertLess(time.monotonic() - t0, 300)       # without the limit this search runs for hours

    def test_json(self):
        ref = '{"a": 1, "b": [true, null, "x"]}'
        self.table("json", ref,
                   [ref, '{"b":[true,null,"x"],"a":1.0}', f"```json\n{ref}\n```", f"\n```\n{ref}\n```\n", f"````\r\n{ref}\r\n````"],
                   ['{"a": 1, "b": [null, true, "x"]}', '{"a": true, "b": [true, null, "x"]}', '{"a": 1}', "", "{",
                    f"Here it is:\n```json\n{ref}\n```", f"```json\n{ref}\n```\nDone.", f"```json\n{ref}",
                    f"```json\n{ref}\n```\n```json\n{ref}\n```", ref + ref, '{"a": 2, "a": 1, "b": [true, null, "x"]}',
                    "[" * 100000, '{"a": NaN, "b": [true, null, "x"]}'])
        self.table("json", "true", ["true"], ["1", '"true"', "True"])
        self.table("json", '"```"', ['```\n"```"\n```'], ["```"])

    def test_json_nested_deeper_than_python_compares_is_not_solved_and_does_not_crash(self):
        deep = "[" * 700 + "]" * 700
        self.assertIn(solved("json", deep, deep), ("pass", "fail"))

    def test_missing_fields_and_invalid_references_stop_before_measuring(self):
        for kind, task, words in (
                ("exact", {}, "needs \"reference\""), ("contains", {"reference": " \n"}, "needs \"reference\""),
                ("json", {"reference": "{ok: 1}"}, "is not JSON"), ("json", {"pattern": "x"}, "needs \"reference\""),
                ("regex", {"reference": "x"}, "needs \"pattern\""), ("regex", {"pattern": 3}, "needs \"pattern\""),
                ("regex", {"pattern": "("}, "not a valid Python regular expression")):
            with self.subTest(kind=kind, task=task), tempfile.TemporaryDirectory() as tmp:
                f, out = Path(tmp) / "t.jsonl", Path(tmp) / "run"
                f.write_text(json.dumps(dict({"id": "one", "prompt": "p"}, **task)))
                err = io.StringIO()
                with redirect_stderr(err), redirect_stdout(io.StringIO()):
                    rc = cli.main(["own-tasks", "--mock", "--tasks", str(f), "--match", kind, "--out", str(out)])
                self.assertEqual(rc, 2)
                self.assertIn(words, err.getvalue())
                self.assertIn("'one'", err.getvalue())
                self.assertFalse(out.exists())

    def test_check_and_match_exclude_each_other_and_one_is_needed(self):
        for args in (["--check", "true", "--match", "exact"], []):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as e:
                O.main(["--mock", "--tasks", "t", *args])
            self.assertEqual(e.exception.code, 2)


class Command(unittest.TestCase):
    def test_megabytes_of_output_and_odd_answers(self):
        prog = ("import os, sys\nfor i in range(300):\n    os.write(1, b'o' * 65536); os.write(2, b'e' * 65536)\n"
                "os.write(2, b'the end'); sys.exit(os.path.getsize(sys.argv[1]) != 5000001)")
        r = C.run_check([PY, "-c", prog], {"id": "a 'b' \"c\" ../../x"}, "\ud800" + "x" * 5_000_000, 60)
        self.assertEqual(r["status"], "pass")
        self.assertTrue(r["stderr"].endswith("the end"))
        self.assertLessEqual(len(r["stderr"]), C.STDERR_KEEP)

    def test_a_program_that_left_the_group_does_not_hold_the_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            pid = os.path.join(tmp, "pid")
            prog = (f"import subprocess, sys; p = subprocess.Popen(['sleep', '300'], start_new_session=True); "
                    f"open({pid!r}, 'w').write(str(p.pid)); sys.exit(1)")
            t0 = time.monotonic()
            status = C.run_check([PY, "-c", prog], {"id": "a"}, "x", 200)["status"]
            took = time.monotonic() - t0
            with open(pid) as f:
                os.kill(int(f.read()), signal.SIGKILL)    # it must still run: it would hold the check for 300 s
        self.assertEqual(status, "fail")
        self.assertLess(took, 100)


class Folder(unittest.TestCase):
    """The saved answers are "yes 1", "yes", "no" and "yes", "yes 1", "yes 1" for two models."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.rows = [{"id": f"t{i}", "prompt": f"p{i}", "reference": "yes"} for i in range(3)]
        self.tasks, self.out = F.make(self.root, self.rows, {
            "m:1": {"answers": ["yes 1", "yes", "no"]}, "n:1": {"answers": ["yes", "yes 1", "yes 1"], "busy_w": 9.0}})
        self.assertEqual(self.go("--match", "contains", "--rescore")[0], 0)
        shutil.rmtree(self.out / O.EARLIER, ignore_errors=True)
        s = self.session()                      # as a first run leaves it
        s["own_tasks"]["earlier_checks"] = []
        (self.out / "session.json").write_text(json.dumps(s))

    def session(self):
        return json.loads((self.out / "session.json").read_text())

    def result(self):
        return json.loads((self.out / "results/own_tasks_result.json").read_text())

    def solved(self):
        return [f["solved"] for f in self.result()["files"].values()]

    def go(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                rc = cli.main(["own-tasks", "--tasks", str(self.tasks), "--out", str(self.out), *args])
            except SystemExit as e:
                rc = e.code
        return rc, out.getvalue(), err.getvalue()

    def snapshot(self):
        return {str(p.relative_to(self.out)): p.read_bytes() for p in self.out.rglob("*") if p.is_file()}

    def stopped(self, *args, words=()):
        before = self.snapshot()
        rc, out, _ = self.go(*args)
        self.assertIsInstance(rc, str)
        for w in words:
            self.assertIn(w, rc)
        self.assertEqual(self.snapshot(), before)

    def test_another_check_or_timeout_stops(self):
        self.assertEqual(self.solved(), [2, 3])
        both = ("new --out folder", "--rescore")
        self.stopped("--mock", "--match", "exact", words=(*both, "then: --match contains", "now:  --match exact"))
        self.stopped("--mock", "--check", "true", words=(*both, "now:  --check true"))
        self.stopped("--mock", "--match", "contains", "--check-timeout", "5", words=(*both, "--check-timeout 5"))

    def test_rescore_uses_the_new_check_keeps_the_old_verdicts_and_measures_nothing(self):
        before = self.snapshot()
        with patch.object(runner, "run_block", side_effect=AssertionError("measured")):
            rc, out, _ = self.go("--match", "exact", "--rescore")
        self.assertEqual((rc, self.solved()), (0, [1, 1]))
        after = self.snapshot()
        for name, blob in before.items():
            if name.startswith("blocks") and not name.endswith("serial.jsonl"):
                self.assertEqual(after[name], blob, name)
        r = self.result()
        self.assertEqual(r["check"]["match"], "exact")
        self.assertIn("(--match exact)", out)
        self.assertIn("the energy was not measured again. Before: --match contains --check-timeout 60. "
                      "Its verdicts are in earlier_verdicts/001.jsonl", out)
        rows = [json.loads(x) for x in (self.out / "earlier_verdicts/001.jsonl").read_text().splitlines()]
        self.assertEqual((rows[0]["check"]["match"], rows[0]["simulated"]), ("contains", True))
        self.assertEqual([(x["model"], x["verdict"]["pass"]) for x in rows[1:]],
                         [("m:1", True), ("m:1", True), ("m:1", False), ("n:1", True), ("n:1", True), ("n:1", True)])
        self.assertEqual(self.go("--match", "contains", "--rescore")[0], 0)            # and a third time
        self.assertEqual(self.solved(), [2, 3])
        self.assertEqual([c["check"]["match"] for c in self.result()["earlier_checks"]], ["contains", "exact"])
        self.assertTrue((self.out / "earlier_verdicts/002.jsonl").exists())

    def test_rescore_with_a_check_that_fails_gives_no_figure(self):
        rc, out, err = self.go("--rescore", "--check", "false")                        # the references are tried first
        self.assertEqual((rc, self.solved()), (2, [2, 3]))
        self.assertIn("does not pass the reference answer of task 't0'", err)
        rc, out, _ = self.go("--rescore", "--check", f'"{PY}" -c "import sys; sys.exit(open(sys.argv[1]).read() != \'yes\' and 7)"')
        self.assertEqual((rc, self.solved()), (1, [1, 1]))
        self.assertEqual([f["joules_per_solved_task"] for f in self.result()["files"].values()], [None, None])
        self.assertIn("1/3, 2 no verdict", out)

    def test_rescore_checks_models_an_earlier_command_did_not_name(self):
        s = self.session()
        s["models_order"], s["files"] = ["m:1"], {"m:1": s["files"]["m:1"]}
        (self.out / "session.json").write_text(json.dumps(s))
        self.go("--match", "exact", "--rescore")
        self.assertEqual(list(self.result()["files"]), ["m:1"])
        want = self.session()["own_tasks"]["check"]["id"]
        for line in (self.out / "blocks/n_1/n_1.own-tasks.serial.jsonl").read_text().splitlines():
            self.assertEqual(json.loads(line)["check_id"], want)

    def test_a_stop_at_any_moment_of_rescore_never_mixes_checks(self):
        real, start = os.replace, self.root / "start"
        shutil.copytree(self.out, start)
        moments = 0
        for k in range(20):
            shutil.rmtree(self.out)
            shutil.copytree(start, self.out)
            calls = []

            def replace(a, b):
                calls.append(b)
                if len(calls) > k:
                    raise KeyboardInterrupt
                real(a, b)
            with patch.object(os, "replace", replace):
                rc = self.go("--match", "exact", "--rescore")[0]
            # whichever report is in the folder, its count belongs to the check it names
            self.assertEqual(self.solved(), {"contains": [2, 3], "exact": [1, 1]}[self.result()["check"]["match"]])
            named = self.session()["own_tasks"]["check"]
            rows = [json.loads(x) for p in self.out.glob("blocks/*/*.serial.jsonl") for x in p.read_text().splitlines()]
            if any(x["check_id"] != named["id"] for x in rows):
                with self.assertRaisesRegex(SystemExit, "not made by the check"):
                    O.summarize(str(self.out), self.rows)
            self.assertEqual(self.go("--match", "exact", "--rescore")[0], 0)
            self.assertEqual(self.solved(), [1, 1])
            # the report names the check that really made the verdicts it says were replaced
            text = (self.out / "results/own_tasks_report.md").read_text()
            self.assertIn("Before: --match contains --check-timeout 60. Its verdicts are in ", text)
            for c in self.session()["own_tasks"]["earlier_checks"]:
                head, *rows = [json.loads(x) for x in (self.out / c["verdicts"]).read_text().splitlines()]
                self.assertEqual({head["check"]["id"], *(x["verdict"]["check_id"] for x in rows)}, {c["check"]["id"]})
            kept = [json.loads(x) for p in self.out.glob("earlier_verdicts/*.jsonl") for x in p.read_text().splitlines()]
            old = self.snapshot_check(start)
            self.assertGreaterEqual(sum(x.get("verdict", {}).get("check_id") == old for x in kept), 6)
            if rc == 0:
                break
            moments += 1
        self.assertGreaterEqual(moments, 6)

    def snapshot_check(self, folder):
        return json.loads((folder / "session.json").read_text())["own_tasks"]["check"]["id"]

    def test_other_tasks_and_other_settings_stop_with_the_difference(self):
        for more in ((), ("--rescore",)):
            self.stopped("--mock", "--match", "contains", "--seed", "7", *more, words=("seed: 42 then, 7 now", "new --out"))
            self.stopped("--mock", "--match", "contains", "--max-tokens", "9", "--num-ctx", "99", *more,
                         words=("max_tokens: 768 then, 9 now; num_ctx: 2048 then, 99 now",))
        text = self.tasks.read_text()
        self.tasks.write_text(text.replace("p0", "p0 changed"))
        for more in ((), ("--rescore",)):
            self.stopped("--mock", "--match", "contains", *more, words=("another tasks file", "new --out folder"))

    def test_rescore_needs_a_folder_and_no_models(self):
        rc, _, err = self.go("--match", "exact", "--rescore", "m:1")
        self.assertEqual(rc, 2)
        self.assertIn("leave out the model names", err)
        shutil.rmtree(self.out)
        rc, _, err = self.go("--match", "exact", "--rescore")
        self.assertEqual((rc, self.out.exists()), (2, False))
        self.assertIn("holds no run", err)

    def test_a_simulated_folder_stays_simulated(self):
        self.go("--match", "exact", "--rescore")
        self.assertIs(self.result()["simulated"], True)
        s = self.session()
        s["sampler"]["source"] = "macmon"
        (self.out / "session.json").write_text(json.dumps(s))
        self.stopped("--match", "exact", "--rescore", "--mock", words=("holds a measured run",))

    def test_a_session_whose_two_marks_disagree_is_refused(self):
        kept = self.session()
        for source, simulated in (("macmon", True), ("mock", False), ("mock", None)):
            s = json.loads(json.dumps(kept))
            s["sampler"]["source"], s["own_tasks"]["simulated"] = source, simulated
            (self.out / "session.json").write_text(json.dumps(s))
            with self.subTest(source=source, simulated=simulated):
                self.stopped("--match", "contains", "--rescore", words=("session.json contradicts itself", "new --out"))
                self.assertIs(O.summarize(str(self.out), self.rows)["simulated"], True)

    def test_verdicts_of_another_check_or_edited_rows_are_refused(self):
        p = self.out / "blocks/m_1/m_1.own-tasks.serial.jsonl"
        text = p.read_text()
        wanted = self.session()["own_tasks"]["check"]["id"]
        for bad in (text.replace(wanted, "0" * 64), text.replace('"check_id"', '"x"'),
                    text.replace('"base_status": "fail"', '"base_status": "pass"')):
            self.assertNotEqual(bad, text)
            p.write_text(bad)
            with self.assertRaisesRegex(SystemExit, "not made by the check"):
                O.summarize(str(self.out), self.rows)

    def test_damaged_folders_stop_without_a_traceback(self):
        base = self.root / "base"
        shutil.copytree(self.out, base)
        name = "blocks/m_1/m_1.own-tasks.samples.jsonl"
        good = (self.out / name).read_text()
        torn = good[:-20]
        for path, text, words in (
                (name, torn, "saved answers of m:1 are damaged"), (name, good + good, "are damaged"), (name, "", "are damaged"),
                (name, good.replace('"t0"', '"other"'), "are damaged"), (name, good.replace('"no"', "7"), "are damaged"),
                ("session.json", "{", "damaged one"), ("session.json", "[]", "damaged one"),
                ("session.json", (base / "session.json").read_text().replace('"kind": "match"', '"kind": "?"'), "damaged one"),
                ("blocks/m_1/m_1.own-tasks.metrics.jsonl", '{"task_id": 5}\n', "")):
            with self.subTest(path=path, words=words):
                shutil.rmtree(self.out)
                shutil.copytree(base, self.out)
                (self.out / path).write_text(text)
                rc = self.go("--match", "exact", "--rescore")[0]
                if words:
                    self.assertIn(words, str(rc))
                    self.assertEqual((self.out / "results/own_tasks_result.json").read_bytes(),
                                     (base / "results/own_tasks_result.json").read_bytes())
                else:                               # the energy cannot be computed: the file is left out or the command stops
                    self.assertTrue(isinstance(rc, str) or "m:1" in self.result()["excluded"], rc)

    def test_damage_that_python_cannot_decode_is_a_sentence_too(self):
        base, block = self.root / "base", "blocks/m_1/block.json"
        shutil.copytree(self.out, base)
        good, deep = (self.out / block).read_bytes(), b"[" * 200000
        slug = "blocks/m_1/m_1.own-tasks."
        for path, blob, words in (
                (block, b"\xff\xfe\0" + good, "block.json is damaged"), (block, good[:20] + b"\xff\xff" + good[20:], "is damaged"),
                (block, deep, "block.json is damaged"), (slug + "samples.jsonl", deep, "saved answers of m:1 are damaged"),
                ("blocks/m_1/power.jsonl", deep, "is damaged"), (slug + "metrics.jsonl", deep, "is damaged"),
                ("session.json", b"\xff\xfe", "damaged one"), ("session.json", deep, "damaged one")):
            with self.subTest(path=path, blob=blob[:9]):
                shutil.rmtree(self.out)
                shutil.copytree(base, self.out)
                (self.out / path).write_bytes(blob)
                self.assertIn(words, str(self.go("--match", "exact", "--rescore")[0]))
                self.assertEqual((self.out / "results/own_tasks_result.json").read_bytes(),
                                 (base / "results/own_tasks_result.json").read_bytes())

    def test_a_folder_without_a_readable_session_is_still_no_benchmark(self):
        full = self.root / "full"
        shutil.copytree(self.out, full)
        for blob in (None, b"{", b"\xff\xfe", b"[" * 200000, b"{}"):
            for left in ("all", "answers", "block", "results"):
                with self.subTest(session=blob and blob[:3], left=left):
                    shutil.rmtree(self.out)
                    shutil.copytree(full, self.out)
                    if left != "all" and left != "results":
                        shutil.rmtree(self.out / "results")
                    if left == "results":
                        shutil.rmtree(self.out / "blocks")
                    for p in self.out.glob("blocks/*/*"):
                        if left == "block" and p.name != "block.json" or left == "answers" and p.name == "block.json":
                            p.unlink()
                    (self.out / "session.json").unlink()
                    if blob is not None:
                        (self.out / "session.json").write_bytes(blob)
                    before = self.snapshot()
                    for cmd in ("report", "repeat-check"):
                        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
                            self.assertEqual(cli.main([cmd, str(self.out)]), 2)
                        self.assertEqual(out.getvalue(), "")
                        self.assertIn(f"{cmd}: this folder holds a run on own tasks", err.getvalue())
                    self.assertEqual(self.snapshot(), before)

    def test_a_benchmark_folder_is_not_taken_for_own_tasks(self):
        d = self.root / "bench/blocks/m_1"
        d.mkdir(parents=True)
        (d / "block.json").write_text('{"datasets": ["humaneval"]}')
        (d / "m_1.humaneval.samples.jsonl").write_text("")
        (d.parents[1] / "session.json").write_text('{"settings": {"suite": "p1"}}')
        self.assertFalse(C.is_own_tasks_folder(str(self.root / "bench")))
        self.assertFalse(C.is_own_tasks_folder(str(self.root / "none")))

    def test_verdicts_that_change_under_the_same_check(self):
        """A check that reads a file its command does not name. Its id cannot change, so the report says it."""
        rule = self.root / "rule"
        rule.write_text("yes")
        check = ("--rescore", "--check", f"sh -c 'grep -q \"$(cat {rule})\" \"$0\"'")
        rows = [dict(t) for t in self.rows]
        for t in rows:
            del t["reference"]
        (self.root / "own").mkdir()
        self.tasks, self.out = F.make(self.root / "own", rows, {"m:1": {"answers": ["yes 1", "yes", "no"]}}, (None, "true"))
        rc, out, _ = self.go(*check)
        self.assertEqual((rc, self.solved(), self.result()["same_check_changed"]), (0, [2], 0))
        rc, out, _ = self.go(*check)                                          # nothing edited
        self.assertEqual(self.result()["same_check_changed"], 0)
        self.assertNotIn("verdicts changed", out)
        ident = self.result()["check"]["id"]
        rule.write_text("1")
        rc, out, _ = self.go(*check)
        self.assertEqual((self.solved(), self.result()["check"]["id"], self.result()["same_check_changed"]), ([1], ident, 1))
        self.assertIn("1 verdicts changed when the same check ran again. ", out)
        last = self.result()["earlier_checks"][-1]
        self.assertIn(f"The verdicts before are in {last['verdicts']}", out)
        kept = [json.loads(x) for x in (self.out / last["verdicts"]).read_text().splitlines()][1:]
        self.assertEqual([x["verdict"]["pass"] for x in kept], [True, True, False])
        header, first = (self.out / "results/own_tasks_per_task.csv").read_text().splitlines()[:2]
        self.assertEqual(dict(zip(header.split(","), first.split(",")))["same_check_changed"], "1")

    def test_control_characters_of_a_check_do_not_reach_the_screen(self):
        prog = "import sys; sys.stderr.write(chr(27) + '[2J' + chr(27) + '[31mhi'); sys.exit(3)"
        for t in self.rows:
            t.pop("reference", None)
        (self.root / "own").mkdir()
        self.tasks, self.out = F.make(self.root / "own", self.rows, {"m:1": {"answers": ["a", "b", "c"]}}, (None, "true"))
        rc, out, _ = self.go("--rescore", "--check", f'"{PY}" -c "{prog}"')
        self.assertEqual(rc, 1)
        self.assertNotIn("the check said", out)
        self.assertNotIn("\x1b", out + (self.out / "results/own_tasks_report.md").read_text())
        task = {"id": "t", "prompt": "p", "reference": "r"}
        with self.assertRaises(C.BadInput) as e:
            C.Check(f'"{PY}" -c "{prog}"', None, 60, [task], "sha").try_references([task], print)
        self.assertNotIn("\x1b", str(e.exception))
        self.assertNotIn("31mhi", str(e.exception))
        self.assertIn("Check output withheld", str(e.exception))

    def test_rescore_refuses_the_options_of_the_meter_and_the_server(self):
        before = self.snapshot()
        for args in (["--energy", "nvml"], ["--energy", "auto"], ["--interval-ms", "7"], ["--macmon", "x"], ["--host", "x"],
                     ["--api", "openai"], ["--base-url", "bogus"], ["--allow-battery"]):
            with self.subTest(args=args):
                rc, _, err = self.go("--match", "exact", "--rescore", *args)
                self.assertEqual(rc, 2)
                self.assertIn(f"--rescore measures nothing and asks no server; leave out {args[0]}", err)
        self.assertEqual(self.snapshot(), before)
        a = O.parse(["--mock", "--tasks", "t", "--match", "exact"])
        self.assertEqual((a.energy, a.api), ("auto", "ollama"))

    def test_two_processes_cannot_use_one_folder(self):
        lock = runner.Lock(str(self.out / ".lock"))
        try:
            self.assertIn("another joulepick run holds", self.go("--match", "exact", "--rescore")[0])
        finally:
            lock.release()


class Resume(unittest.TestCase):
    """Through the whole simulated run, as a user does it."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root, self.out = Path(tmp.name), Path(tmp.name) / "run"
        self.tasks = self.root / "tasks.jsonl"
        self.tasks.write_text("".join(json.dumps({"id": i, "prompt": "p " + i, "reference": "r"}) + "\n" for i in "abc"))
        self.script = self.root / "check.sh"
        self.script.write_text("exit 0\n")
        self.args = ["own-tasks", "--mock", "--tasks", str(self.tasks), "--out", str(self.out), "--idle-s", "0.3",
                     "--cooldown-s", "0"]

    def go(self, *more):
        with redirect_stdout(io.StringIO()) as buf, redirect_stderr(io.StringIO()):
            try:
                rc = cli.main([*self.args, *more])
            except SystemExit as e:
                rc = e.code
        r = json.loads((self.out / "results/own_tasks_result.json").read_text())
        return rc, buf.getvalue(), {t: f["solved"] for t, f in r["files"].items()}

    def test_the_case_of_the_earlier_review(self):
        """Every model was checked with one command. Then one model is measured again and fails, with another check
        script behind it. The count of a finished model after it must come from the check the report names."""
        check = ("--check", f"sh '{self.script}'")
        rc, _, count = self.go(*check)
        self.assertEqual((rc, set(count.values())), (0, {3}))
        rc, text, count = self.go(*check)                                       # resume
        self.assertEqual((rc, text.count("already measured, skipped"), set(count.values())), (0, 3, {3}))
        self.assertFalse((self.out / "earlier_verdicts").exists())
        rc, _, count = self.go("--check", "grep -q r")
        self.assertIn("was checked with another check", rc)
        self.assertEqual(set(count.values()), {3})

        self.script.write_text('[ "$(cat "$1")" = r ]\n')                      # the same command, another script
        block = self.out / "blocks/mock-coder_medium-q4_K_M/block.json"
        b = json.loads(block.read_text())
        block.write_text(json.dumps(dict(b, complete=False)))
        with patch.object(runner, "run_block", side_effect=SystemExit("the server went away")):
            rc, text, count = self.go(*check)
        self.assertEqual(rc, "the server went away")
        self.assertEqual(set(count), {"mock-coder:small-q4_K_M", "mock-coder:large-q2_K"})
        from joulepick.mockollama import MOCK_MODELS, solves
        for tag, n in count.items():
            self.assertEqual(n, sum(solves(tag, i, MOCK_MODELS[tag]["skill"]) for i in "abc"), tag)
        self.assertTrue(any(n < 3 for n in count.values()), "the two scripts must differ on these tasks")
        self.assertTrue((self.out / "earlier_verdicts/001.jsonl").exists())

    def test_an_edited_test_file_the_command_does_not_name(self):
        """The case of the review: the check reads the file, and the run is continued with the same command."""
        rule = self.root / "rule"
        self.script.write_text(f"exit $(cat '{rule}')\n")
        rule.write_text("0")
        self.tasks.write_text("".join(json.dumps({"id": i, "prompt": "p " + i}) + "\n" for i in "abc"))
        check = ("--check", f"sh '{self.script}'")
        self.assertEqual(set(self.go(*check)[2].values()), {3})
        rule.write_text("1")
        rc, text, count = self.go(*check)
        self.assertEqual((rc, set(count.values())), (0, {0}))
        self.assertIn("9 verdicts changed when the same check ran again. ", text)
        kept = [json.loads(x) for x in (self.out / "earlier_verdicts/001.jsonl").read_text().splitlines()][1:]
        self.assertEqual([x["verdict"]["pass"] for x in kept], [True] * 9)
        self.go(*check)
        self.assertFalse((self.out / "earlier_verdicts/002.jsonl").exists())


class ClosedPipe(unittest.TestCase):
    def test_every_output_path_ends_quietly(self):
        with tempfile.TemporaryDirectory() as tmp:
            tasks, out = F.make(tmp, [{"id": "a", "prompt": "p", "reference": "x"}], {"m:1": {"answers": ["x"]}})
            env = dict(os.environ, PYTHONPATH=str(ROOT / "src"), PYTHONDONTWRITEBYTECODE="1")
            base = [PY, "-m", "joulepick", "own-tasks"]
            use = ["--tasks", str(tasks), "--match", "contains"]
            for args, status in (
                    (["--help"], 141), ([*use, "--rescore", "--out", str(out)], 141),
                    ([*use, "--mock", "--out", tmp + "/new"], 141),
                    ([*use, "--match", "nothing"], 141), (["--tasks", tmp + "/none", "--match", "exact", "m:1"], 141),
                    ([*use, "--mock", "--seed", "3", "--out", str(out)], 141)):
                for both in (True, False):
                    with self.subTest(args=args, both=both):
                        r, w = os.pipe()
                        os.close(r)                                              # the reader is gone from the start
                        p = subprocess.run(base + args, stdout=w, stderr=w if both else subprocess.PIPE, env=env, timeout=120)
                        os.close(w)
                        if both:
                            self.assertEqual(p.returncode, status)
                        else:
                            self.assertNotIn(b"Traceback", p.stderr)
                            self.assertNotIn(b"BrokenPipe", p.stderr)
                            self.assertIn(p.returncode, (141, 2))
            self.assertEqual(json.loads((out / "session.json").read_text())["own_tasks"]["check"]["match"], "contains")

    def test_head_in_a_shell(self):
        with tempfile.TemporaryDirectory() as tmp:
            tasks, out = F.make(tmp, [{"id": "a", "prompt": "p", "reference": "x"}], {"m:1": {"answers": ["x"]}})
            env = dict(os.environ, PYTHONPATH=str(ROOT / "src"), PYTHONDONTWRITEBYTECODE="1", PY=PY, T=str(tasks), O=str(out))
            p = subprocess.run(["sh", "-c", '"$PY" -m joulepick own-tasks --tasks "$T" --match exact --rescore --out "$O" | head -1'],
                               env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
            self.assertEqual((len(p.stdout.splitlines()), p.stderr), (1, b""))


if __name__ == "__main__":
    unittest.main()
