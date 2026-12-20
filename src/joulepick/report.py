"""Print and write the results of a run."""
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile

from . import analyze as A

# The columns of the public P1 dataset (huggingface.co/datasets/aditiPatodiya/code-llm-gguf-energy-per-solve)
PER_TASK_COLS = ["config", "dataset", "task_id", "marginal_rail_j_count_rule", "solved_serial"]
# joulepick appends these, so a CSV that travels without result.json still says what its energy column holds
PER_TASK_EXTRA = ["energy_source", "energy_scope", "energy_rule", "idle_rule"]
PER_FILE_COLS = ["config", "complete", "dataset", "decode_cold_first10pct", "decode_slope_per100",
                 "decode_tps_mean", "decode_tps_median", "decode_tps_p10", "decode_warm_last10pct",
                 "energy_coverage_s", "energy_j_marginal", "energy_j_total", "j_per_solve_marginal",
                 "mj_per_token_marginal", "n_scored", "n_tasks", "out_tokens_total", "pass1_base", "pass1_plus",
                 "power_w_mean_active", "prefill_tps_median", "quant", "size_b", "truncated_frac", "wall_s_total"]
MIN_DISCORDANT = 6           # 2 * 0.5**6 = 0.031: the fewest one-sided wins an exact McNemar test can call


def fmt_p(p):
    if p is None:
        return "-"
    return "<0.001" if p < 0.001 else f"{p:.3f}"


def fmt_j(x):
    return "-" if x is None or not math.isfinite(x) else f"{x:.1f}"


def gb(x):
    return "-" if x is None else (f"{x:.3f}" if x < 1 else f"{x:.1f}")


def budget_text(value):
    """Keep distinct user thresholds distinct, even when they differ past six significant digits."""
    return str(value).removesuffix(".0")


def byte_count(value):
    return str(value) if type(value) is int and value > 0 else "-"


def table(rows, header):
    w = [max(len(str(h)), *(len(str(r[i])) for r in rows)) if rows else len(str(h)) for i, h in enumerate(header)]
    line = lambda r: "  ".join(str(c).ljust(w[i]) if i == 0 else str(c).rjust(w[i]) for i, c in enumerate(r))  # noqa: E731
    return "\n".join([line(header), line(["-" * x for x in w])] + [line(r) for r in rows])


def scope_of(res):
    src = res["session"].get("sampler", {}).get("source")
    return {"macmon": res["scope"], "nvml": "gpu_board", "mock": "simulated", "mockctr": "simulated"}.get(src, src)


