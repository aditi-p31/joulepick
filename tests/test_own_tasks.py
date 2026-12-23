"""`joulepick own-tasks` with a stand-in Ollama server and a simulated meter. No model, no EvalPlus."""
import csv
import http.server
import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from joulepick import cli, ownchecks as C, owntasks as O, power as P  # noqa: E402

PY = sys.executable
# Exit code taken from the answer: "exit 0", "exit 1", "exit 3"; "sleep" never ends.
CHECK = r'''import os, sys, time
text = open(sys.argv[1], encoding="utf-8").read()
if text == "sleep":
    time.sleep(600)
if text == "signal":
    os.kill(os.getpid(), 9)
if text == "crash":
    raise RuntimeError("check broke")
print("noise on stdout")
print("said by the check", file=sys.stderr)
sys.exit(int(text.split()[1]))
'''


class FakeOllama:
    """Answers the endpoints own-tasks uses. answers: {prompt: answer text}. Records every chat body."""

    def __init__(self, busy, answers, models=("m:1",), eval_count=5, delay=0.12, version="fake",
                 same_file=False, broken=()):
        self.chats, self.loaded = [], set()
        outer = self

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
                except ConnectionError:                       # the command was stopped while it waited
                    pass

            def do_GET(self):
                size = {"size": 10 ** 9, "size_vram": 10 ** 9}
                self.reply({"/api/version": {"version": version},
                            "/api/tags": {"models": [dict(size, name=m, digest="d" + ("" if same_file else m))
                                                  for m in models]},
                            "/api/ps": {"models": [dict(size, name=m) for m in outer.loaded]}}[self.path])

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/api/generate":
                    (outer.loaded.discard if body.get("keep_alive") == 0 else outer.loaded.add)(body["model"])
                    return self.reply({"done": True})
                if body["model"] in broken:
                    self.close_connection = True       # no answer at all
                    return None
                outer.chats.append(body)
                busy.set(+1, 10.0)
                time.sleep(delay)
                busy.set(-1)
                self.reply({"model": body["model"], "done": True, "done_reason": "stop",
                            "message": {"role": "assistant", "content": answers[body["messages"][0]["content"]]},
                            "eval_count": eval_count, "eval_duration": 10 ** 8, "prompt_eval_count": 5,
                            "prompt_eval_duration": 10 ** 7, "load_duration": 0, "total_duration": 10 ** 8})

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.host = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class FakeMeter(P.MockSampler):
    """The simulated meter under another name, so the run counts as a measured one."""
    name = "fakemeter"

    def describe(self):
        return dict(super().describe(), source=self.name)


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.tasks, self.out = self.root / "tasks.jsonl", self.root / "run"
        (self.root / "check.py").write_text(CHECK)
        self.check = f'"{PY}" "{self.root / "check.py"}"'

    def write(self, *rows):
        self.tasks.write_text("".join((r if isinstance(r, str) else json.dumps(r)) + "\n" for r in rows))

    def cli(self, *extra, check=None):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                how = [] if "--match" in extra else ["--check", check or self.check]
                rc = cli.main(["own-tasks", "--tasks", str(self.tasks), *how, "--out", str(self.out), *extra])
            except SystemExit as e:
                rc = e.code
        return rc, out.getvalue(), err.getvalue()

    def measure(self, answers, *extra, **server):
        """Tasks t0, t1, ... with these answers through the non-mock path. Only the meter is replaced."""
        self.write(*({"id": f"t{i}", "prompt": f"prompt {i}"} for i in range(len(answers))))
        return self.serve({f"prompt {i}": a for i, a in enumerate(answers)}, *extra, **server)

    def serve(self, by_prompt, *extra, models=("m:1",), **server):
        busy = P.Busy()
        self.server = FakeOllama(busy, by_prompt, models, **server)
        self.addCleanup(self.server.close)
        how = [] if "--match" in extra else ["--check", self.check]
        a = O.parse([*models, "--tasks", str(self.tasks), *how, "--out", str(self.out),
                     "--host", self.server.host, "--allow-battery", *extra])
        a.idle_s, a.cooldown_s, a.retry_wait_s = 0.4, 0, 0.1
        return self.go(a, busy)

    def go(self, a, busy):
        buf = io.StringIO()
        with patch.object(O.P, "build", return_value=FakeMeter(busy)), \
                patch.object(O.runner, "live_probe", return_value="fake"), redirect_stdout(buf):
            res = O.run(a)
        self.text = buf.getvalue()
        with open(self.out / "results/own_tasks_result.json") as f:
            self.assertEqual(json.load(f), res)
        return res


