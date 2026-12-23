"""What a first-time user of the installed package meets: addresses, proxies, error messages, doctor, and what a
result file carries. Stand-in servers and a simulated meter. No model, no EvalPlus. Windows and Linux are simulated."""
import http.server
import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import platform
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
import joulepick  # noqa: E402
from joulepick import cli, mockollama, ollama as L, ownserver as V, owntasks as O, power as P, repeats, runner, scoring  # noqa: E402
from joulepick import tasks as K  # noqa: E402
import own_tasks_folder as F  # noqa: E402
import test_own_tasks as T  # noqa: E402  (its stand-in Ollama and meter; its tests are not collected here)

ELSEWHERE = ("http://192.168.0.2:11434", "gpu-box.example", "http://127.0.0.1.example.com:11434", "localhost.", "127.0.0.1.",
             "http://127.0.0.1@example.com:11434", "http://user@127.0.0.1:11434", "http://2130706433:11434",
             "https://127.0.0.1:11434", "ollama.com", "127.0.0.1:0", "http://127.0.0.1:11434/?a=1")


class Stub:
    """Answers every request with one status and body, after a delay. Keeps the request lines."""

    def __init__(self, code=200, body=None, delay=0.0):
        self.seen = []
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                outer.seen.append(self.path)
                time.sleep(delay)
                b = body if isinstance(body, bytes) else json.dumps(body if body is not None else {}).encode()
                try:
                    self.send_response(code)
                    self.send_header("Content-Length", str(len(b)))
                    self.end_headers()
                    self.wfile.write(b)
                except ConnectionError:
                    pass
            do_POST = do_GET
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def call(argv):
    """(exit status or message, standard output, standard error) of a command."""
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        try:
            rc = cli.main([str(a) for a in argv])
        except SystemExit as e:
            rc = e.code
    return rc, out.getvalue(), err.getvalue()


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.tasks = self.root / "tasks.jsonl"
        self.tasks.write_text("".join(json.dumps({"id": i, "prompt": f"say {i}", "reference": i}) + "\n" for i in "abc"))
        self.out = self.root / "run"
        self.own = ["own-tasks", "--tasks", self.tasks, "--match", "contains", "--out", self.out]
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for k in [k for k in os.environ if k.lower().endswith("_proxy") or k == "OLLAMA_HOST"]:
            del os.environ[k]

    def stub(self, *a, **k):
        s = Stub(*a, **k)
        self.addCleanup(s.close)
        return s

    def process(self, *argv, before="", **env):
        """The command line in a new process. before: Python lines that run first."""
        code = f"import sys\n{before}\nfrom joulepick.cli import main\nsys.exit(main())"
        return subprocess.run([sys.executable, "-B", "-c", code, *map(str, argv)], cwd=self.root, stdout=subprocess.PIPE,
                              env=dict(os.environ, PYTHONPATH=str(ROOT / "src"), **env), stderr=subprocess.PIPE,
                              universal_newlines=True, timeout=300)

    def ollama(self, **kw):
        self.busy = P.Busy()
        s = T.FakeOllama(self.busy, {f"say {i}": i for i in "abc"}, **kw)
        self.addCleanup(s.close)
        return s

    def measure(self, *extra, mains=True, **kw):
        """An own-tasks run through the path of a real one. Only the meter and the charger are replaced."""
        s = self.ollama(**kw)
        a = O.parse([str(x) for x in [*self.own[1:], "--host", s.host, "--allow-battery", "m:1", *extra]])
        a.idle_s, a.cooldown_s, a.retry_wait_s = 0.4, 0, 0.1
        ac = mains if isinstance(mains, list) else [mains] * 9
        with patch.object(O.P, "build", return_value=T.FakeMeter(self.busy)), \
                patch.object(runner, "live_probe", return_value="fake"), patch.object(runner, "mac_on_ac", side_effect=ac), \
                patch.object(runner, "mac_low_power", return_value=False), patch.object(runner, "check_power_source"), \
                patch.object(platform, "system", return_value="Darwin"), redirect_stdout(io.StringIO()) as buf:
            try:
                O.run(a)
            finally:
                self.text = buf.getvalue()
        return json.loads((self.out / "results/own_tasks_result.json").read_text())


