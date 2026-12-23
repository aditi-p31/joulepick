# Every detail of repeat runs

New here? Start with the [short guide](repeats.md).

From a source checkout with Python 3.9+, run this offline example. It uses two synthetic files and precomputed outcomes. No installation, model, network, GPU or code evaluation is involved. Omit `--out` to discard the temporary fixture after the first command.

```sh
python3 examples/repeat_demo.py --out repeat-demo
PYTHONPATH=src python3 -m joulepick repeat-report repeat-demo \
  --verdicts repeat-demo/verdicts.json --budgets 1
```

The two commands produce the same JSON report. The second can also be used on a measured run with its own verdict file. Choose a fresh directory for each fixture.

| File | Pass 1 | Pass 2 | Total above idle | First-pass formula | Across both passes |
|---|---|---|---:|---:|---:|
| A | 2/2 | 1/2 | 200 J | 50 J/solve | 66.67 J/solve |
| B | 1/2 | 2/2 | 160 J | 80 J/solve | 53.33 J/solve |

A loses one task, B gains it. Their `pass_leaders` are `["A", "B"]`. B uses fewer joules at equal pooled successes, so it appears as `observed_leader`. The ranking reverses between passes and the evidence is synthetic, so `recommendation` is `null`. Look at `withheld_because` for the reasons.

## Decide when a job should stop

Run these commands separately after creating the example above. Both intentionally exit **1** on this fixture. In a job using `set -e`, handle this status explicitly so you can retain and inspect the JSON.

```sh
PYTHONPATH=src python3 -m joulepick repeat-check repeat-demo
PYTHONPATH=src python3 -m joulepick repeat-report repeat-demo \
  --verdicts repeat-demo/verdicts.json --budgets 1 --require-recommendation
```

| Command | Exit 0 | Exit 1 | Exit 2 |
|---|---|---|---|
| `repeat-check` | Measurements passed the initial checks | Measurements allow descriptive analysis only | Invalid input |
| `repeat-report` | Valid JSON, possibly a null recommendation | Unused | Invalid input |
| `repeat-report --require-recommendation` | Every requested budget has a recommendation | At least one is withheld | Invalid input |

On exit 1, read the JSON. On exit 2 there is no report. A job should stop on any unexpected status. Specify the actual budgets in one comma-separated list. The default checks 0.5, 1, 2, 4 and 8 GB, and some may fit fewer than two files. Empty entries and conflicting repeated options are errors. The opt-in flag changes only the exit status. Keep the report private because it can contain model names, task IDs and fingerprints. Never select a file solely from `observed_leader`.

### Run a private review job

Capture the command's exit status before parsing its JSON. In a shell pipeline a filter can return success for the last budget even when the first budget was withheld. Use one invocation for the entire planned list. Keep `BUDGETS` in the job configuration, independent of the report.

From a trusted source checkout in a POSIX shell, try the synthetic example above first. Start in a private location with no existing `repeat-review` directory.

```sh
RUN=repeat-demo
VERDICTS="$RUN/verdicts.json"
BUDGETS=1
PRIVATE_JOB="$PWD/repeat-review"
```

For a real run, substitute the immutable measurement folder, its trusted score file and the planned list of budgets. Choose a **new absolute** `PRIVATE_JOB` directory name under a private parent outside the run. Disable tracing before setting private values and exclude the directory from shared artifacts.

