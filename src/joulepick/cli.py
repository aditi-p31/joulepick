"""joulepick command line."""
import argparse
import json
import math
import os
import platform
import sys

from . import __version__
from .select import DEFAULT_BUDGETS_GB


def budgets(s):
    try:
        return tuple(float(x) for x in s.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError("budgets are GB numbers separated by commas, e.g. 0.5,1,2,4,8")


BUDGET_HELP = ("unique positive listed-size budgets in decimal GB, e.g. 0.5,1,2,4,8 (default). "
               "Check exact file bytes and memory separately.")


class RepeatOption(argparse.Action):
    """Reject conflicting options instead of dropping a shared job's inputs."""

    def __call__(self, parser, namespace, values, option_string=None):
        previous = getattr(namespace, self.dest, None)
        if previous is not None and previous != values:
            parser.error(f"conflicting values for {option_string}")
        setattr(namespace, self.dest, values)


def datasets(s):
    out = tuple(x.strip() for x in s.split(",") if x.strip())
    bad = [x for x in out if x not in ("humaneval", "mbpp")]
    if bad or not out:
        raise argparse.ArgumentTypeError("datasets: humaneval, mbpp or humaneval,mbpp")
    return out


def cmd_run(a):
    from .runner import need_unix, run
    need_unix()
    run(a)
    return 0


def cmd_report(a):
    from .analyze import read_json
    from .report import write_all, write_fresh
    session = read_json(os.path.join(a.run_dir, "session.json"))
    if a.fresh_output is not None and (not isinstance(session, dict) or not session):
        print("Missing or unreadable session.json. Check the saved run.", file=sys.stderr)
        return 2
    if (session or {}).get("defer_scoring"):
        print("This run defers scoring. Use repeat-report with --verdicts after repeat-score.", file=sys.stderr)
        return 2
    options = dict(reference=a.reference, budgets=a.budgets, rule=a.rule, idle_mode=a.idle)
    if a.fresh_output is None:
        write_all(a.run_dir, **options)
        return 0
    try:
        receipt = write_fresh(a.run_dir, a.fresh_output, **options)
    except (OSError, ValueError):
        print("Export failed. Check the run and use a new writable output path outside it.", file=sys.stderr)
        return 2
    print(json.dumps({"status": "exported", "sha256sums_sha256": receipt}))
    return 0


def cmd_repeats(a):
    from . import repeats
    try:
        if a.cmd == "repeat-check":
            result = repeats.check(a.run_dir)
            print(json.dumps(result, indent=2, allow_nan=False))
            return int(bool(result["measurement_blockers"]))
        if a.cmd == "repeat-report":
            result = repeats.report(a.run_dir, a.verdicts, budgets=a.budgets)
            print(json.dumps(result, indent=2, allow_nan=False))
            if a.require_recommendation and any(b["recommendation"] is None for b in result["budgets"]):
                return 1
        else:
            repeats.score_worker(a.run_dir, a.out, a.execute_in_isolation)
        return 0
    except repeats.InvalidRun as exc:
        print(f"{a.cmd}: {exc}", file=sys.stderr)
    except FileExistsError:
        print(f"{a.cmd}: choose a new output file", file=sys.stderr)
    except (OSError, ValueError, TypeError, LookupError, ArithmeticError, AttributeError, RuntimeError, ImportError):
        print(f"{a.cmd}: unreadable or malformed inputs, or failed scoring", file=sys.stderr)
    return 2


def cmd_list(a):
    from .ollama import Ollama, OllamaError
    from .select import listed_gb
    try:
        tags = Ollama(a.host).tags()
    except OllamaError as e:
        print(f"Ollama is not reachable: {e}")
        return 1
    for name, t in sorted(tags.items(), key=lambda kv: kv[1]["size"]):
        print(f"{listed_gb(t['size']):>7.3g} GB  {name}")
    return 0


def cmd_doctor(a):
    from . import power as P
    from . import runner, scoring, tasks as T
    from .ollama import Ollama, OllamaError
    runner.need_unix()
    ok, blocked = True, False                  # blocked: what stops a measurement and is no fault of the machine
    print(f"joulepick {__version__} on {platform.platform()} ({platform.machine()}), Python {sys.version.split()[0]}")
    try:
        s = P.build(a.energy, a.interval_ms, a.macmon)
        s.check()
        print(f"  ok   energy source: {s.describe()}")
        print(f"  ok   energy source reads: {runner.live_probe(s)}")
    except (P.SamplerError, SystemExit) as e:
        ok = False
        print(f"  FAIL energy source: {e}")
    except Exception as e:                     # noqa: BLE001  e.g. an NVML error from describe()
        ok = False
        print(f"  FAIL energy source: {type(e).__name__}: {e}")
    try:
        if a.base_url:
            from .ownserver import OpenAIClient
            c = OpenAIClient(a.base_url)
            print(f"  ok   server at {c.host}, {len(c.tags())} models listed")
        else:
            c = Ollama(a.host)
            print(f"  ok   Ollama {c.version()} at {c.host}, {len(c.tags())} models stored")
    except Exception as e:                     # noqa: BLE001
        ok = False
        if a.base_url and isinstance(e, OllamaError):
            from .ownserver import no_list
            e = f"{no_list(c, e, 'The server')}. {e}"
        print(f"  FAIL {'server' if a.base_url else 'Ollama'}: {e}")
    stops = "FAIL" if a.own_tasks else "NOTE"  # for `joulepick run` these lines do not change the exit status
    if not a.base_url:
        try:
            Ollama(a.host).check_local()
        except ValueError as e:
            blocked = True
            print(f"  {stops} to measure, {e}")
    if platform.system() == "Darwin":
        mains = runner.mac_on_ac()
        if mains:
            print("  ok   power source: mains")
        elif mains is None:
            print("  NOTE power source: could not be read")
        else:
            blocked = True
            print(f"  {stops} power source: battery. A measurement stops on battery power: plug in the charger, or "
                  "measure with --allow-battery")
        if runner.mac_low_power():
            print("  NOTE Low Power Mode is on; it slows the machine and changes energy")
    if a.own_tasks:
        ok = ok and not blocked
        print("ready for own-tasks" if ok else "not ready for own-tasks")
        return 0 if ok else 1
    others_ok = ok and not blocked
    try:
        sc = scoring.Scorer()
        print(f"  ok   EvalPlus {scoring.evalplus_version()} (P1 used {T.P1_EVALPLUS_VERSION}); "
              f"EVALPLUS_MAX_MEMORY_BYTES={os.environ.get('EVALPLUS_MAX_MEMORY_BYTES')}")
        tl = T.select({ds: sc.ids(ds) for ds in T.DATASETS}, "quick")
        tl += [x for x in sorted(T.QUICK_SKIP) if x not in tl]   # also confirm the known-unpassable task fails
        good, n, failed, known = sc.selftest(tl)
        if failed:
            ok = False
            print(f"  FAIL self-test: {len(failed)} reference solutions scored wrongly, e.g. {failed[:3]}\n"
                  f"{scoring.SELFTEST_HINT}")
        else:
            print(f"  ok   self-test: {good}/{n} reference solutions pass"
                  + (f" ({', '.join(known)} cannot pass under this EvalPlus, as in P1)" if known else ""))
    except Exception as e:                     # noqa: BLE001
        ok = False
        print(f"  FAIL EvalPlus: {e}")
    print("ready" if ok else "not ready" if not others_ok else
          "not ready for `joulepick run`. `joulepick own-tasks` does not need EvalPlus and can run")
    return 0 if ok else 1


def cmd_p1check(a):
    if a.json:
        from .published import published_results
        try:
            text = json.dumps(published_results(), indent=2, allow_nan=False)
        except (OSError, ValueError, KeyError) as e:
            print(f"joulepick: cannot confirm published results ({e})", file=sys.stderr)
            return 1
        print(text)
        return 0
    from .p1check import main
    return main(a.logs)


def parser():
    p = argparse.ArgumentParser(
        prog="joulepick",
        description="Compare local models by tasks solved and energy per solved task.",
        epilog="Try your own tasks without a model or meter: joulepick own-tasks --mock --tasks tasks.jsonl --match exact")
    p.add_argument("--version", action="version", version=f"joulepick {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    # The command dispatcher uses the full parser in owntasks.py.
    sub.add_parser("own-tasks", help="measure models on your own tasks, or try a simulation with --mock")
    from .windows import command as windows
    w = sub.add_parser("windows", help="check gross energy for request or phase windows in a saved meter log",
                       description="Estimate gross joules from local JSONL files. Concurrent requests have no individual estimates.",
                       allow_abbrev=False)
    w.add_argument("samples", help="meter JSONL in time order, including a reading at or before the first window")
    w.add_argument("windows", help="JSONL with task_id, start_s, end_s or JoulePick ts, wall_s on the meter clock")
    w.add_argument("--meter", required=True, action=RepeatOption, choices=["macmon", "power", "counter", "point"],
                   help="macmon pipe, interval means (power: t, w), point samples (point: t, w), or cumulative millijoules (counter: t, e_mj)")
    w.add_argument("--max-gap-ms", type=float, required=True, action=RepeatOption,
                   help="withhold estimates spanning a longer interval")
    w.add_argument("--min-whole-intervals", type=int, action=RepeatOption, metavar="N",
                   help="require N complete meter intervals per window, leaving union_j unchanged (default 0)")
    w.set_defaults(fn=windows)
    r = sub.add_parser("run", help="run the coding benchmark on this machine, including generated code")
    r.add_argument("models", nargs="*", help="Ollama tags, e.g. qwen2.5-coder:1.5b qwen2.5-coder:3b")
    r.add_argument("--suite", choices=["quick", "full"], default="quick",
                   help="quick: 50 tasks (20 HumanEval+, 30 MBPP+) for screening; full: all 542, as in P1 "
                        "(default quick)")
    r.add_argument("--repeats", type=int, default=1,
                   help="measure each file N times, scoring pass 1 by default. Pass 2 reverses order (default 1, "
                        "2 is recommended for --suite full)")
    r.add_argument("--defer-scoring", action="store_true",
                   help="measure only and leave generated answers for repeat-score (requires --repeats >= 2)")
    r.add_argument("--datasets", type=datasets, default=("humaneval", "mbpp"))
    r.add_argument("--out", default="joulepick-run", help="run folder (resumable; default ./joulepick-run)")
    r.add_argument("--reference", help="file to compare the others against (default: the first model)")
    r.add_argument("--budgets", action=RepeatOption, type=budgets, help=BUDGET_HELP)
    r.add_argument("--energy", choices=["auto", "macmon", "nvml"], default="auto")
    r.add_argument("--macmon", help="path to the macmon binary")
    r.add_argument("--interval-ms", type=int, help="sampling interval (default 200 for macmon, 100 for NVML)")
    r.add_argument("--idle-s", type=float, default=30.0, help="idle window before each file (default 30 s)")
    r.add_argument("--cooldown-s", type=float, default=30.0, help="pause before each file's idle window")
    r.add_argument("--idle", choices=["pooled", "block"], default="pooled",
                   help="pooled: one idle baseline for the run, as in P1; block: each file's own")
    r.add_argument("--rule", choices=["dt", "count"], default="dt",
                   help="dt: each sample weighs its real gap (default); count: P1's rule, each sample weighs the nominal interval")
    r.add_argument("--host", help="Ollama address (default $OLLAMA_HOST or 127.0.0.1:11434)")
    r.add_argument("--pull", action="store_true", help="download missing models (off by default)")
    r.add_argument("--allow-battery", action="store_true", help="measure on a Mac running on battery")
    r.add_argument("--limit", type=int, default=0, help="only the first N tasks of each benchmark (a test run, "
                                                        "not a result)")
    r.add_argument("--max-tokens", type=int, default=768)
    r.add_argument("--num-ctx", type=int, default=2048)
    r.add_argument("--seed", type=int, default=42)
    r.add_argument("--mock", nargs="?", const="power", choices=["power", "counter"],
                   help="no model and no power meter: a stand-in server and simulated energy, to try the pipeline")
    r.set_defaults(fn=cmd_run)

    rp = sub.add_parser("report", help="recompute the results of a run folder")
    rp.add_argument("run_dir")
    rp.add_argument("--fresh-output", action=RepeatOption, metavar="NEW_DIR",
                    help="write a complete results folder under a new private directory outside the run")
    rp.add_argument("--reference")
    rp.add_argument("--budgets", action=RepeatOption, type=budgets, help=BUDGET_HELP)
    rp.add_argument("--rule", choices=["dt", "count"], help="default: what the run used")
    rp.add_argument("--idle", choices=["pooled", "block"], help="default: what the run used")
    rp.set_defaults(fn=cmd_report)

    rc = sub.add_parser("repeat-check", help="check measurements and count distinct answers before scoring")
    rc.add_argument("run_dir")
    rc.set_defaults(fn=cmd_repeats)

    rr = sub.add_parser("repeat-report", help="compare complete passes from precomputed scores, offline")
    rr.add_argument("run_dir")
    rr.add_argument("--verdicts", action=RepeatOption, required=True, help="score bundle from repeat-score")
    rr.add_argument("--budgets", action=RepeatOption, type=budgets, help=BUDGET_HELP)
    rr.add_argument("--require-recommendation", action="store_true",
                    help="keep the report but exit 1 if any requested budget lacks a recommendation")
    rr.set_defaults(fn=cmd_repeats)

    rs = sub.add_parser("repeat-score", help="execute generated code in an operator-isolated Linux worker")
    rs.add_argument("run_dir")
    rs.add_argument("--out", required=True, help="new JSON file outside the read-only run")
    rs.add_argument("--execute-in-isolation", action="store_true",
                    help="confirm this process is isolated and may execute untrusted answers")
    rs.set_defaults(fn=cmd_repeats)

    ls = sub.add_parser("list", help="list local Ollama models with the size `ollama list` shows")
    ls.add_argument("--host")
    ls.set_defaults(fn=cmd_list)

    d = sub.add_parser("doctor", help="check the energy source, Ollama and the EvalPlus scorer")
    d.add_argument("--own-tasks", action="store_true",
                   help="check only what `joulepick own-tasks` needs: the energy source, the model server and the power "
                        "source, without EvalPlus. Exit status 0 when that mode can run")
    d.add_argument("--base-url", metavar="URL",
                   help="with --own-tasks: check the server of `own-tasks --api openai` at this address instead of Ollama")
    d.add_argument("--host")
    d.add_argument("--energy", choices=["auto", "macmon", "nvml"], default="auto")
    d.add_argument("--macmon", help="path to the macmon binary")
    d.add_argument("--interval-ms", type=int)
    d.set_defaults(fn=cmd_doctor)

    pc = sub.add_parser("p1-check", help="confirm joulepick reproduces the published results of the paper (P1, arXiv:2611.17605)")
    check = pc.add_mutually_exclusive_group()
    check.add_argument("--logs", help="the Zenodo package's results/ folder, to recompute energy from raw logs")
    check.add_argument("--json", action="store_true",
                       help="verify the bundled data and print the 24 model summaries and five budget comparisons as JSON")
    pc.set_defaults(fn=cmd_p1check)
    return p


def main(argv=None):
    if argv is None:                           # the command line gets a sentence, a caller in Python the exception
        from .scoring import EvalPlusMissing
        try:
            return main(sys.argv[1:])
        except EvalPlusMissing as e:
            print(f"joulepick: {e}", file=sys.stderr)
            return 1
    argv = list(argv)
    if argv[:1] == ["own-tasks"]:              # its own parser, so the existing help pages stay as they are
        from .owntasks import main as own_tasks
        return own_tasks(argv[1:])
    a = parser().parse_args(argv)
    folder = a.out if a.cmd == "run" else getattr(a, "run_dir", None)
    from .ownchecks import is_own_tasks_folder
    if folder is not None and is_own_tasks_folder(folder):
        print(f"{a.cmd}: this folder holds a run on own tasks, not a benchmark run. See its results/own_tasks_report.md, "
              "or repeat the own-tasks command to write the report again.", file=sys.stderr)
        return 2
    if a.cmd in ("run", "report", "repeat-report"):
        if a.budgets is None:
            a.budgets = DEFAULT_BUDGETS_GB
        if any(not math.isfinite(b) or b <= 0 for b in a.budgets) or len(set(a.budgets)) != len(a.budgets):
            print("--budgets requires distinct positive finite values in decimal GB.", file=sys.stderr)
            return 2
    if getattr(a, "mock", None) and not a.models:
        a.models = []
    if a.cmd == "run":
        if a.defer_scoring and a.repeats < 2:
            raise SystemExit("--defer-scoring requires --repeats 2 or more")
        if a.repeats < 1:
            raise SystemExit("--repeats must be 1 or more")
        if a.interval_ms is not None and a.interval_ms <= 0:
            raise SystemExit("--interval-ms must be above 0")
        if a.cooldown_s < 0:
            raise SystemExit("--cooldown-s cannot be negative")
        if not a.mock and a.idle_s < 5:
            raise SystemExit("--idle-s must be at least 5 seconds: the idle baseline needs enough samples")
        if a.mock:
            a.cooldown_s = min(a.cooldown_s, 0.5) if a.cooldown_s == 30.0 else a.cooldown_s
            a.idle_s = min(a.idle_s, 1.0) if a.idle_s == 30.0 else a.idle_s
            a.retry_wait_s = 0.2
    if getattr(a, "base_url", None) and (not a.own_tasks or a.host):
        print("doctor: --base-url needs --own-tasks and replaces --host", file=sys.stderr)
        return 2
    try:
        return a.fn(a)
    except KeyboardInterrupt:
        if getattr(a, "fresh_output", None) is not None:
            print("\nExport interrupted. Ignore this attempt and retry with a new path.", file=sys.stderr)
            return 130
        print("\nstopped. Run the same command again to continue; finished files are kept.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
