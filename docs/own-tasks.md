# Measure energy per solved task on your own tasks

`joulepick own-tasks` runs your tasks against models on your computer and reports joules per solved task. You bring a file of tasks, and you say how to tell a right answer.

Status: run with a simulated server and a simulated meter only, on 2026-12-22; a measured run is pending. No real model and no real meter has been used with this mode yet. The mode is in the source tree. No published package has it, 0.1.1 included.

**The figures are not a benchmark score.** They describe your tasks and your check. Do not compare them with HumanEval+ or MBPP+ results, with the paper, or with a run on other tasks.

## Try it without a model

You need Python 3.9 or newer on macOS or Linux. In a virtual environment, run `python3 -m pip install --no-deps .` in this source tree. That is enough for this mode. Without `--no-deps`, pip also installs EvalPlus and its dependencies, which `joulepick run` needs and this mode does not use.

Then paste this in an empty folder. It needs no model and no power meter:

```sh
cat > tasks.jsonl <<'EOF'
{"id": "sum", "prompt": "What is 17 + 25? Answer with the number only.", "reference": "42"}
{"id": "capital", "prompt": "What is the capital of France? Answer with one word.", "reference": "Paris"}
{"id": "month", "prompt": "Which month comes after March? Answer with one word.", "reference": "April"}
EOF
joulepick own-tasks --mock --tasks tasks.jsonl --match contains
```

`--match contains` counts a task as solved when the answer contains its `reference`. With `--mock`, a stand-in server returns your reference answer for some of the tasks and a wrong answer for the others, and the energy is simulated. After some progress lines the result looks like this. The solved counts are the same on every run. The joules change a little.

```
joulepick: energy per solved task on YOUR OWN TASKS (not a benchmark score)

SIMULATED (--mock): a stand-in server and a simulated meter. Not a measurement.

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
  - mock-coder:small-q4_K_M: J/solved rests on only 1 solved tasks
  - mock-coder:small-q4_K_M: all tasks together last about 19 meter readings, so the energy is rough; use more or longer tasks
  - mock-coder:medium-q4_K_M: J/solved rests on only 3 solved tasks
  - mock-coder:medium-q4_K_M: all tasks together last about 25 meter readings, so the energy is rough; use more or longer tasks
  - mock-coder:large-q2_K: J/solved rests on only 3 solved tasks
  - mock-coder:large-q2_K: all tasks together last about 47 meter readings, so the energy is rough; use more or longer tasks
```

## Measure real models

You also need:

- [Ollama](https://ollama.com), running, with the models pulled (`own-tasks` downloads nothing). For another server see [below](#another-local-server);
- an energy source. On a Mac with Apple Silicon this is [macmon](https://github.com/vladkens/macmon) (`brew install macmon`). On Linux with an NVIDIA GPU (experimental, see Known issues in the README) it is the NVML package: `python3 -m pip install "nvidia-ml-py>=12"`. This mode has not been tried on an NVIDIA machine.

Plug in the charger, close other programs, leave out `--mock` and name your models. The first one is the reference for the ratios:

```sh
# Not run: this needs Ollama, two models and a meter.
joulepick own-tasks --tasks tasks.jsonl --match contains \
  qwen2.5-coder:1.5b-instruct-q4_K_M qwen2.5-coder:3b-instruct-q4_K_M
```

This run is written to `joulepick-own-run`. The simulated run went to `joulepick-own-mock`. A folder never holds both.

Three short tasks are enough to try the command and too few to measure. A meter on a Mac is read every 0.2 s, and a one-word answer can take less than that. Ten tasks are the least for a 95% interval, and more is better.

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
| the check command, the match or `--check-timeout` | The command stops. Use a new `--out` folder to measure again, or add `--rescore` |
| the tasks file or a setting such as `--max-tokens` | The command stops and names the difference. Use a new `--out` folder |

`--rescore` keeps the saved answers and the measured energy and checks every saved answer with the check you give now. It needs no server and no meter. Leave out the model names and the options of the meter and the server (`--energy`, `--macmon`, `--interval-ms`, `--host`, `--api`, `--base-url`, `--allow-battery`): with one of them the command stops with exit status 2. The report says that the energy was not measured again, and names the check before. The earlier verdicts go to a file in `earlier_verdicts/` whose first line holds the earlier check. For example, to replace the match of the first example:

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

No file is named when a file that fits has a flag or was excluded, when no file fits, or when none of those that fit solved enough tasks. When any file has answers without a verdict, also one above the budget, no file is named for a budget that two or more files fit, as in `joulepick run`. The line then names that file and says so. The listed size is rounded, so check disk space and memory yourself.

## What the report means

- **J/solved**: energy of all tasks above the idle baseline, failed ones included, divided by the number solved. This is the same calculation as in `joulepick run`, with the same idle window, warm load and energy log.
- **Undefined**: no task was solved, a verdict is missing, or the energy was not above idle. The table says `undefined` and the JSON has `null` with a reason.
- **vs**: ratio to the first model you named. The 95% interval resamples the tasks. It needs at least 10 tasks, and there is none when a resample too often holds no solved task.
- **Excluded files**: the meter did not cover the tasks well enough. While measuring, this stops the run with a message.

The notes, with their exact conditions:

| Note | When it appears |
|---|---|
| "rests on only N solved tasks" | N is below 10 |
| "last about N meter readings" | All tasks of a model together last fewer than 50 readings of the meter |
| "of N tasks, A were solved by no model and B by every model" | Always with two or more models. A counts the tasks where every model failed or timed out. A task without a verdict counts in neither |
| "fewer than 10 tasks: no 95% interval" | Two or more models have a J/solved and there are fewer than 10 tasks |
| "cannot tell these files apart" | The 95% interval of the ratio of two models includes 1, or cannot be computed. The interval covers the choice of tasks. It does not cover how much the energy changes from run to run, because this mode makes one pass per model |
| "the idle window before this file was not quiet" | The middle half of the power readings in the window spreads by more than 50% of their median (needs 8 readings; not available with NVML), or the idle power of the window is above that of the quietest window by more than 10% of the idle baseline |
| "N verdicts changed when the same check ran again" (above the table) | A verdict with the same `check_id` differs from the one saved before, on an answer of this folder |
| "ollama_version changed" | Ollama had another version in an earlier session of the same run |
| "are the same file" | Two of the names you gave have the same digest |

There is no significance test for energy in this mode.

## Result files

In the run folder (default `joulepick-own-run`, or `joulepick-own-mock` with `--mock`):

- `results/own_tasks_report.md`: the report as printed. It can quote the message of a failed check, and that message can quote an answer;
- `results/own_tasks_result.json`: `schema` is `joulepick-own-tasks` and `schema_version` is 1. It holds the SHA-256 of the tasks file, the check, the settings, the energy source and scope, and for each model the listed size, tasks solved, energy, joules per solved task, ratio, and the verdict, seconds and joules of every task;
- `results/own_tasks_per_task.csv`: one row per model and task, with the schema name and version, `verdict`, `seconds`, `joules`, the energy source, the check and the settings. The columns that start with `file_` repeat the totals of the model on each of its rows, so do not add them up;
- `blocks/`: answers, timings, energy log and verdicts per model;
- `earlier_verdicts/`: verdicts that another check replaced.

`check_id` stands for the tasks file, the check command or match, its timeout and the content of the files the command names. It does not cover files that your script reads by itself, so two results with the same `check_id` can come from different test files. Name such files in the command. `same_check_changed` counts the verdicts that changed under this `check_id` in this folder (after a stopped command one change can be counted twice); above 0 means that the `check_id` alone does not say what made the verdicts.

`verdict` is `pass`, `fail`, `timeout` or `no verdict`. A simulated run has `"simulated": true` in the JSON, `1` in the column `simulated` of the CSV, and the word SIMULATED at the top of the report.

The JSON and the CSV hold no prompt and no answer unless you add `--include-text`. They do hold the task ids, the name of the tasks file, the model names, the server address of `--api openai` and the check command as you typed it, so keep private text and private paths out of those. The other folders hold the answers. Share the JSON and the CSV, not the run folder.

If you publish figures from this mode, name the tasks, the check, the machine, the energy source and its scope, and the JoulePick version. Do not call them a benchmark score, and do not state a difference that the notes say the run cannot show.

Exit status: 0 the report is complete; 1 the command stopped with a message, or a check gave no verdict; 2 the options, the tasks file or the check cannot be used; 129, 130 or 143 stopped by a signal; 141 the program that read the output has closed it, as `head` does.

`joulepick run`, `report`, `repeat-check`, `repeat-report` and `repeat-score` from this source tree refuse an own-tasks folder. They know it by `session.json`, or by the names of its block and result files when `session.json` is missing or damaged. **The published 0.1.1 does not have this refusal.** Its `report` command reads the folder and prints "solved = EvalPlus base and plus tests pass", which is wrong for your tasks. To write the results again, repeat the `own-tasks` command.

## Another local server

`--api openai` talks to a server on this computer that has the OpenAI chat completions interface, as llama.cpp's server, LM Studio and vLLM document it. **It has been tried against a stand-in server only. It has not been run with llama.cpp, LM Studio or vLLM.**

```sh
# Not run: this needs a server at this address and a meter.
joulepick own-tasks --tasks tasks.jsonl --match contains --budget-gb 4 \
  --api openai --base-url http://127.0.0.1:8080/v1 my-model-q4=1.9 my-model-q8=3.3
```

- Give each model the name the server lists. JoulePick does not read a file size from the server, so write it after `=` in GB. Without a size the budget lines leave the model out.
- The address must be on this computer, because the meter reads this computer.
- JoulePick does not ask the server to unload a model. Some servers have their own way to do it. A model that stays loaded is part of the idle baseline and can slow the next one. For a clean comparison let the server hold one model at a time.
- **With an NVIDIA meter, `--budget-gb` gives no decision in this mode.** That meter sees only the GPU, and JoulePick does not read from the server how much of a model is on the GPU. So every file gets a flag, and a flagged file is not named. The command says so at the start.
- When the token limit ends a reply before any answer text, as can happen with a model that reasons first, your check gets an empty answer. A note gives the share of answers stopped at the token cap when it is above 5%. Raise `--max-tokens` for such a model.
- The server sets the context size. `--num-ctx` and `--host` are refused, and no note says when a task filled the context.
- JoulePick cannot see whether a model file changed between two sessions, and sends no API key.

## Other options

`--idle-s` and `--cooldown-s` set the idle window and the pause before each model (30 seconds each, 1 and 0.5 with `--mock`). `--energy`, `--macmon` and `--interval-ms` choose the meter, its program and its reading interval. `--host` is the address of Ollama. `--allow-battery` allows a run on a Mac without the charger. With `--rescore` the folder's own settings are used, and a different value for one of them stops the command. `joulepick own-tasks --help` lists all options.