~~~sh
(
  set +x
  umask 077
  case "${PRIVATE_JOB-}" in /*) ;; *) exit 2 ;; esac
  mkdir "$PRIVATE_JOB" || exit 2
  exec 2>"$PRIVATE_JOB/diagnostics.log"
  report="$PRIVATE_JOB/repeat.json"
  PYTHONPATH=src python3 -BS -m joulepick repeat-report "${RUN:?}" \
    --verdicts "${VERDICTS:?}" --budgets "${BUDGETS:?}" --require-recommendation \
    >"$report" || exit "$?"
  python3 -ISB - "$report" "$BUDGETS" <<'PY' || exit 2
import json, sys
with open(sys.argv[1], encoding="utf-8") as stream:
    report = json.load(stream)
rows = report["budgets"]
expected = [float(value) for value in sys.argv[2].split(",")]
if (report["schema"] != "joulepick-repeat-report-v1" or report["flags"] != []
        or [row["budget_gb"] for row in rows] != expected):
    raise SystemExit("Check report type, flags and planned budgets")
for row in rows:
    name = row["recommendation"]
    if not name or row["withheld_because"] != [] or report["files"][name]["successes"] <= 0:
        raise SystemExit("No usable recommendation")
PY
  mv "$report" "$PRIVATE_JOB/review.json" || exit 2
) 2>/dev/null
~~~

Only after **this job exits 0**, read each `budgets[].recommendation` and its `files` entry in the new `review.json`. The example exits 1 and leaves `repeat.json` for inspection. Check `withheld_because` for each budget. Stop on every nonzero status. After an error the report can be empty or incomplete. Retry in a new directory.

Treat the result as a candidate for review. Verify the run, verdicts and model digests against trusted job records. The JSON cannot authenticate the meter or grader. Confirm task quality, disk space and peak memory separately.

## How to read the numbers

- `j_per_solve` divides total marginal joules from **all** measured attempts by total successes. A spends 200 J for three successes, including the cost of the failed attempt. A zero denominator gives `null`.
- `solve_flips` counts distinct tasks that both pass and fail across repeats. `flipped_tasks` lists their IDs. Per-pass answer changes, gains and losses compare with pass 1. Identical raw answers to the same task share one verdict. This measures changes in generated answers and does not test whether the scorer itself is nondeterministic.
- Among fitting files, the ranking maximizes successes and breaks ties by lower J/solve. With equal successes, costs within a relative or absolute tolerance of 1e-12 in J/solve remain tied to avoid decisions caused by floating-point roundoff. This tolerance says nothing about physical measurement error. Small numerical differences may still be unimportant in practice.
- A recommendation needs at least two fitting files, a unique consistent leader across every pass and the pooled comparison, at least ten successes per fitting file per pass, and a full, unrestricted run without flags. It describes **this measurement only**. Repeats share tasks, so this command makes no independent-sample significance claim.
- Existing `run` and `report` retain the historical calculation and CSV outputs. `first_pass_formula_j_per_solve` evaluates mean pass energy divided by pass 1 successes using **the current verdicts** on the complete panel. Regrading or omitting old partial passes may change that value relative to an archived report. The paper’s bundled data and `p1-check` are unchanged.

## Use a measured run

With this checkout installed, prepare your usual Ollama models and energy meter. Ollama must run on this computer (`--host`, or `OLLAMA_HOST`), because the meter reads this computer only. An address on another computer stops the run before anything is measured. For a new run, choose a **new directory outside the checkout**.

To resume an interrupted run, use the original JoulePick version, command and output directory, including `--defer-scoring` if you used it originally. The measurement ID includes the tool version. After upgrading, start in a new directory to avoid combining passes from different versions. The ID also includes the Ollama address. A resumed directory keeps the spelling it was started with when both spellings name the same address, for example `0.0.0.0:11434` and `127.0.0.1:11434`.

Starting with version 0.1.1, each Ollama chat reply must identify the requested model, have an assistant message with a text field (it can be empty) and end with `done: true` and a reason of `stop` or `length`. A token cap is a measured outcome under the fixed generation budget. A failed reply is retried once. A second failure stops that block. Retried requests prevent a recommendation.

The repeat commands reject contradictory saved metadata with exit 2. Older metrics that lack completion, role or model evidence remain readable for descriptive analysis only. A verdict cannot restore those fields. Measure both files again in a fresh directory before relying on a recommendation. The historical `report` calculation remains unchanged.

For example, on a measurement machine with these models already present, run

```sh
joulepick run qwen2.5-coder:1.5b qwen2.5-coder:3b \
  --suite full --repeats 2 --defer-scoring --out ../repeat-run
```

The measurement process runs EvalPlus reference checks and records model answers. It leaves generated answers unevaluated and skips historical report generation. Default `run` without this option still executes generated code for pass 1 on the measurement machine. Use the deferred workflow to keep that execution separate.

Check the completed measurements **before** allocating a scoring worker.

```sh
joulepick repeat-check ../repeat-run
```

The check reads the measurement files as data and needs no verdicts. The example fixture has eight attempts, three distinct task-answer pairs to score and two answer changes across four comparisons with pass 1. The count of changes includes every later pass compared with that file's first pass. A change in text alone cannot establish a change in correctness. No answers, model names, task IDs, endpoint or hashes appear in this summary.

Review `measurement_blockers` before deciding whether descriptive results are worth scoring. An empty list leaves budget fit, correctness and ranking unresolved. Compare the recorded energy rule and idle mode with any archived report. A historical report can override the recorded rule. The repeat commands use the session setting, so gap-weighted energy (`dt`) may differ from a fixed-interval total (`count`) for the same log.

Keep `session.json`, every declared block and all file contents unchanged. The new report ignores historical `.serial.jsonl` files because those verdicts lack a binding to the exact raw answer.

## Optional scoring worker for Linux

**This executes untrusted generated Python.** Use a disposable, isolated Linux VM without credentials, sensitive data or shared host services. The command checks for Linux, a non-root user, read-only input files and loopback-only interfaces. These checks and EvalPlus do not provide a sandbox. A container adds restrictions inside the VM. Use a trusted operator and treat every worker output as untrusted data.

In the VM, as a non-root user with Docker, build from a trusted checkout of this revision. The build needs network access for Python dependencies, benchmark data and reference caches. The base image and transitive dependencies are not locked. Record the image ID if comparing scoring environments.

```sh
tar -cf - README.md LICENSE pyproject.toml src examples/score.Dockerfile |
  docker build -t joulepick-repeat -f examples/score.Dockerfile -
docker image inspect joulepick-repeat --format '{{.Id}}'
```

Disconnect the VM network, copy in the completed run as `../repeat-run`, and expose only that folder and an empty output directory to the worker. The output path must be new. The limits below are example bounds and may need adjustment for your machine.

```sh
run_dir="$(cd ../repeat-run && pwd)"
output_dir="$(mktemp -d)"
docker run --rm --network none --read-only --user "$(id -u):$(id -g)" \
  --cap-drop ALL --security-opt no-new-privileges --pids-limit 128 \
  --cpus 2 --memory 8g --tmpfs /tmp:rw,nosuid,nodev,size=2g \
  --mount "type=bind,src=$run_dir,dst=/inputs,readonly" \
  --mount "type=bind,src=$output_dir,dst=/results" joulepick-repeat
PYTHONPATH=src python3 -m joulepick repeat-report "$run_dir" \
  --verdicts "$output_dir/verdicts.json" --budgets 1,2,4,8
```

The worker verifies EvalPlus 0.3.1, dataset hashes, the ordered task selection and reference solutions before scoring distinct answers serially. Both base and plus must pass. HumanEval/32 remains unsolved under this version, as in the paper. Keep private run files and verdicts local. Never run scripts or import files produced by a worker.

## Evidence and failure handling

`repeat-report` reads JSON files only. It verifies a SHA-256 fingerprint over the session, block metadata, power, samples and metrics, then requires exactly one outcome for each distinct dataset, task ID and SHA-256 of the raw UTF-8 solution. It checks declared provenance and outcome consistency. Fingerprints detect mix-ups and edits to inputs. They cannot authenticate the worker or prove the truth of reported scores. The report includes both the run and verdict-file fingerprints for auditing.

Missing or incompatible passes, task mismatches, invalid energy coverage, unknown GPU placement under a counter, stale inputs, scorer errors and malformed verdicts fail with status 2. JSON with duplicate fields or nonfinite numbers is invalid. Recover clean input files or repeat the measurement, then regenerate verdicts in isolation.

Real meter blocks must be disjoint from the start of idle through the end of measurement. Adjacent boundaries can touch. A resumed run that no longer alternates file order between passes is descriptive only. A copied block with its original times will fail. Timestamps cannot prove independence if someone rewrites them.

New blocks bind the recorded Ollama URL to the measurement fingerprint. Older fingerprints and missing or non-loopback endpoints allow descriptive results only. Confirm that inference actually ran on the metered machine. A localhost URL can still reach a proxy or tunnel. A changed bound endpoint invalidates the run.

Task times allow 1 ms for rounding. Some older Mac logs without a measurement fingerprint timestamped an answer after writing it, shifting its inferred window. For descriptive analysis only, a larger overlap between adjacent tasks may be read when it is shorter than one requested sampling interval, starts and ends are strictly increasing, and no power sample falls in the overlap. These logs always carry a warning. New measurements timestamp each task before writing its answer. NVML counter logs require nonnegative integer millijoules and subtract the initial counter reading before conversion to joules.

For macmon, every sample must include finite, nonnegative JSON numbers for `cpu_power`, `gpu_power` and `ram_power`, including during idle. A measured zero is valid. A missing or null rail can make a model look cheaper even with complete time coverage. The repeat commands reject that recording with status 2. Record the affected run again without filling gaps with zeros.

The fixture and mocked worker tests run offline with `PYTHONPATH=src python3 -m unittest tests.test_repeats`. They do not validate the Docker build, real EvalPlus execution, hardware telemetry or VM isolation. Verify those in your own isolated environment before relying on measured results.