class Address(Case):
    def test_ollama_host_is_read_as_ollama_reads_it(self):
        """The cases of TestHost and TestConnectableHost in envconfig/config_test.go of Ollama, read on 2026-12-22. With a
        scheme and no port the default port of the scheme is left out here."""
        for text, want in {
                "": "http://127.0.0.1:11434", "1.2.3.4": "http://1.2.3.4:11434", ":1234": "http://127.0.0.1:1234",
                "1.2.3.4:1234": "http://1.2.3.4:1234", "example.com": "http://example.com:11434",
                "example.com:1234": "http://example.com:1234", ":66000": "http://127.0.0.1:11434",
                ":-1": "http://127.0.0.1:11434", "[::1]": "http://[::1]:11434", "::1": "http://[::1]:11434",
                "[::1]:1337": "http://[::1]:1337", " 1.2.3.4 ": "http://1.2.3.4:11434", '"1.2.3.4"': "http://1.2.3.4:11434",
                ' " 1.2.3.4 " ': "http://1.2.3.4:11434", "'1.2.3.4'": "http://1.2.3.4:11434",
                "http://1.2.3.4": "http://1.2.3.4", "http://1.2.3.4:4321": "http://1.2.3.4:4321",
                "https://1.2.3.4": "https://1.2.3.4", "https://1.2.3.4:4321": "https://1.2.3.4:4321",
                "https://example.com/ollama": "https://example.com/ollama", "ollama.com": "https://ollama.com:443",
                "0.0.0.0": "http://127.0.0.1:11434", "0.0.0.0:1234": "http://127.0.0.1:1234", "[::]": "http://[::1]:11434",
                "[::]:1234": "http://[::1]:1234", "https://0.0.0.0:4321": "https://127.0.0.1:4321",
                "http://127.0.0.1:11434/": "http://127.0.0.1:11434", "localhost": "http://localhost:11434"}.items():
            with self.subTest(text=text):
                self.assertEqual(L.ollama_address(text), want)
                os.environ["OLLAMA_HOST"] = text
                self.assertEqual(L.Ollama().host, want)

    def test_a_server_on_another_computer_stops_run_and_own_tasks(self):
        words = "must be an http address on this computer, for example http://127.0.0.1:11434. The meter reads this computer only"
        for host in ELSEWHERE:
            with self.subTest(host=host):
                rc, _, err = call([*self.own, "--host", host, "m:1"])
                self.assertEqual(rc, 2)
                self.assertIn("--host " + words, err)
                rc, _, _ = call(["run", "m:1", "--out", self.out, "--host", host])
                self.assertEqual(rc, "--host " + words)
                os.environ["OLLAMA_HOST"] = host
                self.assertIn("OLLAMA_HOST " + words, call([*self.own, "m:1"])[2])
                self.assertEqual(call(["run", "m:1", "--out", self.out])[0], "OLLAMA_HOST " + words)
                del os.environ["OLLAMA_HOST"]
        self.assertFalse(self.out.exists())
        for host in ("LOCALHOST:1", "[::1]:1", "127.0.0.2:1", "0.0.0.0:1", ":1", "http://localhost:1/"):
            with self.subTest(host=host):
                L.Ollama(host).check_local()

    def test_a_request_to_this_computer_never_goes_through_a_proxy(self):
        proxy = self.stub(403)
        server = self.stub(200, {"version": "x", "data": [{"id": "a"}]})
        ask = (f"from joulepick.ollama import Ollama\nfrom joulepick.ownserver import OpenAIClient\n"
               f"print(Ollama({server.url!r}).version(), list(OpenAIClient({server.url!r}).tags()))\n")
        for name in ("http_proxy", "HTTP_PROXY", "all_proxy"):
            with self.subTest(name=name):
                p = self.process(*self.own, "--mock", "mock-coder:small-q4_K_M", before=ask, **{name: proxy.url})
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertIn("x ['a']", p.stdout)
        self.assertEqual(proxy.seen, [])
        p = self.process("list", "--host", "http://gpu-box.example:11434", http_proxy=proxy.url)      # as before
        self.assertEqual((p.returncode, proxy.seen), (1, ["http://gpu-box.example:11434/api/tags"]))


