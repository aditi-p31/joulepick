"""The two inputs of `joulepick own-tasks` (docs/own-tasks-reference.md): the tasks file, and the check that decides
whether one answer is right. The check is the user's own command (--check) or a built-in one (--match).

Every verdict carries the id of the check that made it, so a report can refuse a verdict of another check.
"""
import glob
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading

STDERR_KEEP = 300            # characters of the check command's stderr kept per answer
TAIL_BYTES = 65536           # of stderr, held in memory while the check runs
MATCHES = {
    "exact": "the answer equals the task's reference; white space at both ends is ignored",
    "contains": "the answer contains the task's reference as written",
    "regex": "the task's pattern (Python re.search) is found in the answer",
    "json": "the answer is JSON and equals the task's reference as a value; one code fence around it is taken off",
}
# A pattern can run for hours on an unlucky answer, so --match regex runs in a process that can be stopped.
REGEX_PROGRAM = """import json, os, re, sys
try:
    with open(os.environ["JOULEPICK_TASK_FILE"], encoding="utf-8") as f:
        pattern = json.load(f)["pattern"]
    with open(sys.argv[1], encoding="utf-8", newline="") as f:
        found = re.search(pattern, f.read())
except Exception as e:
    print(type(e).__name__, file=sys.stderr)
    sys.exit(3)
sys.exit(0 if found else 1)
"""


class BadInput(ValueError):
    """The tasks file or the check cannot be used."""


def is_own_tasks_folder(path):
    """Whether a folder holds a run of this mode. The names of its files and its block files still say so when
    session.json is missing or damaged."""
    def load(name):
        try:
            with open(name, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError, RecursionError):       # not for this check to report
            return None
    session = load(os.path.join(path, "session.json"))
    if isinstance(session, dict) and session.get("own_tasks") or glob.glob(
            os.path.join(glob.escape(path), "results", "own_tasks_*")):
        return True
    for bdir in glob.glob(os.path.join(glob.escape(path), "blocks", "*")):
        if any(glob.glob(os.path.join(glob.escape(bdir), f"*.own-tasks.{kind}.jsonl"))
               for kind in ("samples", "metrics", "serial")):
            return True
        block = load(os.path.join(bdir, "block.json"))
        if isinstance(block, dict) and block.get("datasets") == ["own-tasks"]:
            return True
    return False


# ----------------------------------------------------------------- the tasks file

def load_tasks(path):
    """[task dict] and the file's SHA-256. Every line needs a unique "id" and a "prompt"."""
    try:
        with open(path, "rb") as f:
            blob = f.read()
        text = blob.decode("utf-8")
    except OSError as e:
        raise BadInput(f"cannot read the tasks file {path}: {e.strerror or e}")
    except UnicodeDecodeError:
        raise BadInput(f"{path} is not UTF-8 text")
    tasks, seen = [], {}
    for n, line in enumerate(text.split("\n"), 1):
        if not line.strip():
            continue
        try:
            t = json.loads(line)
        except (ValueError, RecursionError) as e:
            raise BadInput(f"{path} line {n} is not valid JSON: {e}")
        if not isinstance(t, dict):
            raise BadInput(f"{path} line {n} is not a JSON object")
        for key in ("id", "prompt"):
            if not isinstance(t.get(key), str) or not t[key].strip():
                raise BadInput(f'{path} line {n} needs "{key}" as a non-empty string')
        if not t["id"].isprintable():
            raise BadInput(f'{path} line {n}: "id" has a control character')
        if "reference" in t and not isinstance(t["reference"], str):
            raise BadInput(f'{path} line {n}: "reference" must be a string')
        if t["id"] in seen:
            raise BadInput(f'{path} line {n} repeats the id {t["id"]!r} of line {seen[t["id"]]}')
        seen[t["id"]] = n
        tasks.append(t)
    if not tasks:
        raise BadInput(f"{path} holds no tasks")
    return tasks, hashlib.sha256(blob).hexdigest()


# ----------------------------------------------------------------- the user's check command

