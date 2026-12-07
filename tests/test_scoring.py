"""The EvalPlus scorer: self-test, sanitizer equivalence with P1, and (slow) P1's frozen verdicts.

Needs EvalPlus 0.3.1 with its datasets. The P1 comparisons need P1's August samples: set JOULEPICK_P1_DATA
to a folder holding august_samples/, august_sanitized/ and inputs/tuning_p1_*_serial.jsonl (P1's raw
and sanitized answers and serial verdicts; not part of this repository); they are skipped otherwise. JOULEPICK_SLOW=1 adds the 542-task checks.
"""
import json
import os
import platform
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
from joulepick import scoring, tasks as T  # noqa: E402

P1_DATA = os.environ.get("JOULEPICK_P1_DATA", "")
SLOW = os.environ.get("JOULEPICK_SLOW") == "1"
CFG = "qwen2.5-coder_3b-instruct-q4_K_M"

_SC = None


def scorer():
    global _SC
    if _SC is None:
        _SC = scoring.Scorer()
    return _SC


class Env(unittest.TestCase):
    def test_macos_memory_limit_is_lifted(self):
        v = scoring.prepare_env()
        if platform.system() == "Darwin":
            self.assertEqual(v, os.environ.get("EVALPLUS_MAX_MEMORY_BYTES"))
            self.assertIsNotNone(v)


class SelfTest(unittest.TestCase):
    def test_quick_suite_reference_solutions(self):
        sc = scorer()
        tl = T.select({ds: sc.ids(ds) for ds in T.DATASETS}, "quick")
        self.assertEqual(len(tl), 50)
        ok, n, failed, known = sc.selftest(tl)
        self.assertEqual(failed, [])
        self.assertEqual(ok, n)
        self.assertEqual(n, 50)                            # every quick task can be solved
        self.assertEqual(known, [])                        # HumanEval/32 is left out of the quick suite
        if scoring.evalplus_version() == "0.3.1":         # ... and still fails as expected when checked alone
            ok, n, failed, known = sc.selftest([("humaneval", "HumanEval/32")])
            self.assertEqual((failed, known), ([], ["HumanEval/32"]))

    def test_wrong_answer_fails(self):
        r = scorer().evaluate("humaneval", "HumanEval/0", "def has_close_elements(numbers, threshold):\n    return None\n")
        self.assertFalse(r["pass"])

    @unittest.skipUnless(SLOW, "JOULEPICK_SLOW=1")
    def test_full_suite_reference_solutions(self):
        sc = scorer()
        ok, n, failed, known = sc.selftest(T.select({ds: sc.ids(ds) for ds in T.DATASETS}, "full"))
        self.assertEqual(failed, [])
        self.assertEqual(n + len(known), 542)


@unittest.skipUnless(P1_DATA and os.path.isdir(P1_DATA), "set JOULEPICK_P1_DATA to P1's August data folder")
class P1Equivalence(unittest.TestCase):
    def test_sanitizer_matches_p1_sanitized_file(self):
        sc = scorer()
        for ds in T.DATASETS:
            raw = [json.loads(l) for l in open(os.path.join(P1_DATA, "august_samples", f"{CFG}.{ds}.samples.jsonl"))]
            ref = {json.loads(l)["task_id"]: json.loads(l)["solution"] for l in
                   open(os.path.join(P1_DATA, "august_sanitized", f"{CFG}.{ds}.samples-sanitized.jsonl"))}
            diff = [s["task_id"] for s in raw if sc.sanitize(ds, s["task_id"], s["solution"]) != ref[s["task_id"]]]
            self.assertEqual(diff, [], f"{ds}: sanitized code differs from P1's for {diff[:5]}")
            self.assertEqual(len(raw), T.N_FULL[ds])

    @unittest.skipUnless(SLOW, "JOULEPICK_SLOW=1")
    def test_scorer_reproduces_p1_frozen_verdicts(self):
        sc = scorer()
        for ds in T.DATASETS:
            frozen = next(json.loads(l)["per_task"] for l in
                          open(os.path.join(P1_DATA, "inputs", f"tuning_p1_{ds}_serial.jsonl"))
                          if json.loads(l)["id"] == CFG)
            raw = [json.loads(l) for l in open(os.path.join(P1_DATA, "august_samples", f"{CFG}.{ds}.samples.jsonl"))]
            diff = []
            for s in raw:
                got = sc.evaluate(ds, s["task_id"], sc.sanitize(ds, s["task_id"], s["solution"]))["pass"]
                if got != (frozen.get(s["task_id"]) is True):
                    diff.append(s["task_id"])
            self.assertEqual(diff, [], f"{ds}: verdicts differ from P1's frozen vector for {diff[:5]}")


if __name__ == "__main__":
    unittest.main()