def text_report(res):
    s, files, rat, ref = res["summary"], res["files"], res["ratios"], res["reference"]
    sess = res["session"]
    sset = sess.get("settings", {})
    smp = sess.get("sampler", {})
    order = sorted(s, key=lambda f: (files[f]["listed_gb"] or 0, f))
    many = any((files[f].get("passes") or 1) > 1 for f in s)
    rows = []
    for f in order:
        ci = res["ratio_ci95"].get(f)
        row = [f, gb(files[f]["listed_gb"]), f"{s[f]['solves']}/{s[f]['n']}",
               f"{100 * s[f]['solves'] / s[f]['n']:.1f}" if s[f]["n"] else "-", fmt_j(s[f]["jps"]),
               f"{rat[f]:.2f}" if math.isfinite(rat[f]) else "-",
               f"{ci[0]:.2f} to {ci[1]:.2f}" if ci else "-"]
        if many:
            sp = files[f].get("pass_spread")
            row.append("-" if sp is None else f"{100 * sp:.1f}%")
        row.append("yes" if f in res["frontier"] else "")
        row.extend(byte_count(files[f].get(k)) for k in ("size_bytes", "size_loaded"))
        rows.append(row)
    head = ["file", "listed GB", "solved", "pass %", "J/solve", f"vs {ref}", "95% CI"]
    head += ["pass spread"] if many else []
    head += ["frontier", "file bytes", "loaded bytes"]
    idle_txt = (f"idle baseline {res['idle_pooled_w']:.2f} W subtracted (one baseline for all files, as in the paper)"
                if res["idle_mode"] == "pooled" else "each file's own idle baseline subtracted (--idle block)")
    out = ["joulepick: energy per solved task", "",
           f"Energy: {smp.get('source')} ({smp.get('scope')}), {idle_txt}, rule {res['rule']}",
           f"Tasks: {sset.get('suite')} suite, {sset.get('n_tasks')} tasks "
           f"({', '.join(sset.get('datasets', []))}); solved = EvalPlus base and plus tests pass"]
    if many or (sess.get("repeats") or 1) > 1:
        out.append("Historical calculation uses pass 1 verdicts with mean energy across usable passes. "
                   "Use repeat-report for correctness across passes.")
    n_list = len(sess.get("models_order") or []) or len(files) + len(res["excluded"])
    if len(files) < n_list:
        out.append(f"{len(files)} of {n_list} files have usable results; the others are listed under Excluded.")
    if sset.get("limit"):
        out.append(f"TEST RUN (--limit {sset['limit']}): not a result.")
    elif sset.get("suite") == "quick":
        out.append(f"Screening run on {sset.get('n_tasks')} tasks: treat the picks as provisional and confirm "
                   "the top files with --suite full.")
    out += ["", table(rows, head), "",
            "Pick per listed-size budget. Rank by solves, then lower energy per solve.",
            "Rounded decimal GB can hide extra file bytes. Check disk and memory limits separately.",
            "Loaded bytes are Ollama's pass 1 snapshot. Peak memory is unknown. A dash means unavailable.", ""]
    prow, extra = [], []
    for r in res["picks"]:
        if not r["pick"]:
            prow.append([f"{budget_text(r['budget_gb'])} GB", "no file fits", "", "", "", "", "", ""])
            continue
        sp = s[r["pick"]]
        prow.append([f"{budget_text(r['budget_gb'])} GB", r["pick"], f"{sp['solves']}", fmt_j(sp["jps"]), r["runner_up"] or "-",
                     fmt_p(r["p_raw"]), fmt_p(r["p_holm_all_pairs"]), r["label"]])
        if r.get("not_valid_because"):
            extra.append(f"At {budget_text(r['budget_gb'])} GB the label is withheld because of: "
                         + ", ".join(r["not_valid_because"]) + " (see Flags and Excluded).")
        n = r.get("energy_note")
        if n:
            extra.append(f"At {budget_text(r['budget_gb'])} GB, {r['pick']} and {n['file']} are not separable on solves "
                         f"(Holm p {fmt_p(n['p_holm'])}); {n['file']} uses {100 * n['saving']:.0f}% less energy "
                         "per solved task.")
    out.append(table(prow, ["budget", "pick", "solved", "J/solve", "runner-up", "McNemar p", "Holm p", "evidence"]))
    if extra:
        out += [""] + extra
    sens = res.get("idle_sensitivity") or {}
    other = sens.get("other_rule")
    for c in sens.get("changed", []):
        out.append(f"The pick at {budget_text(c['budget_gb'])} GB depends on the idle rule: {c[res['idle_mode']] or 'none'} with "
                   f"this rule, {c[other] or 'none'} with --idle {other}"
                   + (" (that rule also leaves out other files)." if sens.get("exclusions_differ") else "."))
    if other and "error" not in sens:
        mv = sens.get("max_ratio_change")
        parts = ["picks unchanged" if not sens.get("changed") else "picks change as above"]
        if mv is not None:
            parts.append(f"ratios move by up to {100 * mv:.1f}%")
        parts.append("frontier unchanged" if not sens.get("frontier_changed")
                     else "frontier changes for " + ", ".join(sens["frontier_changed"]))
        out.append(f"With --idle {other} instead: " + "; ".join(parts) + ".")
    loads = [f"{f} {files[f]['load_s']:.1f} s" + (f", {files[f]['load_j_marginal']:.1f} J"
                                                     if files[f].get("load_j_marginal") is not None else "")
             for f in order if files[f].get("load_s") is not None]
    out += ["", "How to read this:",
            "- McNemar p: exact test of the pick against the runner-up on the tasks only one of them solved.",
            "  Holm p: the same test corrected over all pairs of files. \"Significant lead\" needs Holm p below 0.05.",
            f"- A lead can be significant only if the pick solves at least {MIN_DISCORDANT} tasks the runner-up does "
            "not, with none the other way; mixed counts need more, and more files can need more.",
            "- \"Lead unresolved\" does not mean the two files are equal. \"Not valid: see flags\" means a flag "
            "below affects the pick or the runner-up.",
            "- 95% CI: bootstrap over tasks for the ratio to the reference file.",
            "- Model loading is not timed and not in J/solve (the paper's published numbers include two cold loads per "
            "file). Load time and energy: " + ("; ".join(loads) if loads else "-") + ".",
            "- Ratios compare files measured on this machine in this run. Absolute joules depend on the machine."]
    if smp.get("source") == "macmon":
        out.append("- macmon reads Apple's IOReport estimates, not wall power; display, SSD and power-supply "
                   "losses are outside the measured rails.")
    elif smp.get("source") == "nvml":
        out.append("- NVML reads the GPU board's energy counter; the CPU, RAM and power supply are outside it.")
    if res["excluded"]:
        out += ["", "Excluded files (left out of picks, ratios and tests):"]
        out += [f"  - {t}: {'; '.join(r)}" for t, r in res["excluded"].items()]
    warns = [f"  - {t}: {w}" for t, f in files.items() for w in f["warnings"]]
    if warns:
        out += ["", "Flags (a pick or runner-up with a flag is labelled \"not valid\"):"] + warns
    notes = [f"  - {n}" for n in res["notes"]] + [f"  - {t}: {n}" for t, f in files.items() for n in f["notes"]]
    if sens.get("error"):
        notes.append(f"  - picks under --idle {sens['other_rule']} could not be computed: {sens['error']}")
    if notes:
        out += ["", "Notes:"] + notes
    for w in sess.get("warnings", []):
        out.append(f"warning: {w}")
    return "\n".join(out)


