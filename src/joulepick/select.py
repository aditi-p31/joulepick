"""From per-task results to a choice of file: energy per solved task, ratios, and the pick per budget.

The rules are the paper's (P1; its analysis script is in the Zenodo package, doi:10.5281/zenodo.24016482):
  energy per solved task  total marginal energy over all tasks run / number of tasks solved
  pick per budget         among files whose listed size fits the budget, the most solved tasks,
                          ties broken by lower energy per solved task
  runner-up               the next file in the same order; exact two-sided McNemar test on the
                          tasks one file solved and the other did not
  frontier                files no other file beats on both solves and energy per solved task
"""
import math

DEFAULT_BUDGETS_GB = (0.5, 1, 2, 4, 8)


def listed_gb(size_bytes):
    """The size `ollama list` prints, in decimal GB.

    Ollama formats bytes with decimal units, printing whole numbers at 10 or more units and one decimal
    below that (format.HumanBytes). P1's budgets use this listed size, so 3,015,954,119 bytes is 3.0 GB
    and 397,821,516 bytes is 0.397 GB ("397 MB")."""
    b = int(size_bytes)
    for unit, scale in (("TB", 1e12), ("GB", 1e9), ("MB", 1e6), ("KB", 1e3)):
        if b >= scale:
            v = b / scale
            if v >= 10:
                shown = math.floor(v)
            elif v != math.trunc(v):
                shown = float(f"{v:.1f}")
            else:
                shown = v
            return shown * scale / 1e9
    return b / 1e9


def mcnemar_p(b, c):
    """Exact two-sided McNemar: 2 * P(Bin(b + c, 0.5) <= min(b, c)), capped at 1."""
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    return min(1.0, 2 * sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n)


def holm(pairs):
    """pairs [(label, p)] -> {label: Holm-adjusted p} (step-down, monotone, capped at 1)."""
    m = len(pairs)
    out, running = {}, 0.0
    for i, (lab, p) in enumerate(sorted(pairs, key=lambda x: x[1])):
        running = max(running, (m - i) * p)
        out[lab] = min(1.0, running)
    return out


def summarize(per_task):
    """per_task: {file: {(dataset, task_id): {"j": marginal J, "solved": bool}}}
    -> {file: {"n", "solves", "energy_j", "jps", "solved_set"}}"""
    out = {}
    for f, tasks in per_task.items():
        solved = {k for k, v in tasks.items() if v["solved"]}
        e = sum(v["j"] for v in tasks.values())
        out[f] = {"n": len(tasks), "solves": len(solved), "energy_j": e,
                  "jps": e / len(solved) if solved else float("inf"), "solved_set": solved}
    return out


def rank_key(s):
    return (-s["solves"], s["jps"])


def picks(summary, sizes_gb, budgets=DEFAULT_BUDGETS_GB):
    """One row per budget: pick, runner-up and the McNemar test between them."""
    rows = []
    for b in budgets:
        fits = sorted((f for f in summary if sizes_gb.get(f) is not None and sizes_gb[f] <= b + 1e-9),
                      key=lambda f: rank_key(summary[f]))
        row = {"budget_gb": b, "pick": fits[0] if fits else None, "runner_up": None,
               "pick_only": None, "runner_only": None, "p_raw": None, "n_fit": len(fits)}
        if len(fits) >= 2:
            a, r = summary[fits[0]], summary[fits[1]]
            row["runner_up"] = fits[1]
            row["pick_only"] = len(a["solved_set"] - r["solved_set"])
            row["runner_only"] = len(r["solved_set"] - a["solved_set"])
            row["p_raw"] = mcnemar_p(row["pick_only"], row["runner_only"])
        rows.append(row)
    return rows


def energy_note(row, summary, sizes_gb, holm_p):
    """When the pick's lead is unresolved: the fitting file with the lowest J/solve that the pick does not
    beat on solves after Holm correction, if it uses less energy per solve than the pick. The pick itself
    stays the pick; this only names the cheaper file the solves cannot tell apart.
    holm_p(a, b) -> Holm-adjusted p of the pair. Returns {"file", "saving", "p_holm"} or None."""
    pick = row["pick"]
    pj = summary[pick]["jps"]
    if not math.isfinite(pj):
        return None
    cands = [f for f in summary if f != pick and sizes_gb.get(f) is not None
             and sizes_gb[f] <= row["budget_gb"] + 1e-9 and summary[f]["jps"] < pj
             and (holm_p(pick, f) if holm_p(pick, f) is not None else 1.0) >= 0.05]
    if not cands:
        return None
    f = min(cands, key=lambda x: summary[x]["jps"])
    return {"file": f, "saving": 1 - summary[f]["jps"] / pj, "p_holm": holm_p(pick, f)}


def frontier(summary):
    """Files not dominated on (solves up, J per solve down), cheapest first."""
    pts = {f: (s["solves"], s["jps"]) for f, s in summary.items()}
    fr = [f for f, (p, j) in pts.items()
          if not any(p2 >= p and j2 <= j and (p2 > p or j2 < j) for f2, (p2, j2) in pts.items() if f2 != f)]
    return sorted(fr, key=lambda f: pts[f][1])


def ratios(summary, reference):
    """{file: J per solve / reference's J per solve}."""
    ref = summary[reference]["jps"]
    return {f: (s["jps"] / ref if math.isfinite(s["jps"]) and ref and math.isfinite(ref) else float("inf"))
            for f, s in summary.items()}