class Measured(Case):
    def test_pass_fail_and_energy_per_solved_task(self):
        res = self.measure(["exit 0", "exit 1", "exit 0"])
        f = res["files"]["m:1"]
        self.assertEqual((f["tasks"], f["solved"], f["failed"], f["check_errors"], f["check_timeouts"]), (3, 2, 1, 0, 0))
        self.assertEqual(f["joules_per_solved_task"], f["energy_j"] / 2)      # the failed task's energy is included
        with open(self.out / "blocks/m_1/m_1.own-tasks.metrics.jsonl") as fh:
            wall_s = sum(json.loads(x)["wall_s"] for x in fh)
        self.assertGreater(f["energy_j"], 0.75 * 10 * 3 * 0.12)       # 10 W above idle, three answers of 0.12 s
        self.assertLess(f["energy_j"], 1.25 * 10 * wall_s)
        self.assertIsNone(f["undefined_because"])
        self.assertEqual(f["warnings"], [])
        self.assertIn("J/solved rests on only 2 solved tasks", f["notes"])
        self.assertNotRegex(self.text, r"J/solve\b")

    def test_prompt_is_sent_as_written_and_answer_arrives_unchanged(self):
        prompt, answer = 'Line one\n```python\nx\n```\n "q" \u00e9', "caf\u00e9 \u2192\nno newline at end"
        self.write({"id": "a b/\u00e9", "prompt": prompt, "extra": [1]})
        seen = self.root / "seen"
        (self.root / "check.py").write_text(
            "import json, os, sys\n"
            "t = json.load(open(os.environ['JOULEPICK_TASK_FILE']))\n"
            f"json.dump([open(sys.argv[1], 'rb').read().decode('utf-8'), t, sys.stdin.read()], open({str(seen)!r}, 'w'))\n"
            "sys.exit(os.environ['JOULEPICK_TASK_ID'] != t['id'])\n")
        res = self.serve({prompt: answer})
        self.assertEqual(res["files"]["m:1"]["solved"], 1)
        body = self.server.chats[0]
        self.assertEqual(body["messages"], [{"role": "user", "content": prompt}])
        self.assertEqual(body["options"], {"temperature": 0.0, "seed": 42, "num_predict": 768, "num_ctx": 2048})
        self.assertEqual(json.loads(seen.read_text()),
                         [answer, {"id": "a b/\u00e9", "prompt": prompt, "extra": [1]}, ""])

    def test_a_crashed_check_is_not_a_fail(self):
        res = self.measure(["exit 0", "exit 3", "signal"])
        f = res["files"]["m:1"]
        self.assertEqual((f["solved"], f["failed"], f["check_errors"]), (1, 0, 2))
        self.assertIsNone(f["joules_per_solved_task"])
        self.assertEqual(f["undefined_because"], "the check gave no verdict on 2 answers")
        self.assertIn("exit code 3", f["warnings"][0])
        self.assertNotIn("said by the check", self.text)
        self.assertIn("private verdicts in blocks/", self.text)
        self.assertEqual(len(f["warnings"]), 1)
        row = next(x for x in self.text.splitlines() if x.startswith("m:1 "))
        self.assertIn("1/3, 2 no verdict", row)
        self.assertIn("undefined", row)
        self.assertNotIn("rests on only", self.text)

    def test_repaired_check_reuses_the_measurement(self):
        self.measure(["exit 3", "exit 1"])
        first = len(self.server.chats)
        (self.root / "check.py").write_text("import sys\nsys.exit(0)\n")
        res = self.measure(["exit 3", "exit 1"])
        self.assertEqual((first, len(self.server.chats)), (2, 0))
        self.assertEqual(res["files"]["m:1"]["solved"], 2)
        self.assertIn("already measured, skipped", self.text)

    def test_python_traceback_with_exit_1_is_pointed_out(self):
        f = self.measure(["crash", "exit 0"])["files"]["m:1"]
        self.assertEqual((f["failed"], f["check_errors"]), (1, 0))
        self.assertTrue(any("printed a Python traceback" in n for n in f["notes"]), f["notes"])

    def test_timeout_counts_as_not_solved_and_is_listed(self):
        t0 = time.monotonic()
        res = self.measure(["sleep", "exit 0"], "--check-timeout", "1")
        self.assertLess(time.monotonic() - t0, 200)       # the check would sleep for 600 s
        f = res["files"]["m:1"]
        self.assertEqual((f["solved"], f["failed"], f["check_timeouts"], f["check_errors"]), (1, 0, 1, 0))
        self.assertIsNotNone(f["joules_per_solved_task"])
        self.assertIn("1 checks ran past 1 s", " ".join(f["notes"]))

    def test_zero_solved_is_undefined(self):
        res = self.measure(["exit 1", "exit 1"], models=("m:1", "n:1"))
        for f in res["files"].values():
            self.assertEqual(f["solved"], 0)
            self.assertGreater(f["energy_j"], 0)
            self.assertIsNone(f["joules_per_solved_task"])
            self.assertIsNone(f["ratio_to_reference"])
            self.assertEqual(f["undefined_because"], "no task was solved")
        row = next(x for x in self.text.splitlines() if x.startswith("m:1 "))
        self.assertIn("undefined", row)
        self.assertNotIn("inf", row)
        self.assertNotIn("no verdict", row)
        self.assertNotIn("rests on only", self.text)
        self.assertNotRegex((self.out / "results/own_tasks_result.json").read_text(), "Infinity|NaN")

    def test_filled_context_is_noted(self):
        f = self.measure(["exit 0"], eval_count=2043)["files"]["m:1"]
        self.assertIn("2048-token context in 1 tasks", " ".join(f["notes"]))

    def test_files_are_marked_and_the_benchmark_commands_refuse_them(self):
        res = self.measure(["exit 0", "exit 1"])
        self.assertIs(res["is_benchmark_score"], False)
        self.assertEqual(res["workload"], "own-tasks")
        self.assertIn("not a HumanEval+", res["statement"])
        self.assertIn("not a benchmark score", self.text)
        with open(self.out / "results/own_tasks_per_task.csv", newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual([(r["dataset"], r["task_id"], r["verdict"]) for r in rows],
                         [("own-tasks", "t0", "pass"), ("own-tasks", "t1", "fail")])
        before = {p: p.read_bytes() for p in self.out.rglob("*") if p.is_file()}
        new = str(self.root / "new")
        for cmd in (["report", str(self.out)], ["report", str(self.out), "--fresh-output", new],
                    ["repeat-check", str(self.out)], ["repeat-report", str(self.out), "--verdicts", new],
                    ["repeat-score", str(self.out), "--out", new, "--execute-in-isolation"],
                    ["run", "m:1", "--out", str(self.out)]):
            with self.subTest(cmd=cmd[0]):
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    self.assertEqual(cli.main(cmd), 2)
                self.assertEqual(out.getvalue(), "")
                self.assertIn(f"{cmd[0]}: this folder holds a run on own tasks, not a benchmark run", err.getvalue())
        self.assertEqual({p: p.read_bytes() for p in self.out.rglob("*") if p.is_file()}, before)
        self.assertFalse(os.path.exists(new))

    def test_another_ollama_version_on_resume_is_reported(self):
        two = dict(models=("m:1", "n:1"))
        with self.assertRaisesRegex(SystemExit, "failed twice"):
            self.measure(["exit 0"], version="9.9", broken=("n:1",), **two)
        res = self.measure(["exit 0"], version="10.0", **two)
        want = "ollama_version changed between sessions of this run: 9.9 then 10.0"
        self.assertEqual(sorted(res["files"]), ["m:1", "n:1"])
        self.assertEqual(res["notes"].count(want), 1)
        self.assertIn(want, self.text.split("Notes:")[1])
        res = self.measure(["exit 0"], version="10.0", **two)             # still there after a third session
        self.assertEqual(res["notes"].count(want), 1)

    def test_same_version_on_resume_is_not_reported(self):
        self.measure(["exit 0"])
        self.assertNotIn("ollama_version changed", " ".join(self.measure(["exit 0"])["notes"]))

    def test_two_names_for_one_file_are_reported(self):
        res = self.measure(["exit 0"], models=("m:1", "n:1"), same_file=True)
        self.assertIn("n:1 and m:1 are the same file (same digest), measured twice", res["notes"])

    def test_other_tasks_or_a_benchmark_folder_are_refused(self):
        self.measure(["exit 0"])
        with self.assertRaisesRegex(SystemExit, "another tasks file"):
            self.measure(["exit 0", "exit 0"])
        (self.out / "session.json").write_text(json.dumps({"tool_version": O.__version__, "settings": {}}))
        with self.assertRaisesRegex(SystemExit, "another kind of run"):
            self.measure(["exit 0"])


class Inputs(Case):
    def refused(self, *words, check=None):
        rc, out, err = self.cli("--mock", check=check)
        self.assertEqual((rc, out), (2, ""))
        for w in words:
            self.assertIn(w, err)
        self.assertFalse(self.out.exists())

    def test_empty_file(self):
        for text in ("", "\n  \n"):
            self.tasks.write_text(text)
            self.refused("holds no tasks")

    def test_missing_and_undecodable_file(self):
        self.refused("cannot read the tasks file")
        self.tasks.write_bytes(b'{"id": "\xff"}\n')
        self.refused("not UTF-8")

    def test_malformed_lines_name_the_line(self):
        good = {"id": "a", "prompt": "p"}
        for bad, words in (('{"id": "b", ', "not valid JSON"), ("[1]", "not a JSON object"),
                           ({"id": "b"}, 'needs "prompt"'), ({"prompt": "p"}, 'needs "id"'),
                           ({"id": 7, "prompt": "p"}, 'needs "id"'), ({"id": "b", "prompt": "  "}, 'needs "prompt"'),
                           ({"id": "b\0", "prompt": "p"}, "control character"),
                           ({"id": "b", "prompt": "p", "reference": 42}, '"reference" must be a string')):
            with self.subTest(bad=bad):
                self.write(good, "", bad)
                self.refused("line 3", words)

    def test_duplicate_ids(self):
        self.write({"id": "a", "prompt": "p"}, {"id": "b", "prompt": "p"}, {"id": "a", "prompt": "q"})
        self.refused("line 3 repeats the id 'a' of line 1")

    def test_unusable_check_command(self):
        self.write({"id": "a", "prompt": "p"})
        self.refused("was not found", check="no-such-program-here --x")
        self.refused("cannot read --check", check="grep 'open")
        self.refused("--check is empty", check=" ")

    def test_check_file_that_is_not_executable(self):
        self.write({"id": "a", "prompt": "p"})
        d = self.root / "dir with space"
        d.mkdir()
        script = d / "my check.sh"
        script.write_text("#!/bin/sh\nexit 0\n")
        self.refused("exists but cannot be started", f"chmod +x '{script}'", "sh my_check.sh", check=f"'{script}'")
        script.chmod(0o755)
        self.assertEqual(C.parse_check(f"'{script}'"), [str(script)])
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        os.chdir(d)
        with self.assertRaisesRegex(C.BadInput, r"Either write it as './my check.sh'"):     # a bare name is not looked up here
            C.parse_check("'my check.sh'")

    def test_reference_answer_must_pass_before_measuring(self):
        for ref, words in (("exit 1", "(fail, exit code 1)"), ("exit 4", "(error, exit code 4)")):
            self.write({"id": "a", "prompt": "p", "reference": ref})
            rc, out, err = self.cli("--mock")
            self.assertEqual(rc, 2)
            self.assertIn(words, err)
            self.assertIn("Nothing was measured", err)
            self.assertFalse(self.out.exists())

    def test_check_that_cannot_start_is_an_error(self):
        broken = self.root / "broken"
        broken.write_text("#!/no/such/interpreter\n")
        broken.chmod(0o755)
        r = C.run_check([str(broken)], {"id": "a"}, "x", 5)
        self.assertEqual((r["status"], r["exit_code"]), ("error", None))

    def test_children_of_a_finished_check_are_stopped(self):
        mark = self.root / "late"
        r = C.run_check(["/bin/sh", "-c", f'(sleep 1; touch "{mark}") & exit 0'], {"id": "a"}, "x", 5)
        self.assertEqual(r["status"], "pass")
        time.sleep(1.5)
        self.assertFalse(mark.exists())

    def test_needs_a_model_unless_mock(self):
        self.write({"id": "a", "prompt": "p"})
        rc, _, err = self.cli()
        self.assertEqual(rc, 2)
        self.assertIn("name at least one model", err)


class MockMode(Case):
    def test_mock_run_says_it_is_simulated(self):
        self.write(*({"id": i, "prompt": "p " + i, "reference": "exit 0"} for i in ("sum", "capital", "json")))
        (self.root / "check.py").write_text('import sys\nsys.exit(open(sys.argv[1]).read() != "exit 0")\n')
        rc, out, err = self.cli("--mock")
        self.assertEqual((rc, err), (0, ""))
        self.assertIn("3/3 reference answers pass", out)
        self.assertIn("SIMULATED (--mock)", out)
        res = json.loads((self.out / "results/own_tasks_result.json").read_text())
        self.assertIs(res["simulated"], True)
        self.assertEqual([f["solved"] for f in res["files"].values()], [2, 3, 2])

    def test_mock_then_real_with_default_folders(self):
        """The two commands of docs/own-tasks.md, one after the other in one folder, without --out."""
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        os.chdir(self.root)
        self.write({"id": "a", "prompt": "p", "reference": "exit 0"})
        busy = P.Busy()
        server = FakeOllama(busy, {"p": "exit 0"})
        self.addCleanup(server.close)
        base = ["own-tasks", "--tasks", "tasks.jsonl", "--check", self.check]
        real = [*base, "--host", server.host, "--allow-battery", "--idle-s", "5", "--cooldown-s", "0", "m:1"]
        with patch.object(O.P, "build", return_value=FakeMeter(busy)), patch.object(O.runner, "live_probe", return_value="fake"), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main([*base, "--mock"]), 0)
            self.assertEqual(cli.main(real), 0)
            self.assertTrue((self.root / "joulepick-own-mock/results/own_tasks_result.json").exists())
            self.assertTrue((self.root / "joulepick-own-run/results/own_tasks_result.json").exists())
            with self.assertRaisesRegex(SystemExit, r"holds a simulated \(--mock\) run.*--out joulepick-own-mock-2"):
                cli.main([*real, "--out", "joulepick-own-mock"])

    def test_signals_stop_the_check_and_remove_its_folder(self):
        self.write({"id": "a", "prompt": "p"})
        pidfile, tmp = self.root / "pid", self.root / "tmp"
        tmp.mkdir()
        (self.root / "check.py").write_text(
            f"import os, time\nopen({str(pidfile) + '.new'!r}, 'w').write(str(os.getpid()))\n"
            f"os.replace({str(pidfile) + '.new'!r}, {str(pidfile)!r})\ntime.sleep(60)\n")
        env = dict(os.environ, TMPDIR=str(tmp), PYTHONPATH=str(Path(O.__file__).resolve().parents[1]))
        for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            with self.subTest(sig=sig):
                p = subprocess.Popen([PY, "-m", "joulepick", "own-tasks", "--mock", "--tasks", str(self.tasks),
                                      "--check", self.check, "--out", str(self.out), "mock-coder:small-q4_K_M"],
                                     env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
                try:
                    end = time.monotonic() + 150                        # a shared machine can be very slow
                    while not pidfile.exists() and time.monotonic() < end:
                        time.sleep(0.05)
                    check = int(pidfile.read_text())
                    self.assertTrue(list(tmp.glob("joulepick-check-*")))
                    p.send_signal(sig)
                    _, err = p.communicate(timeout=100)
                finally:
                    p.kill()
                    p.wait()
                self.assertEqual(p.returncode, 128 + sig, err)
                self.assertIn("stopped. Run the same command again", err)
                with self.assertRaises(ProcessLookupError):
                    os.kill(check, 0)
                self.assertEqual(list(tmp.glob("joulepick-check-*")), [])
                pidfile.unlink()

    def test_exit_status_1_when_a_check_gave_no_verdict(self):
        self.write({"id": "a", "prompt": "p"})
        (self.root / "check.py").write_text("import sys\nsys.exit(9)\n")
        rc, out, _ = self.cli("--mock", "mock-coder:small-q4_K_M")
        self.assertEqual(rc, 1)
        self.assertIn("exit code 9", out)

    def test_the_main_help_lists_own_tasks_before_the_coding_benchmark(self):
        p = cli.parser()
        full, p.epilog = p.format_help(), None
        self.assertIn("joulepick own-tasks", " ".join(full.split()))
        self.assertRegex(p.format_help(), r"\n +own-tasks +measure models on your own tasks")
        self.assertLess(p.format_help().index("own-tasks"), p.format_help().index("run the coding benchmark"))


if __name__ == "__main__":
    unittest.main()