def as_typed(text):
    """The address as JoulePick 0.1.1 stored it."""
    text = text.rstrip("/")
    return text if text.startswith("http") else "http://" + text


class Grader:
    """A stand-in for scoring.Scorer: the real task names, and every answer is right."""

    def ids(self, ds):
        return sorted((t for d, t in repeats._catalog() if d == ds), key=lambda t: int(t.split("/")[1]))

    def dataset(self, ds):
        return None, None, K.P1_DATASET_HASH[ds]

    def prompt(self, ds, tid):
        return "say " + tid

    def selftest(self, tasks):
        return len(tasks), len(tasks), [], []

    def sanitize(self, ds, tid, text):
        return text

    def evaluate(self, ds, tid, text):
        return {"task_id": tid, "dataset": ds, "pass": True, "base_status": "pass", "plus_status": "pass"}


class ContinuedRun(Case):
    """A folder of `joulepick run` that stopped before it was done, continued by the same or another command."""

    def server(self, ipv6):
        self.busy = P.Busy()
        s = mockollama.MockOllama(self.busy, {}, {}).start()
        self.addCleanup(s.stop)
        if ipv6:
            try:
                six = type("Six", (type(s.httpd),), {"address_family": socket.AF_INET6})(("::1", s.port),
                                                                                         s.httpd.RequestHandlerClass)
            except OSError:
                self.skipTest("no IPv6 on this computer")
            threading.Thread(target=six.serve_forever, daemon=True).start()
            self.addCleanup(six.server_close)
            self.addCleanup(six.shutdown)
        return s.port

    def session(self, host, stop=0):
        """One session. stop: the number of the block before which it ends, as with Ctrl-C."""
        os.environ["OLLAMA_HOST"] = host
        a = cli.parser().parse_args(["run", "mock-coder:small-q4_K_M", "mock-coder:medium-q4_K_M", "--limit", "1",
                                     "--repeats", "2", "--out", str(self.out)])
        a.idle_s, a.cooldown_s = 0.6, 0
        real, blocks = runner.run_block, []

        def block(*args):
            blocks.append(1)
            if len(blocks) == stop:
                raise KeyboardInterrupt
            real(*args)
        with patch.object(scoring, "Scorer", Grader), patch.object(scoring, "evalplus_version", return_value="0.3.1"), \
                patch.object(runner.P, "build", side_effect=lambda *x: P.MockSampler(self.busy)), \
                patch.object(runner, "live_probe", return_value="fake"), patch.object(runner, "mac_on_ac", return_value=True), \
                patch.object(runner, "mac_low_power", return_value=False), patch.object(runner, "keep_awake", return_value=None), \
                patch.object(runner, "run_block", block), redirect_stdout(io.StringIO()) as buf:
            try:
                runner.run(a)
            except KeyboardInterrupt:
                self.assertTrue(stop)
        return json.loads((self.out / "session.json").read_text())["ollama_host"], buf.getvalue()

    def started_by_0_1_1(self, host):
        with patch.object(L, "ollama_address", as_typed), patch.object(L, "on_this_computer", return_value=True):
            self.assertEqual(self.session(host, stop=2)[0], as_typed(host))

    def test_a_folder_that_0_1_1_started_goes_on_under_the_same_setting(self):
        for n, (host, ipv6) in enumerate((("0.0.0.0:{}", False), ("http://0.0.0.0:{}/", False), ("[::]:{}", True),
                                          ("[0:0:0:0:0:0:0:1]:{}", True))):
            with self.subTest(host=host):
                self.out = self.root / str(n)
                host = host.format(self.server(ipv6))
                self.started_by_0_1_1(host)
                stored, text = self.session(host)
                self.assertIn("already complete, skipped", text)
                self.assertNotIn("measurement setup", text)
                self.assertEqual(repeats.check(self.out)["attempts"], 8)
                self.assertEqual(stored, as_typed(host))

    def test_another_address_is_still_another_setup(self):
        port = self.server(False)
        self.started_by_0_1_1(f"localhost:{port}")
        stored, text = self.session(f"0.0.0.0:{port}")
        self.assertEqual(stored, f"http://127.0.0.1:{port}")
        self.assertIn("measurement setup does not match session.json", text)
        with self.assertRaisesRegex(repeats.InvalidRun, "measurement setup changed between passes"):
            repeats.check(self.out)
        self.out = self.root / "new"                                # a new folder gets the address that is asked
        self.assertEqual(self.session(f"0.0.0.0:{port}", stop=1)[0], f"http://127.0.0.1:{port}")


