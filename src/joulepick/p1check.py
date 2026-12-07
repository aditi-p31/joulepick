"""`joulepick p1-check`: confirm that joulepick's code gives P1's published answers from P1's data.

Level 1 (always, offline, seconds): from the bundled per-task energies and solves of P1's 24 files, the
picks at 0.5, 1, 2, 4 and 8 GB, the runners-up, the McNemar p values, the 69.4 and 141.2 J per solved task
and the 2.03 ratio must match the paper.

Level 2 (with --logs DIR, about a minute): from P1's raw macmon power logs and per-task telemetry (the
`results/` folder of the Zenodo package, doi:10.5281/zenodo.24016482), joulepick's energy code must
reproduce every one of the 13,008 bundled per-task energies (count rule, 1 s samples, pooled idle).
"""
import csv
import glob
import json
import os

from . import energy as E
from . import select as S

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")


def load_bundled():
    per_task = {}
    with open(os.path.join(DATA, "p1_per_task_energy.csv")) as f:
        for r in csv.DictReader(f):
            per_task.setdefault(r["config"], {})[(r["dataset"], r["task_id"])] = {
                "j": float(r["marginal_rail_j_count_rule"]), "solved": r["solved_serial"] == "1"}
    sizes = json.load(open(os.path.join(DATA, "p1_listed_gb.json")))["listed_gb"]
    expected = json.load(open(os.path.join(DATA, "p1_expected.json")))
    return per_task, sizes, expected


def fmt_p(p):
    return "<0.001" if p < 0.001 else f"{p:.3f}"


def level1(verbose=True):
    per_task, sizes, exp = load_bundled()
    summ = S.summarize(per_task)
    checks = []

    def check(name, want, got):
        checks.append((name, want, got, want == got))

    n_rows = sum(len(v) for v in per_task.values())
    check("per-task rows (24 files x 542 tasks)", 13008, n_rows)
    for r in S.picks(summ, sizes, exp["budgets_gb"]):
        e = exp["picks"][f"{r['budget_gb']:g}"]
        check(f"{r['budget_gb']:g} GB pick", e["pick"], r["pick"])
        check(f"{r['budget_gb']:g} GB runner-up", e["runner_up"], r["runner_up"])
        check(f"{r['budget_gb']:g} GB McNemar p (raw)", e["p_raw"], fmt_p(r["p_raw"]))
    for k, v in exp["solves"].items():
        check(f"{k} solved tasks", v, summ[k]["solves"])
    for k in ("3b_q4_K_M", "7b_q2_K"):
        check(f"{k} J per solved task", exp["jps"][k], f"{summ[k]['jps']:.1f}")
    check("7B-q2_K / 3B-q4_K_M energy per solved task", exp["ratio_7b_q2_over_3b_q4"],
          f"{summ['7b_q2_K']['jps'] / summ['3b_q4_K_M']['jps']:.2f}")
    if verbose:
        for name, want, got, ok in checks:
            print(f"  {'ok  ' if ok else 'FAIL'} {name}: paper {want}, joulepick {got}")
    return all(c[3] for c in checks), checks


def key_of(run):
    cfg = run.rsplit(".", 1)[0]
    return cfg.replace("qwen2.5-coder_", "").replace("-instruct-", "_")


def level2(logs, verbose=True, tol=1e-5):
    per_task, _, _ = load_bundled()
    dirs = [logs, os.path.join(logs, "power"), os.path.join(logs, "metrics")]   # Zenodo results/ or a split copy
    find = lambda pat: sorted(p for d in dirs for p in glob.glob(os.path.join(d, pat)))  # noqa: E731
    idle_files = find("idle_baseline*.jsonl")
    if not idle_files:
        raise SystemExit(f"no idle_baseline*.jsonl under {logs}; point --logs at the Zenodo package's results/ folder")
    idle = E.idle_median(E.macmon_power(s) for p in idle_files for s in E.read_jsonl(p))
    metrics = find("*.metrics.jsonl")
    power_all = find("*.power*.jsonl")
    worst, n, missing = 0.0, 0, []
    for mp in metrics:
        run = os.path.basename(mp)[: -len(".metrics.jsonl")]
        key, ds = key_of(run), run.rsplit(".", 1)[1]
        if key not in per_task:
            continue
        pp = sorted(p for p in power_all if os.path.basename(p).startswith(run + ".power"))
        got = E.per_task_count(E.load_macmon(pp), E.read_jsonl(mp), idle, 1.0)
        for tid, j in got.items():
            ref = per_task[key].get((ds, tid))
            if ref is None:
                missing.append((key, ds, tid))
                continue
            worst = max(worst, abs(j - ref["j"]))
            n += 1
    ok = n == 13008 and worst < tol and not missing
    if verbose:
        print(f"  {'ok  ' if ok else 'FAIL'} raw logs -> per-task energy: {n} of 13008 file-tasks recomputed, "
              f"max abs difference {worst:.2e} J, pooled idle {idle:.4f} W")
    return ok, {"n": n, "max_abs_diff_j": worst, "idle_w": idle, "missing": missing[:5]}


def main(logs=None):
    print("P1 check, level 1: picks and ratios from P1's published per-task data")
    ok1, _ = level1()
    ok2 = True
    if logs:
        print("P1 check, level 2: per-task energy from P1's raw power logs")
        ok2, _ = level2(logs)
    print("P1 CHECK PASS" if ok1 and ok2 else "P1 CHECK FAIL")
    return 0 if ok1 and ok2 else 1
