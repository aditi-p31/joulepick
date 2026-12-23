# Test models on your own tasks

A benchmark asks somebody else's questions. Give JoulePick a file with yours, and it tells you which model on your computer solves the most of them and how much energy each solved task costs.

## Try it without a model

You need version 0.2.0 or newer:

<!-- not run by the tests -->
```sh
pip install -U --no-deps joulepick
```

With `--no-deps` you skip EvalPlus, which only the benchmark commands need.

Write a few tasks and start a simulated run. It takes about 15 seconds:

```sh
cat > tasks.jsonl <<'EOF'
{"id": "sum", "prompt": "What is 17 + 25? Answer with the number only.", "reference": "42"}
{"id": "capital", "prompt": "What is the capital of France? Answer with one word.", "reference": "Paris"}
{"id": "month", "prompt": "Which month comes after March? Answer with one word.", "reference": "April"}
EOF
joulepick own-tasks --mock --tasks tasks.jsonl --match contains
```

You get a table like this one. The models and the numbers are made up:

| file | solved | J/solved |
|---|---|---|
| mock-coder:small-q4_K_M | 1/3 | 2.3 |
| mock-coder:medium-q4_K_M | 3/3 | 1.3 |
| mock-coder:large-q2_K | 3/3 | 2.8 |

Here the medium model wins: it solves every task and uses the least energy per solved task.

## Run it with your models

First put your own tasks in `tasks.jsonl`. The three above are too short to measure well. You also need [Ollama](https://ollama.com) with your models, and a power meter: `brew install macmon` on a Mac with Apple Silicon. NVIDIA GPUs on Linux are experimental.

<!-- not run by the tests -->
```sh
joulepick doctor --own-tasks
joulepick own-tasks --tasks tasks.jsonl --match contains \
  qwen2.5-coder:1.5b-instruct-q4_K_M qwen2.5-coder:0.5b-instruct-q4_K_M
```

## Say what a right answer is

| Use | A task is solved when |
|---|---|
| `--match contains` | the answer contains your `reference` |
| `--match exact` | the answer is your `reference` |
| `--match regex` | your `pattern` is found in the answer |
| `--match json` | the answer is the same JSON as your `reference` |
| `--check ./my_check.sh` | [your own script](own-tasks-reference.md#your-own-check-command) exits with 0 |

## Get a result you can trust

- **Use exact matching for a label.** With `contains`, even "not billing" can pass a check for "billing". To accept case or punctuation differences, give every task a whole-answer pattern and use `--match regex`.
- **Check the budget decision.** [Strict mode](own-tasks-reference.md#strict-budget-decisions) in version 0.3.0 or newer can withhold a pick when the energy comparison is inconclusive.
- **Use at least ten tasks.** With fewer, JoulePick cannot say if a difference in energy is real.
- **Ask for answers that take a few seconds.** One word is often too quick for the power meter.
- **Plug in your laptop** and close other programs.
- **Compare models only within one run.** This is not a benchmark score.
- **Does your check run code that a model wrote?** Then use a virtual machine or a container.

**More:** [all options and result files](own-tasks-reference.md) · [pick a model for a size limit](own-tasks-reference.md#choose-a-file-for-a-size-budget) · [use llama.cpp or another server](own-tasks-reference.md#another-local-server)
