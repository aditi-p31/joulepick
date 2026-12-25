# Changelog

Every version is on [PyPI](https://pypi.org/project/joulepick/#history).

## Unreleased

- [`joulepick windows`](docs/windows.md) estimates gross energy from interval averages, point samples and cumulative counters. It reports phase boundary uncertainty and withholds individual estimates for overlapping requests.
- `windows --min-whole-intervals N` suppresses estimates for phases with too few complete intervals while keeping the gross total separate.
- `joulepick p1-check --json` verifies and exports 24 model summaries, listed sizes and five budget comparisons in one [offline file](examples/published/README.md).
- A task lasting at least one requested power sampling interval now triggers a warning if it gets no reading. Unusable durations exclude a measurement from comparison.
- A damaged meter file now stops a rescore before it overwrites previous reports. Checked records reject duplicate fields. Missing macmon rails no longer count as zero. Explicit numeric zero remains valid.
- Saved benchmark runs and raw paper checks reject repeated or reversed power timestamps. The raw check also rejects damaged task records.
- Serial benchmark reports reject overlapping task windows beyond the rounding tolerance. [Older Mac logs](docs/repeats-reference.md) retain their narrow exception and warning. The paper's energy calculation is unchanged.

## 0.3.0

- `own-tasks` checks the model ID on every OpenAI-compatible reply, including warm-up. A fallback or an incomplete measurement can no longer silently produce a budget winner.
- Error text from a custom checker stays out of the terminal and reports. Inspect the private verdicts in `blocks/` for details.
- [`--strict-decision`](docs/own-tasks-reference.md#strict-budget-decisions) withholds ambiguous energy comparisons. Existing runs still show estimates by default.
- The main help and README now feature the workload simulation alongside the paper and coding benchmark.

## 0.2.0

### New

- **Test on your own tasks.** [`joulepick own-tasks`](docs/own-tasks.md) reads a file with your prompts and tells you which local model solves the most of them and how much energy each solved task costs. It works with Ollama and with a local server that has an OpenAI-compatible address, such as llama.cpp.
- `joulepick doctor --own-tasks` checks if your machine is ready for it.

### Changed

- `OLLAMA_HOST` is read as Ollama reads it. A server on another computer is refused, because the power meter reads this one.
- `run` checks the server, the models, the meter and the charger before it loads the benchmark. It makes no folder when EvalPlus is missing.
- `doctor` says if the computer is on battery or in Low Power Mode.
- On Linux each scored answer gets the full 4 GB of memory, whatever JoulePick itself uses.
- On Windows every command that measures stops with one clear line.

`run` does not continue a folder that 0.1.1 started. Finish it first. `report` still reads it.

## 0.1.1

Each defect below was reproduced on 0.1.0 with made-up input and checked again on 0.1.1. No model was run and no energy was measured for these checks. How often the conditions occur in real runs is not known.

### Fixed: wrong results

- A run folder whose path has brackets that work as a file name pattern, such as `run[2]`, could be read as another folder, such as `run2`. Without such a neighbour the report stopped with "no complete blocks". Brackets are now read literally.
- With the default pooled idle baseline, the joules per solved task and the ratios of undamaged files could be wrong when the energy log of another file in the run was damaged or changed after the run. The idle readings of that file still entered the baseline and could move it. `--idle block` was not affected. The baseline now uses only files with a usable energy log.
- `--budgets` accepted malformed lists without a message: empty entries, zero, negative numbers, `nan`, `inf` and repeated values. An empty value gave the default budgets. Two different `--budgets` options used the last one. All of these now stop with exit status 2.
- When all files lacked the same planned task, or had one task recorded twice in place of another, the report showed a normal full run. Such a pass is now left out, and the report stops if no usable file is left.
- When two files had run different tasks, they were compared as if the tasks were the same. The report now stops with a message.
- `p1-check --logs` could print "P1 CHECK PASS" when one task was missing from the logs and another was present twice. It now fails and names the tasks.
- `p1-check --logs` stopped with "no idle_baseline*.jsonl" when the path of the logs folder had such brackets. It now reads the folder.

### Fixed: missing or unclear labels in the report

- Two budgets that are equal when rounded to six significant digits had the same label in the printed report. The exact values are now printed.
- A file that solved no task was shown with a normal label, for example "only file that fits". The label is now "withheld (zero solves)".
- Grading records that contradict each other were not flagged: a repeated grade, a grade for another benchmark, a grade for a task that was not measured, or an error in only the second (plus) test set. The label is now "not valid: see flags".
- A damaged line in the grading log, left by an interrupted scoring step, was not reported. It is now flagged.
- A missing grade in a file above the budget did not affect the label, although the Holm correction uses all pairs of files. The Holm value is now withheld and the label is "not valid: see flags".
- When a planned pass of a file was not finished, the label was normal. The label is now "not valid: see flags".

### Fixed: while measuring

- An unfinished reply from the server (`"done": false`) was stored and scored as an answer. Such a reply is now refused.
- The end of a task's energy window was recorded after the answer was encoded and written, so a slow write moved the window. It is now recorded when the request ends. The size of the effect in a real run was not measured.
- In simulated runs only: `run --mock counter` recorded its meter as `mock`. It now records `mockctr`.

### Changed for users of 0.1.0

- `run` does not continue a folder that another version started. It stops with "resume with the original JoulePick version or choose a new --out folder". `report` still reads folders made by 0.1.0.
- The file table of the report has two more columns, "file bytes" and "loaded bytes". Some lines around the tables have new wording.
- More reports carry the label "not valid: see flags", and some that ran on 0.1.0 now stop with a message. The cases are listed above.
- In `per_file_summary.csv`, the column `complete` is now true only if every planned pass is usable and the pass 1 grades are reliable.
- A reply from Ollama must name the requested model, have an assistant message with a text field (it can be empty) and end with `done: true` and the reason `stop` or `length`. A refused reply is tried once more. A second refusal stops the run, and the finished files are kept.

### Added

- `repeat-check`: checks the measurements of a run with repeated passes and counts the distinct answers before scoring.
- `repeat-score`: scores the answers in an isolated Linux worker. It executes generated code.
- `repeat-report`: compares complete passes from the saved scores. With `--require-recommendation` it exits with status 1 if a requested budget has no recommendation.
- `run --defer-scoring`: measures without scoring. It needs `--repeats` of 2 or more.
- `report --fresh-output NEW_DIR`: writes the results to a new folder outside the run and prints a checksum receipt.
- In the repository and not in the installed package: `examples/paired_csv.py`, `examples/repeat_demo.py`, `examples/score.Dockerfile` and the [repeat guide](https://github.com/aditi-p31/joulepick/blob/main/docs/repeats.md).

## 0.1.0

First release.