def parse_check(command):
    """The check command as an argument list. It is started directly, not through a shell."""
    try:
        command.encode("utf-8")
        argv = shlex.split(command)
    except ValueError as e:
        raise BadInput(f"cannot read --check: {e}")
    if not argv:
        raise BadInput("--check is empty")
    if not shutil.which(argv[0]):
        if os.path.isfile(argv[0]):
            path = argv[0] if os.path.dirname(argv[0]) else os.path.join(".", argv[0])
            fix = "" if os.access(argv[0], os.X_OK) else f"make it executable (chmod +x {shlex.quote(path)}) and "
            raise BadInput(f"--check: the file {argv[0]!r} exists but cannot be started like this. Either {fix}"
                           f"write it as {shlex.quote(path)}, or name its interpreter first, for example "
                           "`sh my_check.sh` or `python3 my_check.py`")
        raise BadInput(f"--check: the program {argv[0]!r} was not found")
    return argv


def run_check(argv, task, answer, timeout_s):
    """Run a check command on one answer. Returns {"status", "exit_code", "stderr", "traceback"}.

    exit 0 is pass and exit 1 is fail. Still running after timeout_s is timeout, which counts as not solved.
    Anything else (another exit code, a signal, a program that does not start) is error: the check gave no
    verdict. The check runs in its own process group, which is killed when the check ends."""
    tail = bytearray()

    def drain(pipe):
        try:
            for chunk in iter(lambda: os.read(pipe.fileno(), TAIL_BYTES), b""):
                tail.extend(chunk)
                del tail[:-TAIL_BYTES]
        except (OSError, ValueError):
            pass
    with tempfile.TemporaryDirectory(prefix="joulepick-check-") as tmp:
        ans, tj = os.path.join(tmp, "answer.txt"), os.path.join(tmp, "task.json")
        with open(ans, "wb") as f:
            f.write(answer.encode("utf-8", "replace"))
        with open(tj, "w", encoding="utf-8") as f:
            json.dump(task, f)
        env = dict(os.environ, JOULEPICK_TASK_ID=task["id"], JOULEPICK_TASK_FILE=tj)
        try:
            p = subprocess.Popen(argv + [ans], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.PIPE, env=env, start_new_session=True)
        except (OSError, ValueError) as e:
            return {"status": "error", "exit_code": None, "stderr": f"did not start: {e}"[:STDERR_KEEP],
                    "traceback": False}
        reader = threading.Thread(target=drain, args=(p.stderr,), daemon=True)
        code = None
        try:
            reader.start()
            code = p.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            pass
        finally:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            p.wait()
            reader.join(2)
            if not reader.is_alive():          # a program that left the process group can still hold the pipe
                p.stderr.close()
    text = bytes(tail).decode("utf-8", "replace").strip()
    status = "timeout" if code is None else {0: "pass", 1: "fail"}.get(code, "error")
    return {"status": status, "exit_code": code, "stderr": text[-STDERR_KEEP:], "traceback": "Traceback (most" in text}


# ----------------------------------------------------------------- the built-in checks

def _no_repeated_key(pairs):
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("a key is repeated")
    return out


def _no_constant(name):
    raise ValueError(f"{name} is not JSON")


def json_value(text):
    """The JSON value in a text. The text may be one ``` code fence and nothing else around it."""
    text = text.strip()
    m = re.fullmatch(r"(`{3,})[^\n`]*\n(.*?)\1", text, re.S)
    return json.loads(m.group(2) if m else text, object_pairs_hook=_no_repeated_key, parse_constant=_no_constant)


