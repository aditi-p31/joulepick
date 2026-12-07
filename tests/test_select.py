"""Known answers for sizes, tests and picks."""
import math
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
from joulepick import select as S  # noqa: E402
from joulepick.analyze import tag_size_quant  # noqa: E402


class ListedSize(unittest.TestCase):
    def test_registry_manifest_sizes_match_p1_listed_sizes(self):
        # total bytes of four P1 files (registry manifests) -> the size `ollama list` showed (P1 Table 4)
        self.assertAlmostEqual(S.listed_gb(397_821_516), 0.397)     # 0.5B-q4_K_M, "397 MB"
        self.assertAlmostEqual(S.listed_gb(1_590_485_298), 1.6)     # 3B-q3_K_M
        self.assertAlmostEqual(S.listed_gb(1_929_912_626), 1.9)     # 3B-q4_K_M
        self.assertAlmostEqual(S.listed_gb(3_015_954_119), 3.0)     # 7B-q2_K, fits "3 GB as listed"

    def test_whole_units_at_ten_or_more(self):
        self.assertAlmostEqual(S.listed_gb(986_000_000), 0.986)
        self.assertAlmostEqual(S.listed_gb(10_900_000_000), 10.0)
        self.assertAlmostEqual(S.listed_gb(4_683_087_332), 4.7)


class Tests(unittest.TestCase):
    def test_mcnemar_exact(self):
        self.assertEqual(S.mcnemar_p(0, 0), 1.0)
        self.assertAlmostEqual(S.mcnemar_p(0, 5), 2 / 32)
        self.assertAlmostEqual(S.mcnemar_p(5, 0), 2 / 32)
        self.assertAlmostEqual(S.mcnemar_p(3, 3), 1.0)
        self.assertAlmostEqual(S.mcnemar_p(2, 8), 2 * (1 + 10 + 45) / 1024)

    def test_holm(self):
        h = S.holm([("a", 0.01), ("b", 0.04), ("c", 0.03)])
        self.assertAlmostEqual(h["a"], 0.03)
        self.assertAlmostEqual(h["c"], 0.06)
        self.assertAlmostEqual(h["b"], 0.06)


def make(solved_sets, energies, n=10):
    pt = {}
    for f, sset in solved_sets.items():
        pt[f] = {("humaneval", f"T{i}"): {"j": energies[f] / n, "solved": i in sset} for i in range(n)}
    return S.summarize(pt)


class Picks(unittest.TestCase):
    def test_pick_most_solved_ties_to_lower_energy(self):
        s = make({"a": {0, 1, 2}, "b": {0, 1, 2}, "c": {0, 1, 2, 3, 4}},
                 {"a": 30.0, "b": 15.0, "c": 100.0})
        self.assertAlmostEqual(s["a"]["jps"], 10.0)
        self.assertAlmostEqual(s["b"]["jps"], 5.0)
        rows = S.picks(s, {"a": 0.9, "b": 1.0, "c": 3.0}, (0.5, 1, 4))
        self.assertIsNone(rows[0]["pick"])
        self.assertEqual((rows[1]["pick"], rows[1]["runner_up"]), ("b", "a"))
        self.assertEqual((rows[2]["pick"], rows[2]["runner_up"]), ("c", "b"))
        self.assertEqual((rows[2]["pick_only"], rows[2]["runner_only"]), (2, 0))
        self.assertAlmostEqual(rows[2]["p_raw"], 0.5)

    def test_frontier_and_ratio(self):
        s = make({"a": {0, 1}, "b": {0, 1, 2, 3}, "c": {0, 1, 2}}, {"a": 4.0, "b": 12.0, "c": 30.0})
        self.assertEqual(S.frontier(s), ["a", "b"])               # c is beaten by b on both
        r = S.ratios(s, "a")
        self.assertAlmostEqual(r["b"], 1.5)

    def test_no_solves_is_infinite_energy(self):
        s = make({"a": set(), "b": {1}}, {"a": 5.0, "b": 5.0})
        self.assertTrue(math.isinf(s["a"]["jps"]))
        self.assertTrue(math.isinf(S.ratios(s, "b")["a"]))


class Tags(unittest.TestCase):
    def test_tag_parsing(self):
        self.assertEqual(tag_size_quant("qwen2.5-coder:3b-instruct-q4_K_M"), (3.0, "q4_K_M"))
        self.assertEqual(tag_size_quant("qwen2.5-coder:0.5b-instruct-fp16"), (0.5, "fp16"))
        self.assertEqual(tag_size_quant("qwen2.5-coder:7b-instruct-q8_0"), (7.0, "q8_0"))
        self.assertEqual(tag_size_quant("granite-code:8b-instruct-q2_K"), (8.0, "q2_K"))
        self.assertEqual(tag_size_quant("qwen2.5-coder:1.5b"), (1.5, None))
        self.assertEqual(tag_size_quant("mock-coder:small-q4_K_M"), (None, "q4_K_M"))


if __name__ == "__main__":
    unittest.main()
