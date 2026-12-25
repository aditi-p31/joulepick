# Published JoulePick measurements in a single file

[Open the offline guide](published_results.json) for all 24 Qwen2.5-Coder-Instruct files and the five budget comparisons in [Table II](https://arxiv.org/html/2611.17605v1). No model, server, GPU or account is needed. Each budget entry identifies a pick, a runner-up and how much statistical support the difference in solved tasks has. Look up each file by its `config` in `files`.

| Listed budget | Most solves within budget | Solved out of 542 | J per solve | Lead over runner-up |
| --- | --- | ---: | ---: | --- |
| 0.5 GB | `0.5b_q5_K_M` | 232 | 41.3 | Unresolved |
| 1 GB | `1.5b_q4_K_M` | 316 | 39.3 | Unresolved |
| 2 GB | `3b_q4_K_M` | 366 | 69.4 | Significant |
| 4 GB | `7b_q3_K_M` | 388 | 187.0 | Unresolved |
| 8 GB | `7b_q6_K` | 403 | 183.1 | Unresolved |

## Which number to use

Pick the file with most solves within the listed download budget, breaking ties by lower joules per solve. Ollama lists decimal GB. A file that fits the download limit may still require more RAM at runtime.

Each file ran once per task on one MacBook Air M2 under Ollama 0.32.6 on Metal. The 542 tasks are HumanEval+ and MBPP+. The main sessions use Apple's estimates for CPU, GPU and memory rail energy above pooled idle. Total marginal energy includes failed attempts. Divide by 542 for energy per attempt, or by the number solved for energy per solve. This is a historical comparison. Remeasure your workload and device before choosing a model.

The evidence label applies to the solve count for a pick versus its runner-up. It uses a two-sided exact McNemar test followed by Holm correction across 276 post hoc pairs at 0.05. An unresolved comparison cannot establish equivalence. The joules are point estimates. In particular, the 4 GB pair has an unadjusted p-value near 0.024 and an adjusted value of 1.

## Offline reproduction

Use the matching JoulePick source checkout from the project root. No model, server or meter is needed.

```sh
PYTHONPATH=src python3 -SB -m joulepick p1-check --json
PYTHONPATH=src python3 -SB -m unittest tests.test_published_results -v
```

With the matching package installed, run `joulepick p1-check --json`. The command checks the source
data and recomputes the results before printing a JSON object with schema `joulepick.published.v1`.
Use `files` for the per-file values and join `budgets[].pick` to `files[].config`. Preserve `source`
and `scope` when redistributing results. Energy refers to the measured rails above pooled idle,
including unsuccessful attempts. It is a different quantity from the gross energy shown by
[`joulepick windows`](../../docs/windows.md).

A mismatch produces an error without writing a partial JSON document. Use the separate
`joulepick p1-check --logs DIR` command for raw logs.

## Source and changes

Aditi Patodiya, [Choosing Quantized Code LLMs by File Size and Energy per Solved Task](https://arxiv.org/abs/2611.17605v1), 2026. [Original per-task data](https://huggingface.co/datasets/aditiPatodiya/code-llm-gguf-energy-per-solve) and [JoulePick v0.3.0 source files and notice](https://github.com/aditi-p31/joulepick/tree/5ec9f2ddb9774c25a4502375e8cc2dc82782a264/src/joulepick/data) under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). This derived JSON sums 13,008 per-task rows, joins Ollama's listed sizes, and recomputes the budget comparisons. The source measurements and original attribution are unchanged.
