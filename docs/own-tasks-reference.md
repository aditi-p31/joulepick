# Every detail of own-tasks

New here? Start with the [short guide](own-tasks.md).

`joulepick own-tasks` runs your tasks against models on your computer and reports joules per solved task. You bring a file of tasks, and you say how to tell a right answer.

Status: this mode ran twice with real models and a real meter, on 2026-12-22, on a machine that was not quiet. That shows that it works. No energy figure from these runs is stated here. [What was run](#what-was-run) has the steps and what was not run. All other tests used a simulated server and a simulated meter. It needs version 0.2.0 or newer.

**The figures are not a benchmark score.** They describe your tasks and your check. Do not compare them with HumanEval+ or MBPP+ results, with the paper, or with a run on other tasks.

## Try it without a model

You need Python 3.9 or newer on macOS or Linux. On Windows the command stops with one line that says so and exit status 2. This was simulated on a Mac and not run on Windows. In a virtual environment, run `python3 -m pip install -U --no-deps joulepick`. That is enough for this mode. Without `--no-deps`, pip also installs EvalPlus and its dependencies, which `joulepick run` needs and this mode does not use.

Then paste this in an empty folder. It needs no model and no power meter:

```sh
cat > tasks.jsonl <<'EOF'
{"id": "sum", "prompt": "What is 17 + 25? Answer with the number only.", "reference": "42"}
{"id": "capital", "prompt": "What is the capital of France? Answer with one word.", "reference": "Paris"}
{"id": "month", "prompt": "Which month comes after March? Answer with one word.", "reference": "April"}
EOF
joulepick own-tasks --mock --tasks tasks.jsonl --match contains
```

`--match contains` counts a task as solved when the answer contains its `reference`. With `--mock`, a stand-in server returns your reference answer for some of the tasks and a wrong answer for the others, and the energy is simulated. After some progress lines the result looks like this. The solved counts are the same on every run. The joules change a little, and the line that starts with "Run:" has your date and your machine.

```
joulepick: energy per solved task on YOUR OWN TASKS (not a benchmark score)

SIMULATED (--mock): a stand-in server and a simulated meter. Not a measurement.

Run: started 2026-12-22T12:00:00-0800 with JoulePick 0.1.1 on macOS-26.5.1-arm64-arm-64bit, 16 GiB memory, Python 3.9.6
Tasks: 3 from tasks.jsonl (sha256 2e80c2d212ea)
Solved: the answer contains the task's reference as written (--match contains)
Energy: mock (simulated), idle baseline 3.00 W subtracted, rule dt

file                      listed GB  solved  energy J (simulated)  J/solved (simulated)  vs mock-coder:small-q4_K_M  95% CI
------------------------  ---------  ------  --------------------  --------------------  --------------------------  ------
mock-coder:small-q4_K_M       0.986     1/3                   2.3                   2.3                        1.00       -
mock-coder:medium-q4_K_M        1.9     3/3                   3.8                   1.3                        0.57       -
mock-coder:large-q2_K           3.0     3/3                   8.3                   2.8                        1.22       -

J/solved: energy of all tasks, failed ones included, divided by the tasks solved.
The time and energy of the check are not counted.
These are the user's own tasks and the user's own check. The figures are not a HumanEval+, MBPP+ or other benchmark score and cannot be compared with the paper or with runs on other tasks.

Notes:
  - of 3 tasks, 0 were solved by no model and 1 by every model. These tasks do not separate the files by tasks solved
  - fewer than 10 tasks: no 95% interval is computed, so this run cannot show that two files differ in J/solved
  - J/solved rests on only a few solved tasks: mock-coder:small-q4_K_M 1, mock-coder:medium-q4_K_M 3, mock-coder:large-q2_K 3
  - the energy is rough, use more or longer tasks. Meter readings of all tasks together: mock-coder:small-q4_K_M 19, mock-coder:medium-q4_K_M 25, mock-coder:large-q2_K 47
```

The simulated meter runs on its own clock. If it samples between two tasks, the report includes an extra warning that the reading was excluded. The energy total can then be too low. The number of tasks solved stays the same.

## Measure real models

You also need:

- [Ollama](https://ollama.com), running, with the models pulled (`own-tasks` downloads no model). Ollama must run on this computer, because the meter reads this computer only. For another server see [below](#another-local-server);
- an energy source. On a Mac with Apple Silicon this is [macmon](https://github.com/vladkens/macmon) (`brew install macmon`). On Linux with an NVIDIA GPU (experimental, see [Known issues](reference.md#known-issues)) it is the NVML package: `python3 -m pip install "nvidia-ml-py>=12"`. This mode has not been tried on an NVIDIA machine.

Check the machine first:

```sh
# Not run by the tests of this repository: this reads the meter and asks Ollama.
joulepick doctor --own-tasks
```

It checks the meter, Ollama and, on a Mac, whether the charger is connected. The last line is "ready for own-tasks", and the exit status is 0 when this mode can run and 1 when it cannot. On battery power it is 1, because the measurement would stop. Without `--own-tasks` the command also checks EvalPlus, which this mode does not use. The published 0.1.1 does not have the option.

Plug in the charger, close other programs, leave out `--mock` and name your models. The first one is the reference for the ratios:

```sh
# Not run by the tests of this repository: this needs Ollama, two models and a meter.
joulepick own-tasks --tasks tasks.jsonl --match contains \
  qwen2.5-coder:1.5b-instruct-q4_K_M qwen2.5-coder:0.5b-instruct-q4_K_M
```

This run is written to `joulepick-own-run`. The simulated run went to `joulepick-own-mock`. A folder never holds both.

Three short tasks are enough to try the command and too few to measure. Ten tasks are the least for a 95% interval, and more is better.

## How short can a task be

The meter gives one power reading per interval: every 200 ms with macmon, every 100 ms with NVML. A reading of macmon covers the time since the reading before it. It counts in full for the task in which it is taken. For a task this means:

- A task shorter than the interval can end without any reading. Its joules are then 0. That is not a measurement. Its energy is counted for a later task, the one in which the next reading is taken.
- A task with one reading is not resolved either. The reading also covers time before the task began, so it can hold energy of the tasks before it.
- A task of 2 seconds gets about 10 readings with macmon. The more readings a task has, the less the time at its two ends counts.
- A reading at or below the idle baseline counts as 0 J. So a task with a reading can show 0 J too.

A one-word answer of a small model can be too short. In the real runs below, the tasks without a reading took between 0.03 and 0.17 seconds. Other tasks of that length had one.

The energy of a model is the sum over its tasks. When tasks follow each other without a pause, every reading falls into one of them, so short tasks do not make this sum lower. It can be wrong at the two ends, by up to about one reading each. The first reading can cover time before the first task, which can make the sum too high or too low. The energy after the last reading is not counted, which makes it too low. This matters when all tasks together have few readings. A reading that is taken between two tasks is not counted, and then the sum is too low. The report says so in a note whenever it happened.

What the report does:

- The file `own_tasks_per_task.csv` has the number of readings of each task in `meter_readings`. `no_meter_reading` is 1 when there was none.
- A note names how many tasks had no reading, and `*` marks the figures of that model in the table.
- When no task was without a reading but more than half of the tasks had only one, a note says that joules per task and the 95% interval are rough. The table is not marked then, because the sum over the tasks is sound.
- `--budget-gb` names no file when more than half of the tasks of a model that fits had no reading.

When a task lasts at least one requested sampling interval and has no power reading, JoulePick flags the file. If the file fits the budget, JoulePick withholds the decision even when only one task lacks a reading.

With NVML the meter is an energy counter. The joules of a task without a reading are then interpolated between two readings. The same columns, note and rule apply. This was tested with made-up readings only.

What you can do:

- Ask for longer answers, or put many one-word questions into one prompt, so that one task lasts a few seconds. Your check then has to judge the whole answer.
- If the tasks must stay short, use only the number of tasks solved and leave the joules per task out.
- `--interval-ms` asks the meter for another interval. JoulePick passes any whole number above 0 on to macmon and does not check that the readings keep to it. No value other than 200 was run with this mode, and nothing here shows that shorter intervals are accurate. A folder keeps one interval, so use a new `--out` folder.

## The tasks file

One JSON object per line, in UTF-8. Blank lines are skipped.

| Key | Needed | Meaning |
|---|---|---|
| `id` | yes | A non-empty string, different on every line |
| `prompt` | yes | A non-empty string. It is sent to the model exactly as written, as one user message. JoulePick adds no instruction |
| `reference` | with `--match exact`, `contains` and `json` | An answer you know is right, as a string. When a task has one, your check must pass it before anything is measured. `--mock` also uses it |
| `pattern` | with `--match regex` | A Python regular expression |

You can add other keys. JoulePick ignores them and your check command can read them.

A line that is not valid, a repeated id or a file without tasks stops the command with exit status 2 and the line number, before anything is measured.

Answers are generated with temperature 0, seed 42, at most 768 output tokens and a 2048-token context. Prompt and answer must fit in the context. For longer ones raise `--num-ctx` and `--max-tokens`. A note says when a task filled the context. `--seed` sets another seed.

JoulePick waits at most 600 seconds for one answer, and also for a model to load. An answer that takes longer is asked for once more. If the second try runs out of time too, the command stops and this model has to be measured again from its first task. A slow model with a high `--max-tokens` can need more: `--request-timeout SECONDS` sets another limit, up to 86400. You can change it for a folder that you use again. The finished models are kept.

## Built-in checks

| `--match` | Solved when |
|---|---|
| `exact` | the answer equals `reference`. White space at both ends of either is ignored. Case counts. A code fence is not removed |
| `contains` | `reference`, without the white space at its ends, occurs in the answer. Case counts. `42` also occurs in `142` |
| `regex` | Python's `re.search` finds `pattern` in the answer. Case counts unless the pattern starts with `(?i)`. A search that runs past `--check-timeout` counts as not solved |
| `json` | the answer is JSON and equals `reference` as a value |

For `json`, the order of keys does not count and the order of a list does. `1` equals `1.0`, and `true` does not equal `1`. An object that names a key twice, `NaN` and `Infinity` are not accepted. If the whole answer is one code fence, the fence is taken off: the answer must start with a line of three or more backticks, with or without a language name, and end with the same number of backticks. With any other text around the JSON the task is not solved.

A task without the needed key, a `reference` that is not JSON or an invalid pattern stops the command with exit status 2 before anything is measured.

```sh
cat > match_tasks.jsonl <<'EOF'
{"id": "sum", "prompt": "What is 17 + 25?", "reference": "42", "pattern": "\\b42\\b"}
{"id": "color", "prompt": "Name the color of a ripe tomato.", "reference": "red", "pattern": "(?i)\\bred\\b"}
EOF
joulepick own-tasks --mock --tasks match_tasks.jsonl --match regex --out regex-mock

cat > json_tasks.jsonl <<'EOF'
{"id": "ok", "prompt": "Write a JSON object with one key, ok, set to true. Answer with the JSON only.", "reference": "{\"ok\": true}"}
EOF
joulepick own-tasks --mock --tasks json_tasks.jsonl --match json --out json-mock
```

## Your own check command

When a match is not enough, give a command with `--check`. JoulePick saves one answer to a file and runs your command with the file's path added as the last argument:

```
YOUR COMMAND /tmp/.../answer.txt
```

- The file holds the model's answer. If the model puts code between ``` marks, they are in the file, and your check has to deal with them.
- The path in the environment variable `JOULEPICK_TASK_FILE` leads to a JSON file with the task's own line from the tasks file. `JOULEPICK_TASK_ID` holds its id.
- Standard input is empty. Standard output is dropped. The last 300 characters of standard error are kept in the run folder.
- The command is started directly, without a shell. For pipes or `&&`, write a small script.
- It runs in the folder where you started `joulepick`.
- It runs once per answer, one at a time, after the models are measured. Its time and energy are not counted.

| What the check does | Counted as |
|---|---|
| exits with 0 | solved |
| exits with 1 | not solved |
| still runs after `--check-timeout` seconds (default 60) | not solved, and listed as a timeout. The check is killed |
| exits with another number, is killed by a signal, or does not start | check error: no verdict |

After a check error JoulePick does not know how many tasks were solved. The table then shows, for example, `0/3, 3 no verdict`. The first number counts only the answers that passed. It gives no joules per solved task for that model, shows the first error, and exits with status 1. If the check is a script, repair the script and run the same command again. If the command itself has to change, add `--rescore`. Both check the saved answers again and measure nothing again.

One case cannot be told apart by the exit status. Python exits with 1 when a script stops on an uncaught exception, so a Python check that crashes looks like a fail. JoulePick adds a note when a failed check printed a Python traceback. To be safe, catch errors of the check itself and exit with 3. Reference answers also help, because a check that fails one stops the command before measuring.

### Example: a script with one test per task

```sh
cat > my_check.sh <<'EOF'
#!/bin/sh
case "$JOULEPICK_TASK_ID" in
  sum) grep -q 42 "$1" ;;
  capital) grep -qi paris "$1" ;;
  month) grep -qi april "$1" ;;
  *) echo "no check for this task" >&2; exit 3 ;;
esac
EOF
chmod +x my_check.sh
joulepick own-tasks --mock --tasks tasks.jsonl --check ./my_check.sh --out script-mock
```

Without `chmod +x`, name the interpreter: `--check "sh my_check.sh"`.

### Example: code that must pass your tests

**This check runs code that a model wrote, on your computer. Read [Safety](#safety) first.** Each task names a test file of yours in its own key `test`. The script takes the code out of the answer, puts it next to your test file in a temporary folder and runs the test with a limit of 10 seconds. What the code prints is dropped. The command also names the test files, so JoulePick notices when you edit one.

```sh
cat > code_tasks.jsonl <<'EOF'
{"id": "add", "prompt": "Write a Python function add(a, b) that returns the sum. Answer with the code only.", "reference": "def add(a, b):\n    return a + b\n", "test": "test_add.py"}
{"id": "is_even", "prompt": "Write a Python function is_even(n) that tells whether n is even. Answer with the code only.", "reference": "def is_even(n):\n    return n % 2 == 0\n", "test": "test_is_even.py"}
EOF

cat > test_add.py <<'EOF'
from answer import add
assert add(2, 3) == 5
assert add(-1, 1) == 0
EOF

cat > test_is_even.py <<'EOF'
from answer import is_even
assert is_even(4)
assert not is_even(7)
EOF

cat > run_tests.py <<'EOF'
"""Exit 0: the tests pass. Exit 1: they do not. Exit 3: this script itself failed."""
import json, os, re, secrets, subprocess, sys, tempfile
from pathlib import Path

try:
    task = json.loads(Path(os.environ["JOULEPICK_TASK_FILE"]).read_text(encoding="utf-8"))
    answer = Path(sys.argv[-1]).read_text(encoding="utf-8")      # the last argument; the ones before it are test files
    test = Path(task["test"]).read_text(encoding="utf-8")
    fence = re.search(r"```[^\n]*\n(.*?)```", answer, re.S)      # the first code block, if there is one
    code = fence.group(1) if fence else answer
    with tempfile.TemporaryDirectory() as folder:
        done = Path(folder, secrets.token_hex(8))                # made after the last test, so an early exit is no pass
        Path(folder, "answer.py").write_text(code, encoding="utf-8")
        Path(folder, "run_test.py").write_text(f"{test}\nopen({str(done)!r}, 'x').close()\n", encoding="utf-8")
        try:
            run = subprocess.run([sys.executable, "-B", "run_test.py"], cwd=folder, timeout=10,
                                 env={"PATH": os.environ.get("PATH", "")},      # no keys from your environment
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            solved = run.returncode == 0 and done.exists()
        except subprocess.TimeoutExpired:
            solved = False
except Exception as e:
    print(f"the check failed: {type(e).__name__}: {e}", file=sys.stderr)
    sys.exit(3)
sys.exit(0 if solved else 1)
EOF

joulepick own-tasks --mock --tasks code_tasks.jsonl --check-timeout 30 --out code-mock \
  --check "python3 run_tests.py test_add.py test_is_even.py"
```

### Safety

The answers are untrusted text written by a model. A check command is your own program, and it runs on your machine with your user rights and your environment variables. JoulePick does not put it in a sandbox. If your check runs the answer as code, that code can do anything you can do: read files, delete them, use the network. The example above keeps your environment variables away from the code and limits its time. It does not limit the memory or the disk space the code takes, and it does not stop it from reading or deleting files.

Run such checks in a throwaway virtual machine or container that holds no keys and no private files. The built-in checks and a check that only reads the answer as text do not run it.

JoulePick kills a check when it ends or runs past `--check-timeout`, and when you stop `joulepick` with Ctrl-C, SIGTERM or SIGHUP (the signal of a closed terminal). If `joulepick` itself is killed with SIGKILL (`kill -9`), a running check goes on without a time limit and its temporary folder stays. The kill reaches the check's process group. A program that starts its own session can escape it.

## Use a run folder again

A run folder remembers the tasks file (by its SHA-256), the check, the check timeout and the settings. When you use the folder again:

| What is different | What happens |
|---|---|
| nothing | The run continues. Finished models are kept, and their saved answers are checked again |
| only a file that your check reads by itself | JoulePick cannot see this. It is the row above. If a verdict changes, the earlier verdicts are kept and the report says how many changed |
| only the content of a file your check command names | The same. The saved answers of all models are checked with the new content, and the earlier verdicts are kept |
| the check command, the match or `--check-timeout` | The command stops with exit status 1. Use a new `--out` folder to measure again, or add `--rescore` |
| the tasks file or a setting such as `--max-tokens` | The command stops and names the difference. Use a new `--out` folder |

`--rescore` keeps the saved answers and the measured energy and checks every saved answer with the check you give now. It needs no server and no meter. Leave out the model names and the options of the meter and the server (`--energy`, `--macmon`, `--interval-ms`, `--host`, `--api`, `--base-url`, `--allow-battery`, `--request-timeout`): with one of them the command stops with exit status 2. The report says that the energy was not measured again, and names the check before. The earlier verdicts go to a file in `earlier_verdicts/` whose first line holds the earlier check. For example, to replace the match of the first example:

```sh
joulepick own-tasks --mock --tasks tasks.jsonl --match exact --rescore
```

JoulePick notices an edited file only if the check command names it. Then the check gets another `check_id`. Every run checks the saved answers of the models it names again. When the same check gives another verdict than before, the earlier verdicts go to `earlier_verdicts/` and the report has a line that says so. The cause can be an edited file that the command does not name, or a check that does not always give the same verdict. To have such files noticed, add their names to the command, as the test-running example above does. Your script then finds the answer in its last argument.

A folder made by another JoulePick version is refused. Two commands cannot use one folder at the same time.

## Choose a file for a size budget

`--budget-gb` prints, for each budget, the file with the lowest joules per solved task among the files that fit by listed size (decimal GB) and solved enough tasks. Enough is more than half of the tasks, or the number you give with `--min-solved`. You can add it to a finished run:

```sh
joulepick own-tasks --mock --tasks tasks.jsonl --match exact --budget-gb 1,2,4 --min-solved 2
```

This is not the rule of `joulepick run`, which ranks by tasks solved first and uses energy only to break ties. When that rule picks another file, the line below the decision names it. When it picks the same file, the line shows the evidence label of that rule: "significant lead" or "lead unresolved". Other lines say when the decision rests on fewer than 10 solved tasks, when only one file fits, and when the run cannot tell the file apart from another on joules per solved task.

No file is named when the idle power changed during the run and the choice between two files that the run tells apart depends on it, when a file that fits has a flag or was excluded, when more than half of the tasks of a file that fits had no meter reading of their own, when no file fits, or when none of those that fit solved enough tasks. When any file has answers without a verdict, also one above the budget, no file is named for a budget that two or more files fit, as in `joulepick run`. The line then names that file and says so. The listed size is rounded, so check disk space and memory yourself.

A budget line without a file still ends with exit status 0. For a job that must stop then, add `--require-decision`: the exit status is 3 when at least one budget has no decision. The report is written all the same. The option also works with `--rescore` and on a finished folder:

```sh
joulepick own-tasks --mock --tasks tasks.jsonl --match exact --budget-gb 2,4 --require-decision
```

## What the report means

- **Run**: when the run was started, the JoulePick version and the machine. The machine and the versions are those of the last command that measured in this folder or asked its server.
- **rule dt**: how a meter reading becomes energy. The part of a power reading that is above the idle baseline is multiplied by the time since the reading before it, at most 1 second. With NVML, a meter that counts energy, the rule is not used. This mode has no other rule.
- **idle baseline**: `pooled` in the JSON and CSV. It is the median of all idle readings of the run, the windows of all models together, and it is subtracted for every model. With NVML it is the median of the idle power of the windows.
- **J/solved**: energy of all tasks above the idle baseline, failed ones included, divided by the number solved. This is the same calculation as in `joulepick run`, with the same idle window, warm load and energy log.
- **Undefined**: no task was solved, a verdict is missing, or the energy was not above idle. The table says `undefined` and the JSON has `null` with a reason.
- **vs**: ratio to the first model you named. The 95% interval resamples the tasks: 1000 times it draws as many tasks as there are, with repeats and the same ones for both models, and takes the middle 95% of the ratios. The random seed is fixed (20261206), so the same data give the same interval. It needs at least 10 tasks, and there is none when a resample too often holds no solved task.
- **`*`**: some tasks of this model had no meter reading of their own, so its energy is rough. On a ratio it can also be the first model that has such tasks. See [How short can a task be](#how-short-can-a-task-be).
- **Server**: only with `--api openai`. The `system_fingerprint` that the replies carried.
- **Excluded files**: the meter did not cover the tasks well enough. While measuring, this stops the run with a message.

The notes, with their exact conditions:

| Note | When it appears |
|---|---|
| "rests on only N solved tasks" | N is below 10. When this is true for several models, one line names them all with their numbers. The next note works in the same way |
| "last about N meter readings" | All tasks of a model together last fewer than 50 readings of the meter, and each task had at least one |
| "N of M tasks had no meter reading of their own" | At least one task of the model had no reading. The note then also says on how many readings the energy of the model rests, and takes the place of the one above |
| "of N tasks, A were solved by no model and B by every model" | Always with two or more models. A counts the tasks where every model failed or timed out. A task without a verdict counts in neither |
| "fewer than 10 tasks: no 95% interval" | Two or more models have a J/solved and there are fewer than 10 tasks |
| "cannot tell these files apart" | The 95% interval of the ratio of two models includes 1, or cannot be computed. The interval covers the choice of tasks. It does not cover how much the energy changes from run to run, because this mode makes one pass per model |
| "the idle window before this file was not quiet" | The middle half of the power readings in the window spreads by more than 50% of their median (needs 8 readings; not available with NVML), or the idle power of the window is above that of the quietest window by more than 10% of the idle baseline |
| "the idle power changed during the run" | The ratio of two models turns around when the idle window before each file is the baseline and not all windows together. Then the run does not show which one uses less energy. Usually another program was active for a part of the run |
| "N verdicts changed when the same check ran again" (above the table) | A verdict with the same `check_id` differs from the one saved before, on an answer of this folder |
| "ollama_version changed" | Ollama had another version in an earlier session of the same run |
| "python changed", "platform changed" | Python or the operating system had another version in an earlier session of the same run. The line **Run** names those of the last session |
| "on battery power before and after the tasks" (or only one of the two) | The Mac was on battery power, measured with `--allow-battery` or unplugged during the tasks. It is read before the idle window and after the last task. It is not read with `--mock` or on Linux |
| "are the same file" | Two of the names you gave have the same digest |

There is no significance test for energy in this mode.

## Result files

In the run folder (default `joulepick-own-run`, or `joulepick-own-mock` with `--mock`):

- `results/own_tasks_report.md`: the report alone. On the screen the progress lines and the report both go to standard output, as with `joulepick run`. In version 0.3.0 and later, failed checks show the task id and exit code. Private verdict files in `blocks/` retain the last part of checker error output. The reference preflight suppresses error output. Inspect reports from older versions for quoted answers before sharing.
- `results/own_tasks_result.json`: `schema` is `joulepick-own-tasks` and `schema_version` is 1. It holds the SHA-256 of the tasks file, the check, the settings, the energy source and scope, and for each model the listed size, tasks solved, energy, joules per solved task, ratio, the number of meter readings, the number of tasks without one, and the verdict, seconds, joules and `meter_readings` of every task. With `--api openai`, `server_reported_fingerprints` has the fingerprints per model. `budgets` has one entry per budget: `file` is `null` when there is no decision, and `withheld_because` has the reason. Two keys were added on 2026-12-22:
  - `environment`: `platform` (operating system and release), `machine` (architecture), `python`, `ram_bytes`, `model_server` (`name` and `version`; the version is `null` with `--api openai`) and `meter` (`source`, `version` and `kind`);
  - `power_source`, for each model under `files`: `before` and `after`, each `mains`, `battery` or `null` when it was not read. It is `null` as a whole for a model that was measured before this was recorded;
- `results/own_tasks_per_task.csv`: one row per model and task, with the schema name and version, `verdict`, `seconds`, `joules`, `meter_readings`, `no_meter_reading`, the energy source, the check and the settings. The columns that start with `file_` repeat the totals of the model on each of its rows, so do not add them up;
- `blocks/`: answers, timings, energy log and verdicts per model;
- `earlier_verdicts/`: verdicts that another check replaced.

`check_id` stands for the tasks file, the check command or match, its timeout and the content of the files the command names. It does not cover files that your script reads by itself, so two results with the same `check_id` can come from different test files. Name such files in the command. `same_check_changed` counts the verdicts that changed under this `check_id` in this folder (after a stopped command one change can be counted twice); above 0 means that the `check_id` alone does not say what made the verdicts.

`verdict` is `pass`, `fail`, `timeout` or `no verdict`. A simulated run has `"simulated": true` in the JSON, `1` in the column `simulated` of the CSV, and the word SIMULATED at the top of the report.

The JSON and the CSV hold no prompt and no answer unless you add `--include-text`. They do hold the task ids, the name of the tasks file, the model names, the server address of `--api openai` and the check command as you typed it, so keep private text and private paths out of those. The other folders hold the answers. Review the JSON and CSV before sharing. Keep the full run folder private. `session.json` holds the full path of the meter program, which can contain your user name, and the server address. JoulePick keeps the path because it is part of the setup that repeated passes of `joulepick run` are compared by.

If you publish figures from this mode, name the tasks, the check, the machine, the energy source and its scope, and the JoulePick version. A result has it as `tool_version`. If it says 0.1.1, it came from a source tree before 0.2.0: name the commit too. Do not call them a benchmark score, and do not state a difference that the notes say the run cannot show.

Exit status: 0 the report is complete, also when a budget line says "no decision", unless you give `--require-decision`; 1 the command stopped with a message, or a check gave no verdict; 2 the options, the server address, the tasks file or the check cannot be used, or the system is Windows; 3 with `--require-decision` a budget has no decision (1 comes first when a check gave no verdict); 129, 130 or 143 stopped by a signal; 141 the program that read the output has closed it, as `head` does.

`joulepick run`, `report`, `repeat-check`, `repeat-report` and `repeat-score` refuse an own-tasks folder. They know it by `session.json`, or by the names of its block and result files when `session.json` is missing or damaged. **Version 0.1.1 does not have this refusal.** Its `report` command reads the folder and prints "solved = EvalPlus base and plus tests pass", which is wrong for your tasks. To write the results again, repeat the `own-tasks` command.

## Strict budget decisions

In version 0.3.0 and later, add `--strict-decision` to `--budget-gb` when a job needs evidence that one file used less energy per solved task than its alternatives. Check `joulepick own-tasks --help` for availability in an installed version. This option implies `--require-decision` and works with `--rescore`. A withheld choice sets `file` to `null`, gives the reason in `withheld_because` and returns status 3 unless another error takes precedence. The JSON records `strict_decision`. The individual estimates remain available.

Strict mode needs at least two files that fit and meet the solve threshold. Every eligible file must have at least ten solves, a quiet idle window, at least 50 meter readings across its tasks and at least one reading per task. The mode also withholds a choice if more than half the tasks had only one reading. A tie within one part per million, a missing paired interval or a pairwise 95% interval that includes a ratio of 1 prevents a choice between the cheapest file and a competitor. These intervals are descriptive and pairwise. They do not guarantee a winner across repeated experiments.

Without this option the usual decision rule still gives estimates with cautions. The older `--require-decision` alone only checks whether that rule chose a file.

## Another local server

`--api openai` talks to a server on this computer that has the OpenAI chat completions interface, as llama.cpp's server, LM Studio and vLLM document it. **It ran with one real server, in two runs: `llama-server` of llama.cpp build b10434, on 2026-12-22, with one model file. LM Studio, vLLM and other servers were not run.** All other tests used a stand-in server.

```sh
# Not run as printed: this needs a server at this address and a meter. The model names are made up.
joulepick own-tasks --tasks tasks.jsonl --match contains --budget-gb 4 \
  --api openai --base-url http://127.0.0.1:8080/v1 my-model-q4=1.9 my-model-q8=3.3
```

- Give each model the name the server lists. JoulePick does not read a file size from the server, so write it after `=` in GB. Without a size the budget lines leave the model out.
- Version 0.3.0 also checks that the warm-up and each task return one assistant reply naming the requested model exactly. A missing or different name stops the run. Check any fallback or alias on the server before retrying. A matching name cannot verify the underlying weights.
- For completed tasks, the private metrics keep `requested_model` alongside the reported `model`. Older OpenAI-compatible runs saved only the requested name. A rescore with missing or inconsistent identity fields withholds energy per solve and budget selection for affected files. Start a new measurement in another folder.
- The address must be on this computer, because the meter reads this computer. JoulePick cannot see when an address on this computer leads to another one, as with an SSH tunnel. Do not measure that way.
- `joulepick doctor --own-tasks --base-url URL` checks the meter, this server and the power source. It says so when the address may lack `/v1` at its end.
- JoulePick does not ask the server to unload a model. Some servers have their own way to do it. A model that stays loaded is part of the idle baseline and can slow the next one. For a clean comparison let the server hold one model at a time.
- **With an NVIDIA meter, `--budget-gb` gives no decision in this mode.** That meter sees only the GPU, and JoulePick does not read from the server how much of a model is on the GPU. So every file gets a flag, and a flagged file is not named. The command says so at the start.
- When the token limit ends a reply before any answer text, as can happen with a model that reasons first, your check gets an empty answer. A note gives the share of answers stopped at the token cap when it is above 5%. Raise `--max-tokens` for such a model.
- The server sets the context size. `--num-ctx` and `--host` are refused, and no note says when a task filled the context.
- JoulePick cannot see whether a model file changed between two sessions, and sends no API key. When the server answers 401 or 403, the message says so. Start the server without a key.
- JoulePick does not know which server answers. It records the `system_fingerprint` of the replies for each model, in `session.json`, in the JSON result and at the top of the report. This is what the server says about itself, and nobody checked it. When the value changes during the run, the report says so. When the replies have none, the report says that too, and you should write down the server and its version yourself.

## What was run

Two runs on 2026-12-22, on one Mac (Apple silicon, 16 GB, macOS 26.5.1) on mains power, with Python 3.9.6 and macmon 0.8.2 read every 200 ms. The task file had 12 tasks: 6 with a one-word or one-number answer and 6 that ask for a short Python function. The options were the defaults. The first run used the first version of this mode, before the columns for meter readings, the `*` marks and the fingerprint were added. The second run used the code with them.

**The machine was not quiet in either run. Other programs were running. The report flagged every idle window of the first run and both idle windows with Ollama of the second. So no energy figure of these runs is given.**

### The first run

With Ollama 0.40.25 and the models `qwen2.5-coder:1.5b-instruct-q4_K_M` and `qwen2.5-coder:0.5b-instruct-q4_K_M`:

| Step | Exit status | Result |
|---|---|---|
| `--match contains --budget-gb 0.5,1,2` | 0 | Solved 12 of 12 (1.5b) and 11 of 12 (0.5b) |
| The same command again | 0 | Both models "already measured, skipped", and the same report |
| `--match exact --rescore` | 0 | Solved 6 of 12 and 5 of 12. The energy was not measured again, and the earlier verdicts were kept |
| `--match json` | 2 | Stopped, because a `reference` was not JSON |
| `--match contains` on the folder that then held `exact` | 1 | Stopped, because the folder was checked with another check |
| `joulepick report` on the folder | 2 | Refused, because it is not a benchmark run |

With `llama-server` of llama.cpp build b10434 and a 0.5b Q4_K_M file, through `--api openai`:

| Step | Exit status | Result |
|---|---|---|
| `--match contains --budget-gb 0.5,1` | 0 | Solved 11 of 12 |

Of the 24 task rows with Ollama 8 had no meter reading, and of the 12 rows with `llama-server` 6. This was counted later from the saved readings, because the first version did not report it.

### The second run

The same machine, models, task file and options, with the code that reports the meter readings of each task and the fingerprint.

| Step | Exit status | Result |
|---|---|---|
| Ollama 0.40.25, two models, `--match contains --budget-gb 0.5,1,2` | 0 | Solved 12 of 12 (1.5b) and 11 of 12 (0.5b). 3 of 12 and 6 of 12 tasks had no meter reading. Every energy figure in the table had a `*`, each model had the note on tasks without a reading, and each budget line named them |
| `llama-server` b10434, `--api openai`, `--match contains --budget-gb 0.5,1` | 0 | Solved 11 of 12. 6 of 12 tasks had no meter reading. The report had the line "Server: system_fingerprint b10434-7e4c0a968 (reported by the server in its replies, not checked)" |
| The same command again | 0 | "already measured, skipped", and the same Server line. `session.json` and the JSON result held the fingerprint |

The budget lines still named a file. A file is withheld only when more than half of the tasks of a file that fits had no reading, and here it was at most exactly half.

Not run:

- a quiet machine, so there is no energy figure to state;
- another model family, a model that reasons first, or a larger model;
- with a real model: a check command (`--check`), `--match regex`, a measurement with `--match json`, `--include-text`, `--min-solved`, `--check-timeout`, `--interval-ms` and `--allow-battery`;
- a real run with NVML, on Linux or Windows, or with a Python other than 3.9.6;
- a server other than Ollama 0.40.25 and `llama-server` b10434;
- a run that is stopped and continued on a real server;
- a `system_fingerprint` that changes during a run, or replies without one, with a real server. Both were tested with a stand-in;
- a budget line that is withheld because of tasks without a reading, the note for tasks with one reading each, and the note for readings between two tasks. None of them came up in the two runs. They were tested with made-up readings;
- `--request-timeout`, `--require-decision` and `joulepick doctor --own-tasks`, the lines on battery power, and the messages for an address on another computer, a server that answers with an error, a proxy, a missing NVIDIA package and Windows. They came after the two runs and were tested with stand-ins on a Mac.

## Other options

`--idle-s` and `--cooldown-s` set the idle window and the pause before each model (30 seconds each, 1 and 0.5 with `--mock`). `--energy`, `--macmon` and `--interval-ms` choose the meter, its program and its reading interval. `--host` is the address of Ollama. It must be on this computer, because the meter reads this computer only. JoulePick reads it, and `OLLAMA_HOST` when it is not given, as Ollama reads `OLLAMA_HOST`: without a scheme the port is 11434 unless you give one, and 0.0.0.0 means this computer. A request to this computer does not go through a proxy. `--allow-battery` allows a run on a Mac without the charger. The report then has a note. With `--rescore` the folder's own settings are used, and a different value for one of them stops the command. `joulepick own-tasks --help` lists all options.