class MemoryForAnswers(unittest.TestCase):
    NAME = "EVALPLUS_MAX_MEMORY_BYTES"

    def limit(self, system, **env):
        clean = {k: v for k, v in os.environ.items() if k != self.NAME}
        with patch.dict(os.environ, {**clean, **env}, clear=True), patch.object(scoring.platform, "system", return_value=system), \
                patch.object(scoring, "open", lambda *a: io.StringIO("1000 5 5 5 0 5 0\n"), create=True):
            with scoring.room_for_an_answer():
                inside = os.environ.get(self.NAME)
            return inside, os.environ.get(self.NAME)

    def test_linux_adds_what_is_mapped_already(self):
        self.assertEqual(self.limit("Linux"), (str(4 * 1024 ** 3 + 1000 * os.sysconf("SC_PAGE_SIZE")), None))

    def test_a_limit_of_the_user_and_other_systems_stay_as_they_are(self):
        self.assertEqual(self.limit("Linux", EVALPLUS_MAX_MEMORY_BYTES="123"), ("123", "123"))
        self.assertEqual(self.limit("Darwin"), (None, None))


class Messages(Case):
    def openai(self, url):
        with patch.object(O.P, "build", return_value=T.FakeMeter(P.Busy())):
            return call([*self.own, "--api", "openai", "--base-url", url, "m"])[0]

    def test_an_answer_with_an_error_is_not_called_unreachable(self):
        for code, words, not_ in (
                (401, "JoulePick sends no API key, so start the server without one", "/v1 at"),
                (403, "JoulePick sends no API key, so start the server without one", "/v1 at"),
                (404, "The address may lack /v1 at its end", "API key"), (500, "answered HTTP 500", "/v1 at")):
            with self.subTest(code=code):
                said = self.openai(self.stub(code).url)
                self.assertIn(f"answered HTTP {code}", said)
                self.assertIn(words, said)
                self.assertNotIn(not_, said)
                self.assertNotIn("not reachable", said)
        self.assertNotIn("/v1 at", self.openai(self.stub(404).url + "/v1"))
        for body in ({}, b"<html>"):
            said = self.openai(self.stub(200, body).url)
            self.assertIn("answered, but not with a list of models. The address may lack /v1", said)

    def test_a_refused_connection_is_unreachable(self):
        s = Stub()
        s.close()
        self.assertIn(f"The server is not reachable at {s.url}", self.openai(s.url))
        with patch.object(O.P, "build", return_value=T.FakeMeter(P.Busy())):
            self.assertIn(f"Ollama is not reachable at {s.url}: start it with `ollama serve`",
                          call([*self.own, "--host", s.url, "m:1"])[0])

    def test_a_request_that_takes_too_long_names_the_option_and_the_folder_can_go_on(self):
        with self.assertRaises(SystemExit) as e:
            self.measure("--request-timeout", "1", delay=20)
        self.assertIn("timed out. No reply came within 1 s. --request-timeout SECONDS sets another limit", str(e.exception))
        self.assertEqual(self.measure("--request-timeout", "100")["files"]["m:1"]["solved"], 3)
        self.assertEqual(O.parse([*map(str, self.own[1:]), "m:1"]).request_timeout, 600)
        for bad in ("0", "-1", "nan", "inf", "86401", "x"):
            self.assertEqual(call([*self.own, "--request-timeout", bad, "m:1"])[0], 2)
        self.assertEqual(call([*self.own, "--rescore", "--request-timeout", "5"])[0], 2)

    def test_run_without_evalplus_says_what_to_do_and_leaves_no_folder(self):
        for models in (["--mock"], ["m:1"]):
            p = self.process("run", *models, "--out", self.out, before="sys.modules['evalplus'] = None")
            self.assertEqual((p.returncode, p.stdout, p.stderr.count("\n")), (1, "", 1), p.stderr)
            self.assertIn("python3 -m pip install evalplus==0.3.1", p.stderr)
            self.assertIn("joulepick own-tasks", p.stderr)
            self.assertFalse(self.out.exists())
        with open(ROOT / "pyproject.toml") as f:
            self.assertIn('dependencies = ["evalplus==0.3.1"]', f.read())

    def test_run_asks_for_ollama_before_it_loads_the_benchmark_data(self):
        s = Stub()
        s.close()
        with patch.object(scoring.Scorer, "__init__", return_value=None), \
                patch.object(scoring.Scorer, "ids", side_effect=AssertionError("loaded")), \
                patch.object(runner.P, "build", return_value=T.FakeMeter(P.Busy())):
            self.assertIn("Ollama is not reachable", call(["run", "m:1", "--out", self.out, "--host", s.url])[0])

    def test_windows_is_one_line(self):
        hide = "sys.modules['fcntl'] = None"
        for argv in (["run", "--mock"], [*self.own, "--mock"], ["doctor"], ["doctor", "--own-tasks"]):
            p = self.process(*argv, before=hide)
            self.assertEqual((p.returncode, p.stdout, p.stderr.count("\n")), (2, "", 1), p.stderr)
            self.assertIn("JoulePick does not run on Windows", p.stderr)
        for argv in (["--help"], ["--version"], ["own-tasks", "--help"]):
            self.assertEqual(self.process(*argv, before=hide).returncode, 0)

    def test_linux_without_the_nvidia_package(self):
        with patch.dict(sys.modules, pynvml=None), self.assertRaises(P.SamplerError) as e:
            P.NvmlSampler().check()
        self.assertIn("On Linux JoulePick can read only an NVIDIA GPU", str(e.exception))
        self.assertIn("python3 -m pip install 'nvidia-ml-py>=12'", str(e.exception))
        with open(ROOT / "pyproject.toml") as f:
            self.assertIn('nvidia = ["nvidia-ml-py>=12"]', f.read())

    def test_messages_of_this_mode_name_doctor_for_this_mode(self):
        s = self.ollama()
        with patch.object(O.P, "build", return_value=T.FakeMeter(self.busy)), patch.object(runner, "check_power_source"), \
                patch.object(runner, "live_probe", side_effect=SystemExit("changed; run `joulepick doctor`.")):
            rc = call([*self.own, "--host", s.host, "--macmon", "/a b", "m:1"])[0]
        self.assertEqual(rc, f"changed; run `joulepick doctor --own-tasks --macmon '/a b' --host {s.host}`.")


