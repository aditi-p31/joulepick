# joulepick

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.24956805.svg)](https://doi.org/10.5281/zenodo.24956805)

joulepick measures how much energy a local code model spends for each coding task it solves, on your own machine. It then tells you which model file to download for each disk-size budget.

It runs Ollama models on a Mac with Apple Silicon or on Linux with an NVIDIA GPU (experimental). The default workflow checks first-pass answers by running EvalPlus tests. The idle power of the machine is taken out, so the energy counted is the energy the model adds.

The method comes from the paper "Choosing Quantized Code LLMs by File Size and Energy per Solved Task" (Patodiya, [arXiv:2611.17605](https://arxiv.org/abs/2611.17605)), which joulepick's messages call P1.

## Try the repeat comparison offline

The repeat commands are available in this source preview. The published 0.1.0 package predates them. For the CLI, install this checkout in a fresh virtual environment with `python3 -m pip install .` and check `joulepick --version` for `0.1.1.dev1`. The offline example works directly from the source tree.

Run `python3 examples/repeat_demo.py` from this checkout with Python 3.9+. Two synthetic files swap places on a second pass. See which tasks changed, total joules per successful attempt, and why the tool withholds a recommendation. This example uses only the standard library and precomputed outcomes.

Before scoring, run `joulepick repeat-check RUN_DIR` to count distinct answers and see whether the measurements rule out a recommendation. Use `repeat-report --require-recommendation` in a job that needs an actionable result at every requested size. The [repeat guide](docs/repeats.md) explains the exit codes and how to measure with `--defer-scoring` to keep generated code execution off the measurement machine.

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

## Install

You need Python 3.9 or newer and [Ollama](https://ollama.com).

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

A run can be stopped and started again with the same command. Files already finished are skipped, and a file that was pulled again since it was measured is measured again. If a run stops on an error, the files finished so far are still scored and reported.

To try the whole pipeline without a model or a power meter, use the mock mode. It uses a stand-in server and simulated power, and the scoring is real:

```bash
joulepick run --mock --out mock-run
```

## Example output

This is an example run, not a result of the paper: the quick suite (50 tasks, one pass) on two small files, on a MacBook Air M2 in December 2026. It shows what the report looks like. Fifty tasks are a screening run, and the notes at the end show the kind of thing joulepick flags (here the 1.5B file slowed down during the run; its power log shows the GPU clock falling from about 1,400 to about 500 MHz).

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

joulepick checks its own measurements. Before measuring, it reads the energy source for a few seconds and stops if the samples are missing, read zero, or come in a format it cannot read. A file whose energy log is empty, reads zero, or does not cover its tasks is left out of the picks and the report says why; so is a file named in the command that has not finished yet. On NVIDIA, a model that does not fully fit in GPU memory stops the run right after it loads, because the board counter cannot see the part that runs on the CPU. A pick or runner-up with a problem that may bias its numbers (a model reload inside a task, a retried request, a gap in the power log, an answer that could not be scored) gets the label "not valid: see flags". So does a budget where a file that fits was left out, since that file might have been the pick.

Before any measurement, joulepick scores the reference solutions of the selected tasks. If the scorer fails them, it stops. This catches a silent problem on macOS: EvalPlus 0.3.1 asks for a memory limit that macOS refuses, and then every task is scored as failed with no error. joulepick sets `EVALPLUS_MAX_MEMORY_BYTES=-1` on macOS to avoid it.

## Good measurement habits

- Plug in the charger. On a Mac on battery, joulepick stops unless you pass `--allow-battery`.
- Close other apps and keep the machine idle during the run.
- Compare files measured on the same machine in the same run, as ratios.
- Use the quick suite to look around, and the full suite before you trust a pick. On 50 tasks most leads come out "unresolved" unless one file is clearly stronger, as in the example above: a lead can only be significant when the pick solves at least 6 tasks the runner-up does not, with none the other way.
- For the full suite, add `--repeats 2`. The second pass runs the files in reverse order, which balances heat and order effects, and the historical report uses first-pass solves with mean energy. Use [the repeat workflow](docs/repeats.md) to check whether correctness changed across passes.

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

## Output files

A run folder holds `session.json` (machine, versions, settings), one folder per model file under `blocks/` with the raw answers, timings, power log and test results, and `results/` with:

- `per_task_energy.csv`: one row per file and task, with the paper dataset's columns;
- `per_file_summary.csv`: one row per file and benchmark, with the paper dataset's columns;
- `picks.csv`: the pick per budget with the test results;
- `report.md` and `result.json`.

The energy column keeps the paper's name, `marginal_rail_j_count_rule`, so files can be compared directly. Four columns after the paper's five (`energy_source`, `energy_scope`, `energy_rule`, `idle_rule`) say on every row what that column holds, and `result.json` records the same.

`joulepick report RUN_FOLDER` recomputes the results with other options, for example `--reference`, `--budgets` or `--idle block`.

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

This DOI covers all versions and resolves to the newest one. Each version also has its own DOI on Zenodo; version 0.1.0 is [10.5281/zenodo.24956806](https://doi.org/10.5281/zenodo.24956806).

The paper's data: [Zenodo package](https://doi.org/10.5281/zenodo.24016482) (power logs and analysis script) and the [Hugging Face dataset](https://huggingface.co/datasets/aditiPatodiya/code-llm-gguf-energy-per-solve) (per-task results). `CITATION.cff` has the same information for GitHub's "Cite this repository" button.

## Licence

The code is MIT. The bundled per-task data from the paper (`src/joulepick/data/p1_per_task_energy.csv`) is CC BY 4.0.
