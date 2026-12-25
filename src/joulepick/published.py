"""Export the 24 published files and five budget comparisons as one offline JSON object."""
import hashlib
import itertools
from pathlib import Path

from . import p1check, select


SOURCE = ("https://github.com/aditi-p31/joulepick/tree/"
          "5ec9f2ddb9774c25a4502375e8cc2dc82782a264/src/joulepick/data")
SHA256 = {
    "p1_per_task_energy.csv": "cbbfa010e6dcda9a4d872c7650662738ab9fb49a54f07eabd913fc9c8187719c",
    "p1_listed_gb.json": "c011637f0bf54fa7bcb597d3b3727b8ba79e7f73f7298a79abf5c855cfb5d0ed",
    "p1_expected.json": "7b1f0de0b9bbaff6aaa76e27269dde29637d8916a7507aaf12ea87b62ff21d0a",
}


def published_results():
    # A changed panel must not inherit the paper's identity or evidence labels.
    for name, digest in SHA256.items():
        data = (Path(p1check.DATA) / name).read_bytes().replace(b"\r\n", b"\n")
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"Unexpected input for the published guide: {name}")
    if not p1check.level1(verbose=False)[0]:
        raise ValueError("The bundled results did not reproduce the paper")

    panel, sizes, paper = p1check.load_bundled()
    summary = select.summarize(panel)
    files = []
    for name in sorted(summary, key=lambda key: (sizes[key], key)):
        row = summary[name]
        files.append({
            "config": name, "listed_gb": sizes[name], "tasks": row["n"], "solved": row["solves"],
            "marginal_rail_j": round(row["energy_j"], 6),
            "j_per_attempt": round(row["energy_j"] / row["n"], 4),
            "j_per_solved": round(row["jps"], 4),
        })

    # Table II compares each pick with its runner-up after correction over every file pair.
    pairs = []
    for a, b in itertools.combinations(sorted(summary), 2):
        left, right = summary[a]["solved_set"], summary[b]["solved_set"]
        pairs.append(((a, b), select.mcnemar_p(len(left - right), len(right - left))))
    adjusted = select.holm(pairs)
    budgets = []
    for row in select.picks(summary, sizes, paper["budgets_gb"]):
        a, b = row["pick"], row["runner_up"]
        p = adjusted[tuple(sorted((a, b)))]
        budgets.append({
            "budget_gb": row["budget_gb"], "pick": a, "runner_up": b,
            "p_raw": float(f"{row['p_raw']:.8g}"), "p_holm": float(f"{p:.8g}"),
            "solve_lead": "significant" if p < 0.05 else "unresolved",
        })

    return {
        "schema": "joulepick.published.v1",
        "source": {
            "author": "Aditi Patodiya",
            "title": "Choosing Quantized Code LLMs by File Size and Energy per Solved Task",
            "paper": "https://arxiv.org/abs/2611.17605v1",
            "dataset": "https://huggingface.co/datasets/aditiPatodiya/code-llm-gguf-energy-per-solve",
            "inputs": SOURCE, "sha256_lf": SHA256,
            "data_license": "https://creativecommons.org/licenses/by/4.0/",
            "changes": "Summed per-task rows by file, joined listed sizes and recomputed budget comparisons.",
        },
        "scope": {
            "machine": "One MacBook Air M2, Ollama 0.32.6, Metal, Qwen2.5-Coder-Instruct",
            "tasks": "One answer per EvalPlus task (HumanEval+ and MBPP+). Main sessions only.",
            "energy": "Estimated CPU, GPU and memory rails above pooled idle, count rule. Includes failed attempts. Excludes whole-device overhead.",
            "size": "Ollama listed file size in decimal GB. RAM requirements differ.",
            "selection": "Most solves within budget, breaking ties by lower energy per solve.",
            "evidence": "Post hoc exact two-sided McNemar for solves against the runner-up. Holm over 276 pairs at 0.05. Unresolved does not establish equivalence. Energy differences are descriptive.",
        },
        "files": files, "budgets": budgets,
    }