def same_value(a, b):
    """JSON equality: 1 equals 1.0, true does not equal 1, key order does not count, list order does."""
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same_value(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(same_value(x, y) for x, y in zip(a, b))
    return a == b


def matches(kind, task, answer):
    if kind == "exact":
        return answer.strip() == task["reference"].strip()
    if kind == "contains":
        return task["reference"].strip() in answer
    try:
        return same_value(json_value(answer), json_value(task["reference"]))
    except (ValueError, RecursionError):
        return False


def check_match_tasks(kind, tasks):
    """Stop before anything is measured when a task lacks what the match compares with."""
    key = "pattern" if kind == "regex" else "reference"
    for t in tasks:
        if not isinstance(t.get(key), str) or not t[key].strip():
            raise BadInput(f'--match {kind} needs "{key}" as a non-empty string in every task; task {t["id"]!r} has none')
        try:
            if kind == "regex":
                re.compile(t[key])
            elif kind == "json":
                json_value(t[key])
        except (re.error, ValueError, RecursionError, OverflowError) as e:
            what = "a valid Python regular expression" if kind == "regex" else "JSON"
            raise BadInput(f'--match {kind}: the "{key}" of task {t["id"]!r} is not {what}: {e}')


# ----------------------------------------------------------------- one interface for both

def printable(text):
    """A user's text on one line of a report."""
    return text if text.isprintable() else repr(text)


def escaped(text):
    """A program's message for the screen. A control character is written out, so it cannot steer the terminal."""
    return "".join(c if c.isprintable() else c.encode("unicode_escape").decode() for c in text)


def valid_record(r):
    """Whether session.json still holds a check this module can describe."""
    return (isinstance(r, dict) and isinstance(r.get("id"), str) and type(r.get("timeout_s")) in (int, float)
            and (r.get("kind") == "command" and isinstance(r.get("command"), str)
                 or r.get("kind") == "match" and r.get("match") in list(MATCHES)))


def describe(record):
    """What "solved" means, from the record a run folder keeps."""
    if record["kind"] == "match":
        limit = f", stopped after {record['timeout_s']:g} s" if record["match"] == "regex" else ""
        return f"{MATCHES[record['match']]} (--match {record['match']}{limit})"
    return f"the check command exits 0 within {record['timeout_s']:g} s. Check: {printable(record['command'])}"


def short(record):
    how = f"--match {record['match']}" if record["kind"] == "match" else f"--check {printable(record['command'])}"
    return f"{how} --check-timeout {record['timeout_s']:g}"


class Check:
    def __init__(self, command, match, timeout_s, tasks, tasks_sha256):
        self.match, self.timeout_s = match, timeout_s
        if match:
            check_match_tasks(match, tasks)
            self.argv = [sys.executable, "-I", "-S", "-c", REGEX_PROGRAM] if match == "regex" else None
            self.record = {"kind": "match", "match": match, "timeout_s": timeout_s}
        else:
            self.argv = parse_check(command)
            self.record = {"kind": "command", "command": command, "timeout_s": timeout_s, "files": self._files()}
        self.record["id"] = hashlib.sha256(json.dumps([self.record, tasks_sha256], sort_keys=True).encode()).hexdigest()

    def _files(self):
        """SHA-256 of every file the command names, so an edited check script is noticed."""
        out = {}
        for i, name in enumerate(self.argv):
            if os.path.isfile(name) and (i or os.path.dirname(name)):
                try:
                    with open(name, "rb") as f:
                        out[name] = hashlib.sha256(f.read()).hexdigest()
                except OSError:
                    pass
        return out

    def same_request(self, record):
        """The same command or match and the same timeout. An edited script keeps the request and changes the id."""
        return all(self.record.get(k) == record.get(k) for k in ("kind", "command", "match", "timeout_s"))

    def verdict(self, task, answer):
        if self.argv:
            return run_check(self.argv, task, answer, self.timeout_s)
        ok = matches(self.match, task, answer)
        return {"status": "pass" if ok else "fail", "exit_code": None, "stderr": "", "traceback": False}

    def try_references(self, tasks, log):
        """Run the check on the reference answers before anything is measured. Each must pass."""
        with_ref = [t for t in tasks if "reference" in t]
        if not with_ref:
            log('check: no task has a "reference" answer, so it was not tried before measuring')
        for t in with_ref:
            r = self.verdict(t, t["reference"])
            if r["status"] != "pass":
                raise BadInput(f"the check does not pass the reference answer of task {t['id']!r} "
                               f"({r['status']}, exit code {r['exit_code']}). Nothing was measured."
                               + (" Check output withheld because it may contain private text." if r["stderr"] else ""))
        if with_ref:
            log(f"check: {len(with_ref)}/{len(with_ref)} reference answers pass")
        return len(with_ref)