class Doctor(Case):
    def doctor(self, *argv, mains=True, low=False, meter=True, evalplus=False):
        busy = P.Busy()
        build = {"return_value": T.FakeMeter(busy)} if meter else {"side_effect": P.SamplerError("no meter")}
        with patch.object(P, "build", **build), patch.object(runner, "live_probe", return_value="fake"), \
                patch.object(runner, "mac_on_ac", return_value=mains), patch.object(runner, "mac_low_power", return_value=low), \
                patch.object(platform, "system", return_value="Darwin"), \
                patch.dict(sys.modules, {} if evalplus else {"evalplus": None}):
            rc, out, err = call(["doctor", *argv])
        return rc, out, out.strip().splitlines()[-1] if out else err

    def test_own_tasks_needs_the_meter_the_server_and_the_charger(self):
        here = ["--own-tasks", "--host", self.ollama().host]
        rc, out, last = self.doctor(*here)
        self.assertEqual((rc, last), (0, "ready for own-tasks"), out)
        self.assertNotIn("EvalPlus", out)
        self.assertIn("ok   power source: mains", out)
        s = Stub()
        s.close()
        for argv, kw, words in ((here, {"meter": False}, "FAIL energy source: no meter"),
                                (["--own-tasks", "--host", s.url], {}, "FAIL Ollama"),
                                (here, {"mains": False}, "FAIL power source: battery")):
            rc, out, last = self.doctor(*argv, **kw)
            self.assertEqual((rc, last), (1, "not ready for own-tasks"), out)
            self.assertIn(words, out)
        self.assertEqual(self.doctor(*here, mains=None)[0], 0)
        rc, out, _ = self.doctor(*here, low=True)
        self.assertEqual(rc, 0)
        self.assertIn("Low Power Mode is on", out)

    def test_plain_doctor_points_to_own_tasks_when_only_evalplus_is_missing(self):
        here = ["--host", self.ollama().host]
        rc, out, last = self.doctor(*here)
        self.assertEqual((rc, last), (1, "not ready for `joulepick run`. `joulepick own-tasks` does not need EvalPlus and can run"))
        self.assertIn("python3 -m pip install evalplus==0.3.1", out)
        for kw in ({"meter": False}, {"mains": False}):
            self.assertEqual(self.doctor(*here, **kw)[::2], (1, "not ready"))

    def test_an_ollama_elsewhere(self):
        words = "to measure, --host must be an http address on this computer"
        with patch.object(L.Ollama, "version", return_value="1"), patch.object(L.Ollama, "tags", return_value={}):
            self.assertIn("NOTE " + words, self.doctor("--host", "gpu-box.example")[1])
            rc, out, _ = self.doctor("--own-tasks", "--host", "gpu-box.example")
        self.assertEqual(rc, 1)
        self.assertIn("FAIL " + words, out)

    def test_another_server(self):
        url = self.stub(200, {"data": [{"id": "a"}]}).url
        rc, out, _ = self.doctor("--own-tasks", "--base-url", url)
        self.assertEqual(rc, 0, out)
        self.assertIn(f"ok   server at {url}, 1 models listed", out)
        self.assertEqual(self.doctor("--own-tasks", "--base-url", "http://gpu-box.example/v1")[0], 1)
        self.assertEqual(self.doctor("--base-url", url)[0], 2)

    def test_another_server_that_gives_no_list_of_models(self):
        lacks, key = "The address may lack /v1 at its end", "JoulePick sends no API key, so start the server without one"
        for code, body, end, said, words, not_ in (
                (404, None, "", "answered HTTP 404", lacks, key), (200, {}, "", "but not with a list of models", lacks, key),
                (404, None, "/v1", "answered HTTP 404", "", lacks), (401, None, "", "answered HTTP 401", key, lacks),
                (403, None, "/v1", "answered HTTP 403", key, lacks), (500, None, "", "answered HTTP 500", "", lacks)):
            with self.subTest(code=code, end=end):
                rc, out, last = self.doctor("--own-tasks", "--base-url", self.stub(code, body).url + end)
                self.assertEqual((rc, last), (1, "not ready for own-tasks"))
                line = next(x for x in out.splitlines() if x.startswith("  FAIL server: The server at "))
                self.assertIn(said, line)
                self.assertIn(words, line)
                self.assertNotIn(not_, line)
        s = Stub()
        s.close()
        out = self.doctor("--own-tasks", "--base-url", s.url)[1]
        self.assertIn("The server is not reachable at " + s.url, out)
        self.assertNotIn(lacks, out)


