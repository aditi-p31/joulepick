# JoulePick reference

Every option, rule and limit. New here? Start with the [front page](../README.md).

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.24956805.svg)](https://doi.org/10.5281/zenodo.24956805)

joulepick measures how much energy a local code model spends for each coding task it solves, on your own machine. It then tells you which model file to download for each disk-size budget.

**[Try JoulePick in your browser](https://huggingface.co/spaces/aditiPatodiya/joulepick)** · [Walkthrough](https://huggingface.co/spaces/aditiPatodiya/joulepick/blob/main/GUIDE.md) · [LLM evaluation toolkit](https://aditi-p31.github.io/llm-evaluation-toolkit/)

Open **Compare** to see why two files that finish one solve apart disagree on 39 tasks. The demo uses recorded MacBook Air M2 results. Keep your own measurements local with the [CSV comparison](#compare-two-files-from-a-saved-csv) below.

It runs Ollama models on a Mac with Apple Silicon or on Linux with an NVIDIA GPU (experimental). The default workflow checks first-pass answers by running EvalPlus tests. The idle power of the machine is taken out, so the energy counted is the energy the model adds.

The method comes from the paper "Choosing Quantized Code LLMs by File Size and Energy per Solved Task" (Patodiya, [arXiv:2611.17605](https://arxiv.org/abs/2611.17605)), which joulepick's messages call P1.

For gross energy across short phases or concurrent requests, [audit a saved meter log](windows.md) separately. The audit does not change benchmark reports, idle baselines or picks.

**Installed the package? Start with these commands.** They need no model, no Ollama and no source checkout, unlike the example on recorded data [below](#compare-two-files-from-a-saved-csv), which needs the source checkout:

```bash
joulepick p1-check                    # recomputes the paper's picks from the data in the package
joulepick run --mock --out mock-run   # the whole pipeline with a stand-in server and simulated energy
```

The second command [fetches the benchmark data](#install) once. To measure for real, see [Quick start](#quick-start).

## If you have an older version

Finish any run you started first, because a newer version does not continue it. Then run `pip install --upgrade joulepick`. The new version still reads finished folders.

Version 0.1.1 fixes cases in which a report of 0.1.0 can be wrong or can lack a warning. The [changelog](https://github.com/aditi-p31/joulepick/blob/main/CHANGELOG.md) lists each case with its condition. The [release notes](https://github.com/aditi-p31/joulepick/blob/main/docs/release-notes-0.1.1.md) say how to check a run folder made with 0.1.0.

## Compare two files from a saved CSV

From this source checkout with Python 3.9 or newer, try the paper's data. The command uses only the standard library and JoulePick's local source. No installation, model, scoring or upload is needed.

```sh
python3 -ISB examples/paired_csv.py src/joulepick/data/p1_per_task_energy.csv 3b_q4_K_M 7b_q2_K 542
```

The two files solve 366 and 363 tasks. The difference of three hides 48 tasks solved only by A and 45 only by B. B uses about 2.03 times as many joules per solve on this workload, including energy spent on failures.

### Export a saved run for review

Use version 0.1.1 or newer with a finished, immutable copy of a run graded on pass 1. For deferred scoring follow the [repeat workflow](https://github.com/aditi-p31/joulepick/blob/main/docs/repeats.md). Keep paths, exports and logs private. A normal in-place `report` can leave previous or partly replaced files after a failure. Earlier versions could also interpret brackets in a run name as a pattern and read a neighboring folder. Regenerate from the original logs.

From a trusted checkout, set `RUN` to the run folder. Set `ATTEMPT` to a new directory name in an existing private workspace outside the run and `RECEIPT` to a separate new private file path. Use unique names for every retry. In a POSIX shell run the following.

```sh
(
  umask 077
  set -C
  PYTHONPATH=src python3 -BS -m joulepick report "${RUN:?}" --fresh-output "${ATTEMPT:?}" >"${RECEIPT:?}"
)
```

Stop on any failure. A failed command can leave an empty receipt. Keep the receipt from the successful invocation in a trusted location separate from the export. If a teammate runs the comparison, give them the receipt through a trusted channel. A receipt supplied by the same untrusted source as the files cannot establish their origin.

Set `CONFIG_A` and `CONFIG_B` to the exact two config names and `TASKS` to the planned number of tasks per file. Keep all five exported files and `SHA256SUMS` together in the original layout. Run this check locally.

```sh
python3 -ISB examples/paired_csv.py "$ATTEMPT/results/per_task_energy.csv" \
  "$CONFIG_A" "$CONFIG_B" "$TASKS" --receipt "$RECEIPT"
```

Require exit 0 and a fresh JSON result with `receipt_checked` equal to `true`. The example checks the manifest against the saved receipt, verifies all five files and reads the verified CSV and JSON bytes. A missing or changed file stops the comparison with exit 2. The receipt cannot tell you whether the operator selected the intended run, or whether its inputs changed during analysis.

**Exported means the files are complete.** Read `report.md` for exclusions and invalid results. A completed export can still withhold a pick. The example checks paired task IDs, unique rows, binary grades, positive energy totals and the reported meter settings, task counts, solve counts and completed passes. It stops on scoring gaps and file warnings. Zero solves gives a null cost per solve.

For a legacy comparison without a trusted receipt, replace `--receipt "$RECEIPT"` with `--result "$ATTEMPT/results/result.json"`. This checks report aggregates only. For example, replacing the same task ID in both configs could preserve every count. Use a fresh receipt for a handoff.

For every budget listing these two configs as pick and runner-up, the example also checks how many tasks each solved alone. It uses the report's roles even if the command lists the configs in reverse. `paired_counts_checked` is false for CSV alone, older reports without picks, or pairs never compared in a budget. In those cases the exclusive counts come from the CSV alone. Matching aggregates cannot prove the files belong together or recover individual passes.

**The CSV can encode a missing grade or a scorer error as a failed task.** If you have only a nine-column CSV, use `--csv-only` in place of the receipt or report option to describe the recorded values. This mode and the five-column study example report `score_coverage` as `unknown_csv_only`. Exit 0 means the descriptive comparison ran. Exit 2 means the pair could not be read or validated. Keep inputs and shell history private. Output omits identifiers but small totals can be sensitive.

### Find the lost task privately

Equal totals can hide a loss on a required task. Suppose both files solve three of four support cases. B uses 20 simulated joules per solve and A uses 33.33. If B gains delivery but loses locked accounts, a requirement to solve locked accounts rules B out.

Keep the files unchanged. Rerun the example in a private terminal with `--locations` **after** `--receipt PATH`. The CSV alone cannot establish scoring coverage.

~~~sh
python3 -ISB examples/paired_csv.py "$ATTEMPT/results/per_task_energy.csv" \
  "$CONFIG_A" "$CONFIG_B" "$TASKS" --receipt "$RECEIPT" --locations
~~~

In `private_csv_lines`, each pair gives the original CSV line for A and then B. The header is line 1. For example, `"only_a_solved": [[3, 7]]` means that A solved the task on line 3 and B missed that same task on line 7. Read both rows, match the dataset and task ID to your planned list and inspect the original verdicts. Check `only_b_solved` for gains. Keep these positions out of shared logs. Check tasks missed by both separately. These are first-pass grades. A change in a later pass requires the repeat workflow.

### Check the measurement source

Use the original nine-column CSV and report together. Check `session.sampler.source` against `energy_source`, both JSON kind fields against the second column below, and CSV `energy_scope` against the third.

| Source | `kind` and `session.sampler.kind` | CSV scope |
|---|---|---|
| `macmon` | `power` | Normally `rails`. For another analysis scope, match `gpu_mem`, `gpu` or `system` exactly. |
| `nvml` | `counter` | `gpu_board` |
| `mock` | `power` | `simulated` |
| `mockctr` | `counter` | `simulated` |

For example, an NVML report can have top-level `scope` set to the analysis default `rails`. Its actual CSV rows end in `nvml,gpu_board,dt,pooled` when the selected rule is `dt` and idle mode is `pooled`. `session.sampler.scope` is descriptive text. GPU board energy excludes host CPU energy. Preserve the recorded rule and idle mode. Do not edit fields to make files agree.

With `nvml` or `mockctr`, idle subtraction can leave a task below zero. The comparison reports these counts in `below_idle_tasks` and keeps the signed values in the sum. For example, −1 J and 21 J give 20 J across two tasks. Review the idle estimate if many tasks fall below it. Each file still needs a positive energy total. Power-sampled and study rows require nonnegative values.

JoulePick 0.1.0 can write `mock` with kind `counter` in a simulated counter run. The pair reader stops on that conflict. Keep the old logs and use a new output directory for a new simulation with a corrected build. Never present simulated results as hardware measurements.

Review duplicate verdicts, contradictory dataset labels and grades outside measured tasks. For duplicate grades the report displays the last row for historical consistency. Resolve the underlying records before relying on those totals. A CSV and an old report cannot recover discarded verdicts.

The report also checks whether each file completed its planned passes with the same measured tasks. Before comparing files it also requires matching dataset and task IDs across files. A partial repeat can reverse a ranking. The report leaves out unusable passes and flags affected budgets. It excludes a file if pass 1 is unusable. Check `files.<tag>.passes_complete` in `result.json` and the `complete` column in `per_file_summary.csv`. The latter also requires reliable pass 1 grades. Neither establishes repeat correctness. Use the repeat workflow below to check answers across passes. Historical runs without a repeat count or setup IDs cannot establish that all planned measurements came from the same setup.

After an interrupted run, inspect any **malformed grading lines** warning. A resume can append a new verdict after an incomplete line. Even with all task counts present, that earlier line can hide conflicting evidence. The report ignores unreadable rows when calculating totals and withholds valid labels for affected budgets. Keep the original logs and verify the grades against a trusted copy before deciding. A complete final verdict without a trailing newline remains readable.

The Holm adjustment uses every pair of files in the analysis, including files larger than the current budget. Doubtful grades in any of them withhold the adjusted value, evidence label and energy advice for comparisons with a runner-up. The raw pair statistic and rankings remain for diagnosis. A budget with only one eligible file still uses its own eligibility checks. The paired CSV example only describes the selected two files. Matching their counts cannot validate the whole comparison.

### Keep CI logs private

The fresh export prints a receipt on success. On failure, diagnostics can contain a run path, model names or the requested reference. An ordinary in-place report can also print session warnings. Use a trusted runner, disable command echo before setting private variables and exclude the workspace from automatic artifact collection. Command arguments can still be visible to other users of the host.

For a local two-file check, set `RUN`, `CONFIG_A`, `CONFIG_B` and `TASKS` as above. Set `PRIVATE_JOB` to a **new absolute directory name** under a private parent outside the run. From this checkout use a POSIX shell.

~~~sh
(
  set +x
  umask 077
  case "${PRIVATE_JOB-}" in /*) ;; *) exit 2 ;; esac
  mkdir "$PRIVATE_JOB" || exit 2
  exec >"$PRIVATE_JOB/checks.log" 2>"$PRIVATE_JOB/diagnostics.log"
  out="$PRIVATE_JOB/export"
  PYTHONPATH=src python3 -BS -m joulepick report "${RUN:?}" --fresh-output "$out" \
    >"$PRIVATE_JOB/receipt.json" || exit 2
  python3 -ISB examples/paired_csv.py "$out/results/per_task_energy.csv" \
    "${CONFIG_A:?}" "${CONFIG_B:?}" "${TASKS:?}" --receipt "$PRIVATE_JOB/receipt.json" \
    >"$PRIVATE_JOB/pair.json" || exit 2
) 2>/dev/null
~~~

The job emits no report to the shared log. Hold on any nonzero exit. Review `diagnostics.log` and `checks.log` privately. If setup failed before logging, check that the parent is writable and the job name unused. Retry in a new directory. Never infer success from the presence of a receipt or a file.

Exit 0 means the selected pair was checked. Read `export/results/report.md` privately for warnings and exclusions across all models. The task CSV includes model names and task IDs. The JSON can include paths, server addresses, digests and machine details. For an approved summary, review only the necessary totals in `pair.json` and preserve the simulated meter, grading and scope caveats. Even aggregate numbers can identify small workloads.

## Try the repeat comparison offline

Version 0.1.0 supports `joulepick p1-check`. The repeat commands require version 0.1.1 or newer. To check a saved run without installing dependencies, run the following from the trusted checkout in a POSIX shell. The first line should print `joulepick 0.3.0`.

```sh
PYTHONPATH=src python3 -BS -m joulepick --version
PYTHONPATH=src python3 -BS -m joulepick repeat-check /path/to/run
```

To use the CLI from the checkout, install it in a fresh virtual environment with `python3 -m pip install .`. The example scripts stay in the source tree. The regular install instructions below select the published package.

Run `python3 examples/repeat_demo.py` from this checkout with Python 3.9+. Two synthetic files swap places on a second pass. See which tasks changed, total joules per successful attempt, and why the tool withholds a recommendation. This example uses only the standard library and precomputed outcomes.

Before scoring, run `joulepick repeat-check RUN_DIR` to count distinct answers and see whether the measurements rule out a recommendation. Use `repeat-report --require-recommendation` in a job that needs an actionable result at every requested size. The [repeat guide](https://github.com/aditi-p31/joulepick/blob/main/docs/repeats.md) explains the exit codes and how to measure with `--defer-scoring` to keep generated code execution off the measurement machine.

### Which output can a job use?

| Output | Meaning |
|---|---|
| `picks.csv` or `result.json` from `report` | `pick` is first by the historical rule. It can name a file with zero solves and an empty `not_valid_because` list. Parse CSV `pick_solved` as a count. The string `"0"` is nonempty. |
| Paired CSV example | Exit 0 means a descriptive comparison ran. Check the numeric solve counts and missing costs. A pair can pass these checks with zero solves. |
| `repeat-report` | Use the [private job](https://github.com/aditi-p31/joulepick/blob/main/docs/repeats-reference.md#run-a-private-review-job) with complete measurements and trusted verdicts. Require success for every requested budget and read `recommendation`. Never substitute a pick or `observed_leader` for a null result. |

If you have only historical exports, keep the comparison descriptive. A significant lead on pass 1 can reverse on a later pass.

## Use your own tasks

`joulepick own-tasks` measures energy per solved task on tasks you bring: a JSONL file with an id and a prompt per line, and a built-in or own check that decides whether one answer is right. It needs version 0.2.0 or newer. It ran twice with real models and a real meter (2026-12-22), on a machine that was not quiet, so no energy figure from these runs is stated. See [the guide](https://github.com/aditi-p31/joulepick/blob/main/docs/own-tasks.md).

## Why count energy per solved task

A developer running a code assistant on a laptop downloads one model file, and local inference moves the energy of every request onto that machine. A developer pays for working code, so the cost is counted per solved task. A file that is cheap per token can still be expensive per solved task if it gets many tasks wrong.

## What you get

For each model file:

- tasks solved, out of the tasks run;
- joules per solved task: the energy of all tasks, above idle, divided by the number solved;
- the ratio of its joules per solved task to a reference file you choose, with a 95% interval;
- whether it sits on the frontier, meaning no other file solves more tasks for less energy per solve.

For each size budget (by default 0.5, 1, 2, 4 and 8 GB, as `ollama list` shows file sizes):

- the pick: the file that solves the most tasks among the files that fit. Energy per solved task only breaks ties, so a file is never picked for saving energy at the cost of solved tasks;
- the runner-up and an exact McNemar test between the two, with the p value before and after a Holm correction over all pairs of files;
- a label. "Significant lead" means the pick still beats the runner-up after the correction. "Lead unresolved" does not mean the two files are equal; when a cheaper file that fits cannot be told apart on solves, the report names it and says how much energy it saves.

It also writes CSV files with the same columns as the paper's public dataset, so your numbers line up with the paper's.

### Check a hard disk or memory limit

Use `--budgets 5.9,6.4` for two **listed file sizes** in decimal GB. The paper's rule uses the rounded size shown by `ollama list`. A ranking cannot establish deployment fit. Check the byte columns in the standard report or look under `files` in `result.json`.

| Check | What to compare |
|---|---|
| Storage | Compare `size_bytes` with available disk bytes. Allow space for other files and runtime data. |
| Memory | `size_loaded` is Ollama's snapshot after loading the model on pass 1. Check peak RAM and GPU memory separately at your intended context length and concurrency. A missing count leaves fit unknown. |
| Quality | Include the energy of failed attempts. If the first file solves zero tasks, withhold the decision even if it is the only listed file within budget. The report keeps the name for diagnosis. |

For example, 6 GiB is 6,442,450,944 bytes. A file of 6,449,000,000 bytes lists as 6.4 GB and qualifies at `--budgets 6.4`. It exceeds 6 GiB of disk space by 6,549,056 bytes. A 7 GiB loaded snapshot would independently exceed a 6 GiB memory allowance by 1 GiB. Even a snapshot exactly at the limit leaves no headroom.

Use a single list of distinct positive finite numbers. Earlier releases can silently use defaults for an empty string or accept an unintended list. Compare exact `budget_gb` values in `picks.csv` with your requested limits. Older text reports can display distinct budgets identically. The paired CSV example checks task outcomes and energy, with no capacity check.

## Install

You need macOS or Linux, Python 3.9 or newer and [Ollama](https://ollama.com). JoulePick does not run on Windows. Ollama must run on the computer you measure, because the meter reads this computer only.

```bash
pip install joulepick
```

On a Mac, also install [macmon](https://github.com/vladkens/macmon), which reads Apple's power estimates without sudo:

```bash
brew install macmon
```

On Linux with an NVIDIA GPU (Volta or newer; experimental, see Known issues), install the NVML extra:

```bash
pip install "joulepick[nvidia]"
```

joulepick installs EvalPlus 0.3.1, the version the paper used.

**The first `joulepick doctor`, `run` or `run --mock` needs the network once.** EvalPlus then downloads its HumanEval+ and MBPP+ task files from the releases of `github.com/evalplus/humanevalplus_release` and `github.com/evalplus/mbppplus_release`, runs the reference solutions once to get the expected outputs, and keeps all of it in its cache folder: `~/Library/Caches/evalplus` on a Mac, `~/.cache/evalplus` (or `$XDG_CACHE_HOME/evalplus`) on Linux. Later runs read this folder and download nothing. For a machine without network, copy the folder from another one. This was read in the source of EvalPlus 0.3.1. On one Mac the folder takes about 1 GB.

## Quick start

joulepick does not download models unless you pass `--pull`. Pull the files you want to compare first:

```bash
ollama pull qwen2.5-coder:1.5b-instruct-q4_K_M
ollama pull qwen2.5-coder:3b-instruct-q4_K_M
```

Check the machine:

```bash
joulepick doctor
```

Run the quick suite (50 tasks per file, a screening run):

```bash
joulepick run qwen2.5-coder:1.5b-instruct-q4_K_M qwen2.5-coder:3b-instruct-q4_K_M
```

Run the full suite (all 542 tasks of HumanEval+ and MBPP+, as in the paper). On a laptop this takes from under an hour for a small file to several hours for a 7B file:

```bash
joulepick run --suite full --out my-run qwen2.5-coder:1.5b-instruct-q4_K_M qwen2.5-coder:3b-instruct-q4_K_M
```

A run can be stopped and started again with the same command and the same JoulePick version. Files already finished are skipped, and a file that was pulled again since it was measured is measured again. If a run stops on an error, the files finished so far are still scored and reported.

To try the whole pipeline without a model or a power meter, use the mock mode. It uses a stand-in server and simulated power, and the scoring is real:

```bash
joulepick run --mock --out mock-run
```

## Example output

This is an example run, not a result of the paper: the quick suite (50 tasks, one pass) on two small files, on a MacBook Air M2 in December 2026. It shows the report of version 0.1.0. Version 0.1.1 adds the columns "file bytes" and "loaded bytes" and changes some of the lines around the tables. Fifty tasks are a screening run, and the notes at the end show the kind of thing joulepick flags (here the 1.5B file slowed down during the run; its power log shows the GPU clock falling from about 1,400 to about 500 MHz).

```
$ joulepick run qwen2.5-coder:0.5b-instruct-q4_K_M qwen2.5-coder:1.5b-instruct-q4_K_M   (other options left out)
...
joulepick: energy per solved task

Energy: macmon (CPU + GPU + memory rails (IOReport estimates)), idle baseline 0.32 W subtracted (one baseline for all files, as in the paper), rule dt
Tasks: quick suite, 50 tasks (humaneval, mbpp); solved = EvalPlus base and plus tests pass
Screening run on 50 tasks: treat the picks as provisional and confirm the top files with --suite full.

file                                listed GB  solved  pass %  J/solve  vs qwen2.5-coder:0.5b-instruct-q4_K_M        95% CI  frontier
----------------------------------  ---------  ------  ------  -------  -------------------------------------  ------------  --------
qwen2.5-coder:0.5b-instruct-q4_K_M      0.397   20/50    40.0     48.8                                   1.00             -       yes
qwen2.5-coder:1.5b-instruct-q4_K_M      0.986   31/50    62.0     58.3                                   1.20  0.86 to 1.53       yes

Pick per listed-size budget. The pick is the file that solves the most tasks among the files
that fit; energy per solved task only breaks ties.

budget                                pick  solved  J/solve                           runner-up  McNemar p  Holm p             evidence
------  ----------------------------------  ------  -------  ----------------------------------  ---------  ------  -------------------
0.5 GB  qwen2.5-coder:0.5b-instruct-q4_K_M      20     48.8                                   -          -       -  only file that fits
1 GB    qwen2.5-coder:1.5b-instruct-q4_K_M      31     58.3  qwen2.5-coder:0.5b-instruct-q4_K_M     <0.001  <0.001     significant lead
2 GB    qwen2.5-coder:1.5b-instruct-q4_K_M      31     58.3  qwen2.5-coder:0.5b-instruct-q4_K_M     <0.001  <0.001     significant lead
4 GB    qwen2.5-coder:1.5b-instruct-q4_K_M      31     58.3  qwen2.5-coder:0.5b-instruct-q4_K_M     <0.001  <0.001     significant lead
8 GB    qwen2.5-coder:1.5b-instruct-q4_K_M      31     58.3  qwen2.5-coder:0.5b-instruct-q4_K_M     <0.001  <0.001     significant lead
With --idle block instead: picks unchanged; ratios move by up to 1.5%; frontier unchanged.

How to read this:
- McNemar p: exact test of the pick against the runner-up on the tasks only one of them solved.
  Holm p: the same test corrected over all pairs of files. "Significant lead" needs Holm p below 0.05.
- A lead can be significant only if the pick solves at least 6 tasks the runner-up does not, with none the other way; mixed counts need more, and more files can need more.
- "Lead unresolved" does not mean the two files are equal. "Not valid: see flags" means a flag below affects the pick or the runner-up.
- 95% CI: bootstrap over tasks for the ratio to the reference file.
- Model loading is not timed and not in J/solve (the paper's published numbers include two cold loads per file). Load time and energy: qwen2.5-coder:0.5b-instruct-q4_K_M 1.7 s, 6.0 J; qwen2.5-coder:1.5b-instruct-q4_K_M 2.5 s, 6.1 J.
- Ratios compare files measured on this machine in this run. Absolute joules depend on the machine.
- macmon reads Apple's IOReport estimates, not wall power; display, SSD and power-supply losses are outside the measured rails.

Notes:
  - idle power varied from 0.21 to 0.34 W across files
  - qwen2.5-coder:0.5b-instruct-q4_K_M: pass 1: noisy idle window (IQR 50% of the median); was something else running?
  - qwen2.5-coder:1.5b-instruct-q4_K_M: mbpp: median decode speed went from 45.2 tokens/s in the first third of tasks to 24.3 in the last third; energy per task can change with it
  - qwen2.5-coder:1.5b-instruct-q4_K_M: pass 1: noisy idle window (IQR 179% of the median); was something else running?
```

## How it measures

1. **Same request as the paper.** Each task goes to Ollama with the paper's prompt, greedy decoding (temperature 0, seed 42), up to 768 output tokens and a 2048-token context.
2. **Idle baseline.** Before each file, joulepick unloads all models, waits, and records the machine's power at rest. By default the median over all these idle windows is the baseline, as in the paper. The report also says whether any pick would change with each file's own idle baseline.
3. **Warm load.** The model is then loaded with the same context length the tasks use, outside the timed windows. Load time and energy are listed separately and not counted in energy per solved task. The paper's published numbers include two cold loads per file, spread over 542 tasks; on a 50-task run that cost would weigh on large files.
4. **Energy per task.** Power is sampled during each task. On a Mac it reads the CPU, GPU and memory power rails through macmon, every 200 ms. On NVIDIA it reads the energy counter of every GPU board every 100 ms. The idle baseline is subtracted.
5. **Correctness.** By default, after all files have run, each first-pass answer is cleaned with EvalPlus's sanitizer and run against the base and plus tests, one task at a time. A task counts as solved only if both test sets pass.
6. **Choice.** Picks, tests and the frontier follow the paper's rules.

Every task needs a finite positive end time and duration. Missing or duplicate timing fields, intervals that collapse to zero, tasks outside the measurement period and tasks entirely outside the meter log invalidate that pass. A damaged first pass excludes the file. If a later pass fails, the report uses only valid passes and marks affected picks as unreliable. Check the flags before comparing files, even when aggregate sample coverage is high.

A task lasting at least one requested sampling interval should have a power reading. If it has none, JoulePick flags the file. Even 96% overall coverage can hide this gap. The report still counts 0 J for that task and may name a file for diagnosis. Check the label before using a pick. Shorter tasks can fall between regular readings, so use longer tasks when possible. Cumulative counters use separate coverage checks.

joulepick checks its own measurements. Before measuring, it reads the energy source for a few seconds and stops if the samples are missing, read zero, or come in a format it cannot read. A file whose energy log is empty, reads zero, or does not cover its tasks is left out of the picks and the report says why; so is a file named in the command that has not finished yet. On NVIDIA, a model that does not fully fit in GPU memory stops the run right after it loads, because the board counter cannot see the part that runs on the CPU. A pick or runner-up with a problem that may bias its numbers (a model reload inside a task, a retried request, a gap in the power log, an answer that could not be scored) gets the label "not valid: see flags". So does a budget where a file that fits was left out, since that file might have been the pick.

Before any measurement, joulepick scores the reference solutions of the selected tasks. If the scorer fails them, it stops. This catches a silent problem on macOS: EvalPlus 0.3.1 asks for a memory limit that macOS refuses, and then every task is scored as failed with no error. joulepick sets `EVALPLUS_MAX_MEMORY_BYTES=-1` on macOS to avoid it.

## Good measurement habits

- Plug in the charger. On a Mac on battery, joulepick stops unless you pass `--allow-battery`.
- Close other apps and keep the machine idle during the run.
- Compare files measured on the same machine in the same run, as ratios.
- Use the quick suite to look around, and the full suite before you trust a pick. On 50 tasks most leads come out "unresolved" unless one file is clearly stronger, as in the example above: a lead can only be significant when the pick solves at least 6 tasks the runner-up does not, with none the other way.
- For the full suite, add `--repeats 2`. The second pass runs the files in reverse order, which balances heat and order effects, and the historical report uses first-pass solves with mean energy. Use [the repeat workflow](https://github.com/aditi-p31/joulepick/blob/main/docs/repeats.md) to check whether correctness changed across passes.

## What the paper found

On a fanless MacBook Air M2, the paper ran 24 GGUF files of Qwen2.5-Coder at four sizes (0.5B, 1.5B, 3B, 7B) through Ollama and priced each file in energy per solved task on 542 EvalPlus tasks.

- At 1 and 2 GB (listed file size) the guide picks the q4_K_M files of the 1.5B and 3B models.
- A common rule says a larger model at lower precision tends to beat a smaller one at higher precision. At 3 GB as listed, that rule picks 7B-q2_K, the only measured 7B file that fits, and there it does not pay.
- 7B-q2_K brings no significant gain in solves over 3B-q4_K_M: 363 tasks against 366. The 90% confidence interval limits any 3B-q4_K_M deficit to 2.4 points.
- 7B-q2_K needs 2.03 times the energy per solved task on the CPU, GPU and memory rails, or 1.66 to 1.81 times on whole-system power.

Energy comes from Apple's IOReport estimates read by macmon, with no external power meter, and files are compared on one machine as ratios. The study covers one code family, one runtime, one fanless machine and Python tasks.

## Check it against the paper

```bash
joulepick p1-check
```

This recomputes the paper's picks, runners-up, test results and headline energy ratio from the paper's public per-task data, which ships with joulepick. With the paper's raw power logs (the `results/` folder of the [Zenodo package](https://doi.org/10.5281/zenodo.24016482)) it also recomputes all 13,008 per-task energies from the logs:

```bash
joulepick p1-check --logs path/to/results
```

Keep the original sample order within each power log. The raw check rejects duplicate timestamps,
even across split logs for one run, and refuses malformed task records. File names need not sort by time.

Use `joulepick p1-check --json` to check the published files and print their summaries, sizes and
five budget comparisons in one [offline JSON file](../examples/published/README.md).
This mode uses only the bundled inputs. It cannot be combined with `--logs`.
The published budget limits are decimal GB of listed file size. Measure memory use separately.

## Output files

A run folder holds `session.json` (machine, versions, settings), one folder per model file under `blocks/` with the raw answers, timings, power log and test results, and `results/` with:

- `per_task_energy.csv`: one row per file and task, with the paper dataset's columns;
- `per_file_summary.csv`: one row per file and benchmark, with the paper dataset's columns;
- `picks.csv`: the pick per budget with the test results;
- `report.md` and `result.json`.

The energy column keeps the paper's name, `marginal_rail_j_count_rule`, so files can be compared directly. Four columns after the paper's five (`energy_source`, `energy_scope`, `energy_rule`, `idle_rule`) say on every row what that column holds, and `result.json` records the same.

`joulepick report RUN_FOLDER` recomputes the results with other options, for example `--reference`, `--budgets` or `--idle block`.

## Share an observation

[Report a comparison or a problem](https://github.com/aditi-p31/joulepick/issues/new?template=comparison.md). Say whether you used recorded, simulated or measured results. Include what changed or why the comparison was inconclusive. Public issues are optional. Keep private measurements, paths, logs and task data local.

## Known issues

- **HumanEval/32 cannot be solved under EvalPlus 0.3.1.** Its special check skips the line that records a passed input, so every answer fails, including the reference solution. The paper used the same version and has the same result for all 24 files. The full suite keeps the task, as the paper did, and says so in the output; every file loses it equally. The quick suite leaves it out.
- **NVIDIA support is experimental.** So far it has been tested only with a simulated energy counter; it has had no run on a real NVIDIA machine yet. The GPU board counter also leaves out the CPU and RAM.
- **EvalPlus runs the model's code on your machine.** It limits some system calls but is not a sandbox. If that worries you, run joulepick inside a virtual machine or a container.
- **Energy readings are estimates.** On a Mac they come from Apple's IOReport model, and on NVIDIA from the board's counter, which leaves out the CPU. Treat absolute joules as rough and ratios between files on the same machine as the useful number.

## Related work

The idea of dividing energy by correct answers is not new, and joulepick builds on it:

- Intelligence per Watt (Saad-Falcon et al., [arXiv:2511.07885](https://arxiv.org/abs/2511.07885), [code](https://github.com/HazyResearch/intelligence-per-watt)) reports accuracy per joule for local models, on Apple Silicon and NVIDIA, through Ollama and other runtimes.
- Energy_Label ([code](https://github.com/NCHWU/Energy_Label)), a TU Delft course project, reports energy per correct answer for Ollama models on NVIDIA.
- A TU Delft course study ([Group 7](https://luiscruz.github.io/course_sustainableSE/2026/p1_measuring_software/g7_llm_quantization.html)) measured joules per correct MBPP+ solution for quantized models on an M1 Pro.
- Al Mamun et al. ([arXiv:2604.02776](https://arxiv.org/abs/2604.02776)) report carbon per correct answer on HumanEval+ and MBPP+, and Yang and Armour ([arXiv:2610.14389](https://arxiv.org/abs/2610.14389)) report energy per correct answer across many checkpoints and platforms.

What joulepick adds is the choice of a file at a size budget, with a paired test against the runner-up, energy above idle on both Apple Silicon and NVIDIA, EvalPlus base and plus tests on all 542 tasks, and output that matches the paper's public dataset.

## Cite

If you use joulepick or its method, please cite the paper:

```bibtex
@misc{patodiya2026choosing,
  author = {Patodiya, Aditi},
  title  = {Choosing Quantized Code {LLMs} by File Size and Energy per Solved Task},
  year   = {2026},
  eprint = {2611.17605},
  archivePrefix = {arXiv},
  primaryClass = {cs.SE},
  doi    = {10.48550/arXiv.2611.17605}
}
```

To cite the software itself, for example the tool you measured with:

```bibtex
@software{patodiya2026joulepick,
  author    = {Patodiya, Aditi},
  title     = {joulepick: energy per solved coding task for local model files},
  year      = {2026},
  publisher = {Zenodo},
  doi       = {10.5281/zenodo.24956805}
}
```

This DOI covers all versions and resolves to the newest one. For 0.3.0, cite the [versioned source](https://github.com/aditi-p31/joulepick/tree/v0.3.0). Version 0.1.1 is [10.5281/zenodo.25516402](https://doi.org/10.5281/zenodo.25516402) and version 0.1.0 is [10.5281/zenodo.24956806](https://doi.org/10.5281/zenodo.24956806).

The paper's data: [Zenodo package](https://doi.org/10.5281/zenodo.24016482) (power logs and analysis script) and the [Hugging Face dataset](https://huggingface.co/datasets/aditiPatodiya/code-llm-gguf-energy-per-solve) (per-task results). `CITATION.cff` has the same information for GitHub's "Cite this repository" button.

## Licence

The code is MIT. The bundled per-task data from the paper (`src/joulepick/data/p1_per_task_energy.csv`) is CC BY 4.0.