def json_safe(x):
    """NaN and infinity become null, so strict JSON readers accept result.json."""
    if isinstance(x, float):
        return x if math.isfinite(x) else None
    if isinstance(x, dict):
        return {str(k) if not isinstance(k, str) else k: json_safe(v) for k, v in x.items()}
    if isinstance(x, (list, tuple, set)):
        return [json_safe(v) for v in x]
    return x


def write_fresh(run_dir, attempt, **options):
    """Create one private, complete export without changing the measurement folder."""
    source, target = Path(run_dir).resolve(), Path(attempt)
    if source == target.resolve() or source in target.resolve().parents:
        raise ValueError("choose an output outside the run folder")
    target.mkdir(mode=0o700)
    names = ("per_task_energy.csv", "per_file_summary.csv", "picks.csv", "report.md", "result.json")
    with tempfile.TemporaryDirectory(dir=target) as tmp:
        stage = Path(tmp) / "pending"
        write_all(run_dir, output_dir=stage, **options)
        sums = stage / "SHA256SUMS"
        with sums.open("w", encoding="ascii", newline="\n") as manifest:
            for name in names:
                digest = hashlib.sha256()
                with (stage / name).open("rb") as stream:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(chunk)
                manifest.write(f"{digest.hexdigest()}  {name}\n")
        receipt = hashlib.sha256(sums.read_bytes()).hexdigest()
        stage.rename(target / "results")
    return receipt


def write_all(run_dir, reference=None, budgets=None, rule=None, idle_mode=None, *, output_dir=None):
    res = A.analyze(run_dir, reference=reference, budgets=budgets or A.S.DEFAULT_BUDGETS_GB, rule=rule,
                    idle_mode=idle_mode)
    out = output_dir if output_dir is not None else os.path.join(run_dir, "results")
    os.makedirs(out, exist_ok=True)
    src, scope = res["session"].get("sampler", {}).get("source"), scope_of(res)
    with open(os.path.join(out, "per_task_energy.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(PER_TASK_COLS + PER_TASK_EXTRA)
        for tag, rows in res["per_task"].items():
            for (ds, tid), v in rows.items():
                w.writerow([tag, ds, tid, f"{v['j']:.6f}", int(v["solved"]), src, scope, res["rule"], res["idle_mode"]])
    with open(os.path.join(out, "per_file_summary.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(PER_FILE_COLS)
        for r in res["dataset_rows"]:
            w.writerow(["" if r.get(c) is None else r.get(c) for c in PER_FILE_COLS])
    with open(os.path.join(out, "picks.csv"), "w", newline="") as f:
        w = csv.writer(f)
        cols = ["budget_gb", "pick", "pick_solved", "pick_j_per_solve", "runner_up", "pick_only", "runner_only",
                "p_raw", "p_holm_all_pairs", "label", "pick_on_frontier"]
        w.writerow(cols)
        for r in res["picks"]:
            sp = res["summary"].get(r["pick"]) if r["pick"] else None
            w.writerow([r["budget_gb"], r["pick"] or "", sp["solves"] if sp else "",
                        f"{sp['jps']:.2f}" if sp and math.isfinite(sp["jps"]) else "", r["runner_up"] or "",
                        r["pick_only"] if r["pick_only"] is not None else "",
                        r["runner_only"] if r["runner_only"] is not None else "",
                        "" if r["p_raw"] is None else f"{r['p_raw']:.6f}",
                        "" if r["p_holm_all_pairs"] is None else f"{r['p_holm_all_pairs']:.6f}", r["label"],
                        "" if r["pick_on_frontier"] is None else int(r["pick_on_frontier"])])
    txt = text_report(res)
    with open(os.path.join(out, "report.md"), "w") as f:
        f.write("```\n" + txt + "\n```\n")
    slim = {k: v for k, v in res.items() if k not in ("per_task", "summary")}
    slim["summary"] = {f: {k: v for k, v in x.items() if k != "solved_set"} for f, x in res["summary"].items()}
    meta = {"per_task_energy_column_note": (
        "marginal_rail_j_count_rule keeps the paper dataset's column name; in this run it holds the marginal "
        f"energy from {src} ({res['session'].get('sampler', {}).get('scope')}) under the '{res['rule']}' rule "
        f"with {res['idle_mode']} idle. The energy_* and idle_rule columns say the same on every row."),
        "load_note": ("Model loading is untimed and not included in J/solve; load_s and load_j_marginal are "
                      "listed per file. The paper's published per-task energies include two cold loads per file."),
        "pick_rule": "most tasks solved among files whose listed size fits the budget; J/solve breaks ties"}
    with open(os.path.join(out, "result.json"), "w") as f:
        json.dump(json_safe(dict(slim, notes_text=meta)), f, indent=1, default=str, allow_nan=False)
    if output_dir is None:
        print(txt)
    return res