class ResultFiles(Case):
    def test_battery_power_is_recorded_for_each_model(self):
        r = self.measure(mains=True)
        self.assertEqual(r["files"]["m:1"]["power_source"], {"before": "mains", "after": "mains"})
        self.assertNotIn("battery", self.text)
        for ac, when in (([False, False], "before and after"), ([True, False], "after"), ([False, True], "before")):
            with self.subTest(ac=ac):
                self.out = self.root / when.replace(" ", "")
                self.own[-1] = self.out
                r = self.measure(mains=ac)
                want = {k: "mains" if x else "battery" for k, x in zip(("before", "after"), ac)}
                self.assertEqual(r["files"]["m:1"]["power_source"], want)
                self.assertEqual(json.loads((self.out / "session.json").read_text())["own_tasks"]["power_source"], {"m:1": want})
                self.assertIn(f"m:1: the computer was on battery power {when} the tasks of this model", self.text)
        r = self.measure(mains=[True] * 2)                          # the same folder again keeps what was read then
        self.assertEqual(r["files"]["m:1"]["power_source"], want)

    def test_a_finished_folder_read_by_another_python_or_system_says_so(self):
        def files():
            return {f.relative_to(self.out): re.sub(r"127\.0\.0\.1:\d+", "HOST", f.read_text())      # a new stand-in, a new port
                    for f in self.out.rglob("*") if f.is_file()}
        first = self.measure()
        before = files()
        self.assertNotIn("changed between sessions", " ".join(first["notes"]))
        self.assertEqual(self.measure()["notes"], first["notes"])
        self.assertEqual(files(), before)                           # the same Python on the same system: the same bytes
        here = (platform.platform(), sys.version.split()[0])
        with patch.object(platform, "platform", return_value="otherOS-1"):
            r = self.measure()
        system = f"platform changed between sessions of this run: {here[0]} then otherOS-1"
        self.assertEqual([n for n in r["notes"] if n not in first["notes"]], [system])
        with patch.object(platform, "platform", return_value="otherOS-1"), patch.object(sys, "version", "3.99.1 (made up)"):
            r = self.measure()
        python = f"python changed between sessions of this run: {here[1]} then 3.99.1"
        self.assertEqual([n for n in r["notes"] if n not in first["notes"]], [system, python])
        self.assertIn(python, (self.out / "results/own_tasks_report.md").read_text())
        self.assertEqual(r["files"], first["files"])                # what was measured stays

    def test_the_environment_without_a_host_name_or_a_user(self):
        import socket
        with patch.dict(os.environ, USER="PLANTEDUSER", LOGNAME="PLANTEDUSER", HOSTNAME="PLANTEDHOST"), \
                patch.object(socket, "gethostname", return_value="PLANTEDHOST"), \
                patch.object(platform, "node", return_value="PLANTEDHOST"):
            r = self.measure()
        e = r["environment"]
        self.assertEqual((r["schema_version"], r["tool_version"]), (1, joulepick.__version__))
        self.assertEqual(sorted(e), ["machine", "meter", "model_server", "platform", "python", "ram_bytes"])
        self.assertEqual(e["model_server"], {"name": "Ollama", "version": "fake"})
        self.assertEqual((e["meter"]["source"], e["meter"]["kind"]), ("fakemeter", "power"))
        report = (self.out / "results/own_tasks_report.md").read_text()
        line = next(x for x in report.splitlines() if x.startswith("Run: "))
        for x in (r["started_at"], "JoulePick " + joulepick.__version__, e["platform"], "Python " + e["python"], "Ollama fake"):
            self.assertIn(x, line)
        for f in (self.out / "results").iterdir():
            self.assertNotRegex(f.read_text(), "PLANTED|" + str(self.root))

    def test_require_decision(self):
        (self.root / "f").mkdir()
        self.tasks, self.out = F.make(self.root / "f", [
            {"id": f"t{i}", "prompt": f"p{i}", "reference": "yes"} for i in range(12)],
            {"m:1": {"answers": ["yes"] * 10 + ["no"] * 2, "gb": 1.5}})
        base = ["own-tasks", "--tasks", self.tasks, "--match", "contains", "--rescore", "--out", self.out]
        for more, want in ((["--budget-gb", "2"], 0), (["--budget-gb", "1,2"], 3), (["--budget-gb", "2", "--min-solved", "11"], 3),
                           (["--budget-gb", "2", "--min-solved", "10"], 0), ([], 2)):
            with self.subTest(more=more):
                rc, _, err = call([*base, *more, "--require-decision"])
                self.assertEqual(rc, want)
                self.assertEqual("a budget has no decision" in err, want == 3)
                self.assertEqual(call([*base, *more])[0], 0)
        check = "import sys; sys.exit(0 if open(sys.argv[1]).read() == 'yes' else 5)"
        broken = [*base[:3], "--check", f'"{sys.executable}" -c "{check}"', *base[5:]]
        self.assertEqual(call([*broken, "--budget-gb", "1", "--require-decision"])[0], 1)      # no verdict comes first
        own = ["own-tasks", "--tasks", self.tasks, "--match", "contains", "--out", self.root / "again", "--mock",
               "mock-coder:small-q4_K_M", "--budget-gb", "0.5"]
        self.assertEqual([call([*own, "--require-decision"])[0], call([*own, "--require-decision"])[0], call(own)[0]], [3, 3, 0])


if __name__ == "__main__":
    unittest.main()
