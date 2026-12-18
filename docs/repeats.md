# Check whether correctness changes across passes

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

## How to read the numbers

- `j_per_solve` divides total marginal joules from **all** measured attempts by total successes. A spends 200 J for three successes, including the cost of the failed attempt. A zero denominator gives `null`.
- `solve_flips` counts distinct tasks that both pass and fail across repeats. `flipped_tasks` lists their IDs. Per-pass answer changes, gains and losses compare with pass 1. Identical raw answers to the same task share one verdict. This measures changes in generated answers and does not test whether the scorer itself is nondeterministic.
- Among fitting files, the ranking maximizes successes and breaks ties by lower J/solve. An exact tie remains unresolved. A recommendation needs at least two fitting files, a unique consistent leader across every pass and the pooled comparison, at least ten successes per fitting file per pass, and a full, unrestricted run without flags. It describes **this measurement only**. Repeats share tasks, so this command makes no independent-sample significance claim.
- Existing `run` and `report` retain the historical calculation and CSV outputs. `first_pass_formula_j_per_solve` evaluates mean pass energy divided by pass 1 successes using **the current verdicts** on the complete panel. Regrading or omitting old partial passes may change that value relative to an archived report. The paper’s bundled data and `p1-check` are unchanged.

## Use a measured run

With this checkout installed, prepare your usual Ollama models and energy meter. Run the same command to resume an interruption, including `--defer-scoring`. Select a **new directory outside the checkout**. For example, on a suitable measurement machine with these models already present, run

```sh
joulepick run qwen2.5-coder:1.5b qwen2.5-coder:3b \
  --suite full --repeats 2 --defer-scoring --out ../repeat-run
```

The measurement process runs EvalPlus reference checks and records model answers. It leaves generated answers unevaluated and skips historical report generation. Default `run` without this option still executes generated code for pass 1 on the measurement machine. Use the deferred workflow to keep that execution separate.

If you already have complete repeated measurements, use them directly with the worker below. Older blocks without the measurement fingerprint are descriptive only. Keep `session.json`, every declared block, and all file contents unchanged. The new report ignores historical `.serial.jsonl` files because those verdicts lack a binding to the exact raw answer.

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

Missing or incompatible passes, task mismatches, invalid energy coverage, unknown GPU placement under a counter, stale inputs, scorer errors and malformed verdicts fail with status 2. Recover clean input files or repeat the measurement, then regenerate verdicts in isolation. A valid descriptive report exits 0 even when it withholds a recommendation. Automation should check `recommendation` before acting.

The fixture and mocked worker tests run offline with `PYTHONPATH=src python3 -m unittest tests.test_repeats`. They do not validate the Docker build, real EvalPlus execution, hardware telemetry or VM isolation. Verify those in your own isolated environment before relying on measured results.
