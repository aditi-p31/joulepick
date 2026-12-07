"""Coding tasks: EvalPlus HumanEval+ and MBPP+, in dataset order, as P1 ran them."""

DATASETS = ("humaneval", "mbpp")
N_FULL = {"humaneval": 164, "mbpp": 378}
QUICK = {"humaneval": 20, "mbpp": 30}            # quick suite: evenly spaced tasks from each benchmark
# Left out of the quick suite only: EvalPlus 0.3.1 can never pass HumanEval/32 (see scoring.KNOWN_UNPASSABLE),
# so in a 50-task screening run it would be a dead slot. The full suite keeps it, as P1 did.
QUICK_SKIP = {("humaneval", "HumanEval/32")}
# EvalPlus dataset hashes P1 scored against (EvalPlus 0.3.1: HumanEval+ v0.1.10, MBPP+ v0.2.0)
P1_DATASET_HASH = {"humaneval": "fe585eb4df8c88d844eeb463ea4d0302", "mbpp": "ee43ecabebf20deef4bb776a405ac5b1"}
P1_EVALPLUS_VERSION = "0.3.1"


def load_problems(ds):
    """{task_id: problem} and the dataset hash, from the installed EvalPlus."""
    if ds == "humaneval":
        from evalplus.data import get_human_eval_plus, get_human_eval_plus_hash
        return get_human_eval_plus(), get_human_eval_plus_hash()
    if ds == "mbpp":
        from evalplus.data import get_mbpp_plus, get_mbpp_plus_hash
        return get_mbpp_plus(), get_mbpp_plus_hash()
    raise ValueError(f"unknown dataset {ds!r}")


def even_subset(ids, n):
    """n task ids spread evenly over the list, first id included; all ids if n >= len(ids)."""
    ids = list(ids)
    if n <= 0 or n >= len(ids):
        return ids
    step = len(ids) / n
    return [ids[int(i * step)] for i in range(n)]


def select(ids_by_ds, suite="quick", datasets=DATASETS, limit=0):
    """[(dataset, task_id)] for a suite. ids_by_ds: {dataset: [task ids in dataset order]}."""
    if suite not in ("quick", "full"):
        raise ValueError(f"unknown suite {suite!r} (quick or full)")
    out = []
    for ds in datasets:
        ids = list(ids_by_ds[ds])
        if suite == "quick":
            ids = even_subset([t for t in ids if (ds, t) not in QUICK_SKIP], QUICK[ds])
        if limit:
            ids = ids[:limit]
        out += [(ds, t) for t in ids]
    return out
