---
name: pick-efficient-local-model
description: "Find out which local LLM solves the most tasks for the least energy on this computer, with the JoulePick command line tool. Use when the user asks which local model or quantized build to download or keep, which model is best for a size or memory limit, how much energy or battery a local model needs, or how models compare on the user's own prompts and not on a public benchmark. Works with Ollama and with local OpenAI-compatible servers such as llama.cpp, on Macs with Apple Silicon and on Linux with an NVIDIA GPU. Not for hosted APIs, not for speed tests, and not for measuring the energy of a whole computer."
license: MIT
compatibility: "Needs Python 3.9 or newer, a shell, and macOS on Apple Silicon or Linux with an NVIDIA GPU. Does not run on Windows."
metadata:
  tool: joulepick
  homepage: https://github.com/aditi-p31/joulepick
---

# Pick a local model that solves the task and saves energy

JoulePick gives every model the same tasks, checks the answers and measures the energy. The result is energy per solved task. A model that is often wrong pays for its failed answers.

## 1. Look for the tool

```sh
joulepick --version
```

Version 0.2.0 or newer is right. If the command is missing or older, ask the user, then install it:

```sh
python3 -m pip install -U --no-deps joulepick
```

`--no-deps` leaves out EvalPlus. Only `joulepick run`, the coding benchmark, needs it. For that command install without `--no-deps`.

## 2. Pick the way

| The user wants | Do this |
|---|---|
| to compare models on their own prompts | `joulepick own-tasks`, steps 3 to 5 |
| to compare coding models, without prompts of their own | `joulepick run MODEL_A MODEL_B`, 50 coding tasks |
| an answer now, without a test | `joulepick p1-check`. It prints the pick for each download size from a published study of 24 Qwen2.5-Coder files on one MacBook Air |
| to see how it works | step 4 with `--mock`. No model, simulated numbers |

`joulepick run` runs code that the models wrote. Say so and ask first. A virtual machine or a container is safer.

## 3. Write the tasks

One JSON object per line in `tasks.jsonl`. Take real prompts of the user, at least ten:

```json
{"id": "refund", "prompt": "Classify this mail as billing, bug or other: I was charged twice.", "reference": "billing"}
```

Say what a right answer is:

| Option | A task is solved when |
|---|---|
| `--match contains` | the answer contains the `reference` |
| `--match exact` | the answer is the `reference` |
| `--match json` | the answer is the same JSON as the `reference` |
| `--match regex` | the `pattern` of the task is found in the answer |
| `--check COMMAND` | the user's own script, started with the file of the answer, exits with 0 |

Show the tasks to the user before you measure. The result is only as good as they are.

## 4. Try it, then measure

The trial takes about 15 seconds and finds mistakes in the file:

```sh
joulepick own-tasks --mock --tasks tasks.jsonl --match contains
```

Then see what is missing for a real run:

```sh
joulepick doctor --own-tasks
```

On a Mac it needs the free meter `macmon` (`brew install macmon`). Ask before you install it. Then measure:

```sh
joulepick own-tasks --tasks tasks.jsonl --match contains MODEL_A MODEL_B
```

- `ollama list` shows the names of the models. JoulePick downloads no model by itself.
- Plan about one minute of waiting per model, plus the time of the answers. Tell the user before a long run.
- Ask the user to plug in the laptop, close other programs and not use the computer. Do not run anything else in this time.
- Another local server: add `--api openai --base-url http://127.0.0.1:8080/v1`.
- For a size limit in GB: add `--budget-gb 4`.
- If a run stops, repeat the same command. It goes on where it was. For a new run give a new folder with `--out`.

## 5. Tell the user

Read the table and all notes below it. The columns are `solved` and `J/solved`.

1. Which model solves the most tasks, and which one needs the least energy per solved task. If they differ, show both and let the user choose.
2. If the notes say that a run cannot show a difference, say that too. With fewer than ten tasks this is always so.
3. The ratio between two models, for example "half the energy". The joules are estimates of this computer. Do not compare them with other computers, other tasks or a benchmark.
4. Lines with `SIMULATED` come from `--mock`. Never report them as a result.

Exit code 0 means that the run is done. Any other code means that there is no full result: give the printed reason.

The files in `results` hold no prompts and no answers unless `--include-text` is used. Other files in the run folder hold them. Do not share that folder without asking.

More: https://github.com/aditi-p31/joulepick/blob/main/docs/own-tasks.md
