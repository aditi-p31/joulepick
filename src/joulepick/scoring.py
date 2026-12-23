"""Serial EvalPlus scoring, the way the paper's (P1's) correctness was produced: sanitize each raw
answer, then run base and plus tests one task at a time.
A task is solved only when both test sets pass.

macOS trap: EvalPlus 0.3.1 asks the OS for a 4 GiB address-space limit before each test. macOS refuses
it, the test process crashes, and every task scores as failed with no error shown. joulepick sets
EVALPLUS_MAX_MEMORY_BYTES=-1 on macOS (no limit) and runs a self-test on the reference solutions before
it scores anything.
"""
import contextlib
import os
import platform

from . import tasks as T


class EvalPlusMissing(ImportError):
    """EvalPlus, or a package it needs, cannot be imported. The message says what to do."""


def need_evalplus():
    try:
        import evalplus.data, evalplus.evaluate, evalplus.sanitize  # noqa: E401, F401
    except ImportError as e:
        raise EvalPlusMissing(f"EvalPlus is missing or not complete ({e}). Install it with "
                              f"`python3 -m pip install evalplus=={T.P1_EVALPLUS_VERSION}`. To measure your own tasks "
                              "without EvalPlus, use `joulepick own-tasks`") from e


def prepare_env():
    if platform.system() == "Darwin" and "EVALPLUS_MAX_MEMORY_BYTES" not in os.environ:
        os.environ["EVALPLUS_MAX_MEMORY_BYTES"] = "-1"
    return os.environ.get("EVALPLUS_MAX_MEMORY_BYTES")


@contextlib.contextmanager
def room_for_an_answer():
    """On Linux EvalPlus limits the address space of the process that runs an answer to 4 GB. That process is a copy of
    this one, so memory that this one has mapped counts too, and a right answer can fail. Threads map a lot: a computer
    with many cores is enough. Here each answer gets the 4 GB on top. A limit that the user set stays."""
    name = "EVALPLUS_MAX_MEMORY_BYTES"
    if platform.system() != "Linux" or name in os.environ:
        yield
        return
    with open("/proc/self/statm") as f:
        mapped = int(f.read().split()[0]) * os.sysconf("SC_PAGE_SIZE")
    os.environ[name] = str(4 * 1024 ** 3 + mapped)
    try:
        yield
    finally:
        del os.environ[name]


def evalplus_version():
    import evalplus
    return getattr(evalplus, "__version__", None)


class Scorer:
    def __init__(self):
        prepare_env()
        need_evalplus()
        self._ds = {}

    def dataset(self, ds):
        """(problems, expected outputs, dataset hash), loaded once."""
        if ds not in self._ds:
            from evalplus.evaluate import get_groundtruth
            from evalplus.eval._special_oracle import MBPP_OUTPUT_NOT_NONE_TASKS
            probs, h = T.load_problems(ds)
            exp = get_groundtruth(probs, h, MBPP_OUTPUT_NOT_NONE_TASKS if ds == "mbpp" else [])
            self._ds[ds] = (probs, exp, h)
        return self._ds[ds]

    def ids(self, ds):
        return list(self.dataset(ds)[0].keys())

    def prompt(self, ds, task_id):
        return self.dataset(ds)[0][task_id]["prompt"]

    def sanitize(self, ds, task_id, raw):
        """EvalPlus's sanitizer, called as its `evalplus.sanitize` command calls it on a samples file."""
        from evalplus.sanitize import sanitize
        return sanitize(code=raw, entrypoint=self.dataset(ds)[0][task_id]["entry_point"])

    def evaluate(self, ds, task_id, solution):
        from evalplus.config import DEFAULT_GT_TIME_LIMIT_FACTOR, DEFAULT_MIN_TIME_LIMIT
        from evalplus.evaluate import check_correctness
        probs, exp, _ = self.dataset(ds)
        with room_for_an_answer():
            res = check_correctness(ds, 0, probs[task_id], solution, exp[task_id], False, True, task_id,
                                    DEFAULT_MIN_TIME_LIMIT, DEFAULT_GT_TIME_LIMIT_FACTOR)
        bs, ps = res["base"][0], res["plus"][0]
        return {"task_id": task_id, "dataset": ds, "pass": bs == "pass" and ps == "pass",
                "base_status": bs, "plus_status": ps}

    def reference(self, ds, task_id):
        p = self.dataset(ds)[0][task_id]
        return p["prompt"] + p["canonical_solution"]

    def selftest(self, task_list):
        """Score the reference solutions of the given tasks. Every one must pass, apart from tasks the
        installed EvalPlus can never pass (KNOWN_UNPASSABLE), which must fail as expected.
        Returns (passed, checked, failed, known) where failed lists unexpected results."""
        ver = evalplus_version()
        failed, known = [], []
        for ds, tid in task_list:
            r = self.evaluate(ds, tid, self.reference(ds, tid))
            if (ver, ds, tid) in KNOWN_UNPASSABLE:
                known.append(tid)
                if r["pass"]:
                    failed.append((ds, tid, "passed, but EvalPlus " + ver + " should fail it", ""))
            elif not r["pass"]:
                failed.append((ds, tid, r["base_status"], r["plus_status"]))
        n = len(task_list) - len(known)
        return n - sum(1 for f in failed if f[1] not in known), n, failed, known


# Tasks the scorer can never pass. EvalPlus 0.3.1's special check for HumanEval/32 (find_zero) skips the
# line that records a passed input, so every answer, the reference included, is scored as failed. P1 used
# EvalPlus 0.3.1 and has the same: HumanEval/32 is unsolved for all 24 files. All files lose it equally,
# so picks and ratios are unaffected; joulepick keeps it for comparability with P1 and says so.
KNOWN_UNPASSABLE = {("0.3.1", "humaneval", "HumanEval/32")}


SELFTEST_HINT = (
    "The scorer failed reference solutions, so it would score real answers as failed too.\n"
    "On macOS this is usually EvalPlus's memory limit: set EVALPLUS_MAX_MEMORY_BYTES=-1 (joulepick sets it\n"
    "unless you set it yourself). Also check that EvalPlus is 0.3.1 and its datasets downloaded completely."
)
