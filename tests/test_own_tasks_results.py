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

GUIDE = ROOT / "docs/own-tasks.md"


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


class Budget(Case):
    MODELS = {"small:1": {"answers": "y" * 7 + "n" * 5, "gb": 1.0, "busy_w": 2.0},
              "mid:1": {"answers": "y" * 9 + "n" * 3, "gb": 2.0, "busy_w": 9.0},
              "big:1": {"answers": "y" * 6 + "n" * 6, "gb": 3.0, "busy_w": 1.0}}

    def rows(self, *args):
        r = self.report({k: dict(v) for k, v in self.MODELS.items()}, *args)
        return r, {d["budget_gb"]: d for d in r["budgets"]}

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
                     ["--budget-gb", "2", "--min-solved", "0"], ["--min-solved", "2"]):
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
        for blob in self.run_marked():
            for mark in ("PROMPTMARK", "ANSWERMARK", "NOTEMARK"):
                self.assertNotIn(mark, blob)
        self.assertIn("the check said: x,\"y\" ANSWERMARK", self.text)          # the screen and the text report quote it

    def test_include_text(self):
        j, c = self.run_marked("--include-text")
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

    def serve(self, busy, answer="yes", why="stop", special=None):
        """special: {prompt: (message, finish reason)} for replies that differ from the usual one."""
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
                self.reply({"data": [{"id": "org/a"}, {"id": "b"}]} if self.path == "/v1/models" else {})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.bodies.append((self.path, body))
                busy.set(+1, 10.0)
                time.sleep(0.1)
                busy.set(-1)
                message, end = (special or {}).get(body["messages"][0]["content"], ({"content": answer}, why))
                self.reply({"model": "whatever", "choices": [{"message": dict({"role": "assistant"}, **message),
                                                              "finish_reason": end}],
                            "usage": {"completion_tokens": 5, "prompt_tokens": 7}})
        s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=s.serve_forever, daemon=True).start()
        self.addCleanup(s.server_close)
        self.addCleanup(s.shutdown)
        return f"http://127.0.0.1:{s.server_address[1]}/v1"

    def go(self, *models, meter=P.MockSampler, **server):
        class Meter(meter):
            name = "fakemeter"

            def describe(self):
                return dict(super().describe(), source=self.name)
        busy = P.Busy()
        tasks = self.root / "tasks.jsonl"
        tasks.write_text("".join(json.dumps({"id": i, "prompt": "p " + i, "reference": "yes"}) + "\n" for i in "ab"))
        a = O.parse([*models, "--tasks", str(tasks), "--match", "exact", "--api", "openai", "--base-url",
                     self.serve(busy, **server) + "/", "--out", str(self.root / "run"), "--allow-battery",
                     "--budget-gb", "2", "--max-tokens", "50"])
        a.idle_s, a.cooldown_s, a.retry_wait_s = 0.3, 0, 0.1
        with patch.object(O.P, "build", return_value=Meter(busy)), patch.object(O.runner, "live_probe", return_value="fake"), \
                redirect_stdout(io.StringIO()) as buf:
            try:
                return O.run(a)
            finally:
                self.text = buf.getvalue()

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
    def blocks(self):
        """The ```sh blocks of the guide. A block for a real model is marked with a comment as not run here."""
        return re.findall(r"^```sh\n(.*?)^```$", GUIDE.read_text(encoding="utf-8"), re.S | re.M)

    def test_every_example_runs_as_printed_in_an_empty_folder(self):
        blocks = [b for b in self.blocks() if not b.startswith("# Not run")]
        self.assertGreaterEqual(len(blocks), 6)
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
        # the printed result of the first example, apart from the simulated energy figures
        shown = re.search(r"^```\n(joulepick: energy per solved task.*?)^```$", GUIDE.read_text(encoding="utf-8"), re.S | re.M)
        got = outputs[0][outputs[0].index("joulepick: energy per solved task"):]
        self.assertEqual(self.lines(got), self.lines(shown.group(1)))

    @staticmethod
    def lines(text):
        """Every line of a report. In a table row keep the name, the size and the solved count."""
        out = []
        for x in text.strip().splitlines():
            if x.startswith("mock-coder"):
                x = " ".join(x.split()[:3])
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
        self.assertLess(time.monotonic() - t0, 25)
        self.assertLess(peak * (1 if sys.platform == "darwin" else 1024), 300e6)

    def test_words(self):
        text = GUIDE.read_text(encoding="utf-8")
        for f in (GUIDE, ROOT / "README.md"):
            for line in f.read_text(encoding="utf-8").splitlines():
                if "own-tasks" in line and f != GUIDE:
                    self.assertNotIn("0.1.0", line)
        self.assertNotIn("0.1.0", text)
        self.assertIn("a measured run is pending", text)
        for f in (GUIDE, *(ROOT / "src/joulepick").glob("own*.py"), *(ROOT / "tests").glob("*own_tasks*.py")):
            self.assertNotRegex(f.read_text(encoding="utf-8"), "[\u2013\u2014]", str(f))

    def test_every_option_is_in_the_guide_and_every_option_of_the_guide_exists(self):
        have = {s for a in O.parser()._actions for s in a.option_strings if s.startswith("--")}
        text = GUIDE.read_text(encoding="utf-8")
        self.assertEqual({x for x in have - {"--help"} if x not in text}, set())
        used = set(re.findall(r"(?<![\w-])--[a-z][a-z-]+", text))
        self.assertEqual(used - have - {"--no-deps", "--fresh-output"}, set())


if __name__ == "__main__":
    unittest.main()
