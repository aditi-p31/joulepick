Version 0.1.1 fixes defects of 0.1.0. If you have 0.1.0, some of its reports can be wrong or can lack a warning. The conditions are listed here.

### Results of 0.1.0 that can be wrong

- **Another folder is read.** The path of the run folder has brackets that work as a file name pattern. For `run[2]`, the report can show the results of a folder `run2` next to it.
- **Joules per solved task and ratios can be wrong for undamaged files.** This happens with the default pooled idle baseline, when the energy log of another file in the same run was damaged or changed after the run and its idle readings move the baseline.
- **A mistyped `--budgets` list is accepted**, for example `1,,2`. An empty value gives the default budgets.
- **Files with missing, repeated or different tasks are reported as a normal run.**
- **`p1-check --logs` can pass** when one task is missing from the logs and another is present twice.

### Labels of 0.1.0 that can be wrong or missing

- Two budgets that are equal when rounded to six significant digits have the same label in the printed report. `picks.csv` has the exact values.
- A file that solved no task has a normal label.
- Contradictory grades, damaged grading lines, a missing grade in a file above the budget and an unfinished planned pass are not flagged.

### Defects of 0.1.0 while it measures

- An unfinished reply from the server is scored as an answer.
- A slow write of the answer moves the end of the task's energy window. The size of the effect in a real run was not measured.
- In simulated runs only: `run --mock counter` records its meter as `mock` in place of `mockctr`.

Each defect was reproduced on 0.1.0 with made-up input and checked again on 0.1.1. No model was run and no energy was measured for these checks. How often the conditions occur in real runs is not known.

### What to do

Finish any run you started with 0.1.0 first, because 0.1.1 does not continue it. Then run `pip install --upgrade joulepick`.

To check a run folder made with 0.1.0, write a new report with 0.1.1:

```sh
joulepick report RUN_FOLDER --fresh-output NEW_DIR --budgets 0.5,1,2,4,8
```

Replace the list with the budgets of the old report. They are in the column `budget_gb` of `RUN_FOLDER/results/picks.csv`, and 0.1.1 does not take them from there. The list shown is the default. Repeat any other report options too. `NEW_DIR` must be a new folder outside the run folder. The new report is in `NEW_DIR/results/`, and the run folder is not changed. If the command stops with a message, there is no new report. The old report in the run folder stays as it was.

A new report cannot correct the defects that act during the measurement.

### What changes for you

- `run` does not continue a folder that another version started. Finish it with the original version or choose a new `--out` folder. `report` still reads it.
- The file table of the report has two more columns, "file bytes" and "loaded bytes".
- More reports carry the label "not valid: see flags", and some that ran on 0.1.0 now stop with a message.
- New commands: `repeat-check`, `repeat-score` and `repeat-report`. New options: `run --defer-scoring` and `report --fresh-output`.

The [changelog](https://github.com/aditi-p31/joulepick/blob/main/CHANGELOG.md) has the full list.

### Known issues

- NVIDIA support has been tested only with a simulated energy counter. It has had no run on a real NVIDIA machine.
- HumanEval/32 cannot be solved under EvalPlus 0.3.1, the version joulepick uses.
- Energy readings are estimates: Apple's IOReport model on a Mac, the board counter on NVIDIA.
- EvalPlus runs the model's code on your machine and is not a sandbox.
