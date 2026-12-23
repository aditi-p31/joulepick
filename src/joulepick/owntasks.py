"""`joulepick own-tasks`: energy per solved task on tasks the user brings (docs/own-tasks-reference.md).

The user gives a JSONL file with an id and a prompt per line, and a check that decides pass or fail for one
answer: a command of their own or a built-in match (ownchecks.py). The measurement (idle window, warm load,
energy log, per-task windows) and the energy analysis are the ones `joulepick run` uses. Only the source of
the prompts and the verdicts differ. EvalPlus is not imported.

The run folder has the layout of `joulepick run`, with "own_tasks" in session.json and the dataset name
"own-tasks" in every file name and row. The result files start with own_tasks_ and say that the figures
are not a benchmark score.

A verdict belongs to the check that made it. session.json names the check, every verdict row carries its id,
and summarize() stops when the two differ. apply_check() is the only place that writes verdicts.
"""
import argparse
import bisect
import csv
import glob
import io
import json
import math
import os
import platform
import re
import shlex
import signal
import sys
import threading
import time

from . import __version__
from . import analyze as A
from . import power as P
from . import report as R
from . import runner
from . import select as S
from .energy import assign, read_jsonl, windows
from .ollama import Ollama, OllamaError, normalize
from .ownchecks import MATCHES, BadInput, Check, describe, escaped, load_tasks, printable, short, valid_record
from .ownserver import OpenAIClient, base_url, named_sizes, no_list

DATASET = "own-tasks"
SCHEMA, SCHEMA_VERSION = "joulepick-own-tasks", 1
NOT_A_BENCHMARK = ("These are the user's own tasks and the user's own check. The figures are not a HumanEval+, "
                   "MBPP+ or other benchmark score and cannot be compared with the paper or with runs on other tasks.")
SIMULATED = "SIMULATED (--mock): a stand-in server and a simulated meter. Not a measurement."
DEFAULTS = {"max_tokens": 768, "num_ctx": 2048, "seed": 42}
REQUEST_TIMEOUT_S, REQUEST_TIMEOUT_MAX_S = 600.0, 86400.0
NO_DECISION = 3                                    # exit status of --require-decision
EARLIER = "earlier_verdicts"
log = runner.log


class Stopped(KeyboardInterrupt):
    """SIGTERM or SIGHUP, handled like Ctrl-C: a running check is killed and its folder removed."""


def stop_on_signals():
    """Raise Stopped on SIGTERM and SIGHUP. Returns the old handlers. A signal that is already handled or
    ignored (nohup) is left alone."""
    old = {}

    def stop(signum, frame):
        for s in old:
            signal.signal(s, signal.SIG_IGN)       # a second signal must not interrupt the cleanup
        raise Stopped(signum)
    if threading.current_thread() is threading.main_thread():
        for s in (signal.SIGTERM, signal.SIGHUP):
            if signal.getsignal(s) == signal.SIG_DFL:
                old[s] = signal.SIG_DFL
                signal.signal(s, stop)
    return old


# ----------------------------------------------------------------- measuring

class PromptClient(Ollama):
    """Sends the user's prompt as it is written. `joulepick run` puts the paper's instruction around it.
    Decoding options, timing and the checks on the reply are those of Ollama.chat."""

    def chat(self, model, prompt, *args, **kw):
        self.prompt = prompt
        return super().chat(model, prompt, *args, **kw)

    def api(self, path, payload=None, timeout=None):
        if path == "/api/chat":
            payload = dict(payload, messages=[{"role": "user", "content": self.prompt}])
        return super().api(path, payload, timeout)


class MockClient(Ollama):
    """--mock only. MockOllama reads the paper's prompt format and answers in a code block; take it off."""

    def api(self, path, payload=None, timeout=None):
        r = super().api(path, payload, timeout)
        if path == "/api/chat":
            text = r["message"]["content"]
            r["message"]["content"] = text[len("```python\n"):-len("\n```")]
        return r


class Prompts:
    """What runner.run_block asks its scorer for."""

    def __init__(self, tasks):
        self.by_id = {t["id"]: t["prompt"] for t in tasks}

    def prompt(self, ds, task_id):
        return self.by_id[task_id]


def power_source(args):
    """"mains" or "battery" on a Mac. None: simulated, not a Mac, or it could not be read."""
    if args.mock or platform.system() != "Darwin":
        return None
    return {True: "mains", False: "battery"}.get(runner.mac_on_ac())


def doctor_command(args):
    """`joulepick doctor` for this mode, with the options this command was given."""
    given = [(k, getattr(args, k, None)) for k in ("energy", "macmon", "interval_ms", "host", "base_url")]
    return "joulepick doctor --own-tasks" + "".join(
        f" --{k.replace('_', '-')} {shlex.quote(str(v))}" for k, v in given if v not in (None, "auto"))


def preflight(client, sampler, models, args, old=None, sizes=None):
    """The checks of runner.preflight that do not involve EvalPlus. Returns session fields.
    sizes: {model: GB or None} as the user wrote them, for --api openai."""
    try:
        version, have = client.version(), client.tags()
    except OllamaError as e:
        raise SystemExit(f"{no_list(client, e, 'Ollama' if sizes is None else 'The server')}.\n{e}")
    missing = [m for m in models if m not in have]
    if missing and sizes is not None:
        raise SystemExit(f"the server at {client.host} does not list {', '.join(missing)}. "
                         f"It lists: {', '.join(have) or 'nothing'}")
    if missing:
        raise SystemExit("These models are not on this machine:\n" + "\n".join(f"  ollama pull {m}" for m in missing)
                         + "\nown-tasks downloads no model; pull them first.")
    try:
        sampler.check()
    except P.SamplerError as e:
        raise SystemExit(f"energy source: {e}")
    runner.check_power_source(args)
    log(f"energy source check: {runner.live_probe(sampler, 0.5 if args.mock else 2.5)}")
    warn = []
    if platform.system() == "Darwin" and not args.mock and runner.mac_low_power():
        warn.append("Low Power Mode is on; it slows the machine and changes energy")
    if old and old.get("ollama_version") != version:
        warn.append(f"ollama_version changed between sessions of this run: {old.get('ollama_version')} then {version}")
    now = {"python": sys.version.split()[0], "platform": platform.platform()}
    warn += [f"{k} changed between sessions of this run: {old.get(k)} then {v}" for k, v in now.items()
             if old and old.get(k) != v]
    if sizes is not None:
        warn.append("JoulePick does not ask this server to unload a model, so a model that stays loaded is part of the "
                    "idle baseline and can slow the next one")
        if sampler.kind == "counter":
            warn.append("with --api openai JoulePick cannot tell whether a model is fully on the GPU, and this meter sees "
                        "only the GPU. So every file gets a flag, and --budget-gb names no file")
    seen = {}
    for m in models:
        d = have[m].get("digest")
        if d and d in seen:
            warn.append(f"{m} and {seen[d]} are the same file (same digest), measured twice")
        seen.setdefault(d, m)
    files = {m: {"size_bytes": have[m]["size"], "digest": have[m]["digest"], "details": have[m].get("details"),
                 "listed_gb": S.listed_gb(have[m]["size"]) if sizes is None else sizes[m]} for m in models}
    return {"tool": "joulepick", "tool_version": __version__, "python": sys.version.split()[0],
            "platform": platform.platform(), "machine": platform.machine(), "ram_bytes": runner.ram_bytes(),
            "ollama_host": client.host, "ollama_version": version, "evalplus_version": None, "warnings": warn,
            "files": files}


def read_block(bdir):
    try:
        b = A.read_json(os.path.join(bdir, "block.json"))
    except (ValueError, RecursionError) as e:
        raise SystemExit(f"{os.path.join(bdir, 'block.json')} is damaged ({type(e).__name__}). Delete the folder {bdir} and "
                         "run the same command again, without --rescore, to measure this model again")
    return b if isinstance(b, dict) else {}


def is_measured(bdir, session, tag):
    b = read_block(bdir)
    return b.get("complete") is True and b.get("digest") == session["files"][tag]["digest"]


def verdict_path(bdir, tag):
    return os.path.join(bdir, f"{A.slug(tag)}.{DATASET}.serial.jsonl")


def saved_answers(bdir, tag, tasks):
    """{task id: answer} of a finished block, or stop: a damaged block must not become a solved count."""
    path = os.path.join(bdir, f"{A.slug(tag)}.{DATASET}.samples.jsonl")
    try:
        rows = read_jsonl(path)
        out = {r["task_id"]: r["solution"] for r in rows}
        good = len(out) == len(rows) and set(out) == {t["id"] for t in tasks} \
            and all(isinstance(x, str) for x in out.values())
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        good = False
    if not good:
        raise SystemExit(f"the saved answers of {tag} are damaged: {path} does not hold one answer per task. Delete the "
                         f"folder {bdir} and run the same command again, without --rescore, to measure this model again")
    return out


def saved_verdicts(todo):
    """Every verdict line of these models, as archive() keeps it."""
    rows = []
    for tag, bdir, _ in todo:
        path = verdict_path(bdir, tag)
        if os.path.exists(path):
            with open(path, encoding="utf-8", errors="replace") as f:
                for line in filter(str.strip, f):
                    try:
                        rows.append({"model": tag, "verdict": json.loads(line)})
                    except (ValueError, RecursionError):
                        rows.append({"model": tag, "unreadable_line": line.rstrip("\n")})
    return rows


def archive(run_dir, own, rows):
    """Keep the verdicts that are replaced: one file, the earlier check first, then every row as it was."""
    os.makedirs(os.path.join(run_dir, EARLIER), exist_ok=True)
    n = 1
    while os.path.exists(os.path.join(run_dir, EARLIER, f"{n:03d}.jsonl")):
        n += 1
    name = f"{EARLIER}/{n:03d}.jsonl"
    head = {"schema": SCHEMA + "-earlier-verdicts", "schema_version": SCHEMA_VERSION,
            "simulated": own["simulated"], "tasks_sha256": own["tasks_sha256"], "check": own["check"],
            "note": "A verdict whose check_id differs from the id of this check was made by a check before it."}
    write_text(os.path.join(run_dir, name), "".join(json.dumps(x) + "\n" for x in [head, *rows]))
    return name


def apply_check(run_dir, session, check, tasks, n_ref, rescore=False):
    """Check the saved answers of every finished model and write the verdicts.

    The new verdicts are complete before anything is replaced. When the check differs from the one session.json
    names, or on --rescore, the verdicts of all models in the folder are replaced and the earlier ones kept. They
    are also kept when the same check now gives another verdict: it can read files its command does not name. The
    order archive, session.json, verdicts means that a stop in between leaves rows with another check's id, never
    rows that pass for the new check. Such rows are in an archive already, under the check that made them."""
    own, old_check = session["own_tasks"], session["own_tasks"]["check"]
    same = old_check["id"] == check.record["id"]
    changed = rescore or not same
    todo, unfinished = [], False
    for bdir in sorted(glob.glob(os.path.join(glob.escape(run_dir), "blocks", "*"))):
        b = read_block(bdir)
        tag = b.get("tag")
        if b.get("complete") is True and isinstance(tag, str) and A.slug(tag) == os.path.basename(bdir) and (
                changed or tag in session["models_order"] and is_measured(bdir, session, tag)):
            todo.append((tag, bdir, saved_answers(bdir, tag, tasks)))
    if not todo:
        return False
    log("checking the saved answers ...")
    status = {}
    for tag, bdir, answers in todo:
        with open(verdict_path(bdir, tag) + ".new", "w") as f:
            for t in tasks:
                r = check.verdict(t, answers[t["id"]])
                status[tag, t["id"]] = r["status"]
                f.write(json.dumps({"task_id": t["id"], "dataset": DATASET, "pass": r["status"] == "pass",
                                    "base_status": r["status"], "plus_status": r["status"], "check": r,
                                    "check_id": check.record["id"]}) + "\n")
    rows, before, archived = [], {}, [c["check"]["id"] for c in own["earlier_checks"]]
    for x in saved_verdicts(todo):
        v = x["verdict"] if isinstance(x.get("verdict"), dict) else {}
        if v.get("check_id") == old_check["id"] or v.get("check_id") not in archived:
            rows.append(x)
        else:
            unfinished = True                  # an earlier replacement was stopped, and this row is archived already
        if v.get("check_id") == check.record["id"]:
            before[x["model"], str(v.get("task_id"))] = v.get("base_status")
    differ = sum(1 for k, s in status.items() if before.get(k, s) != s) if same else 0
    now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    last = own["earlier_checks"][-1] if own["earlier_checks"] else {}
    # repeats: a stopped replacement is completed (its verdicts are archived), or a rescore is run again with the same
    # check and the same result. The last entry of earlier_checks then stays the one the report names.
    repeats = rescore and (unfinished and (same or not rows) or same and last.get("replaced_by") == "--rescore")
    if rows and (differ or changed and not repeats):
        name = archive(run_dir, own, rows)
        own["earlier_checks"].append({"check": old_check, "verdicts": name, "replaced_by": "--rescore" if rescore else
                                      "the same check, run again" if same else "an edited check file", "at": now,
                                      "same_check_changed": differ})
        log(f"earlier verdicts kept in {os.path.join(run_dir, name)}")
    elif repeats:
        last.update(replaced_by="--rescore", at=now)
    own.update(check=check.record, reference_answers_checked=n_ref)
    runner.write_json(os.path.join(run_dir, "session.json"), session)
    for tag, bdir, _ in todo:
        os.replace(verdict_path(bdir, tag) + ".new", verdict_path(bdir, tag))
    return True


def open_folder(args, sha):
    """session.json of an own-tasks run in this folder, None for a new folder, or stop."""
    sp = os.path.join(args.out, "session.json")
    try:
        old = A.read_json(sp)
    except (ValueError, RecursionError):
        old = None
    if not os.path.exists(sp) and not os.path.isdir(os.path.join(args.out, "blocks")):
        return None
    own = old.get("own_tasks") if isinstance(old, dict) else None
    if not (isinstance(own, dict) and own.get("schema") == SCHEMA and own.get("schema_version") == SCHEMA_VERSION
            and old.get("tool_version") == __version__ and valid_record(own.get("check"))
            and isinstance(own.get("server_reported_fingerprints") or {}, dict)
            and isinstance(own.get("power_source") or {}, dict)
            and isinstance(own.get("earlier_checks"), list) and isinstance(old.get("settings"), dict)
            and all(isinstance(c, dict) and valid_record(c.get("check")) for c in own["earlier_checks"])
            and isinstance(old.get("sampler"), dict) and isinstance(old.get("models_order"), list)
            and isinstance(old.get("files"), dict)):
        raise SystemExit(f"{args.out} holds another kind of run, a damaged one, or one from another JoulePick version; "
                         "use a new --out folder")
    if own.get("simulated") is not (old["sampler"].get("source") == "mock"):
        kinds = ("measured", "simulated (--mock)")
        raise SystemExit(f"{args.out}: session.json contradicts itself. By its meter the folder holds a "
                         f"{kinds[old['sampler'].get('source') == 'mock']} run, and by its field own_tasks.simulated it does "
                         "not. It was changed after the run; use a new --out folder")
    if own.get("tasks_sha256") != sha:
        raise SystemExit(f"{args.out} holds a run with another tasks file (SHA-256 {str(own.get('tasks_sha256'))[:12]} "
                         f"then, {sha[:12]} now); use a new --out folder")
    return old


def same_or_stop(args, then, now):
    diff = [f"{k}: {then.get(k)} then, {now.get(k)} now" for k in sorted({*then, *now}) if then.get(k) != now.get(k)]
    if diff:
        raise SystemExit(f"{args.out} holds a run with other settings or another energy source ({'; '.join(diff)}); "
                         "use a new --out folder")


def same_check_or_stop(args, old, check):
    then = old["own_tasks"]["check"]
    if not check.same_request(then):
        raise SystemExit(f"{args.out} was checked with another check:\n  then: {short(then)}\n  now:  {short(check.record)}\n"
                         "Use a new --out folder to measure again, or add --rescore to keep the saved answers and the "
                         "measured energy and check every saved answer with the new check. With --rescore leave out the "
                         "model names and the options of the meter and the server")


def run(args):
    tasks, sha = load_tasks(args.tasks)
    if args.min_solved and args.min_solved > len(tasks):
        raise BadInput(f"--min-solved {args.min_solved} is more than the {len(tasks)} tasks")
    check = Check(args.check, args.match, args.check_timeout, tasks, sha)
    if args.rescore and not os.path.exists(os.path.join(args.out, "session.json")):
        raise BadInput(f"--rescore: {args.out} holds no run")
    n_ref = check.try_references(tasks, log)
    os.makedirs(args.out, exist_ok=True)
    lock = runner.Lock(os.path.join(args.out, ".lock"))
    try:
        old = open_folder(args, sha)
        if args.rescore:
            return rescore(args, tasks, check, n_ref, old)
        return measure(args, tasks, sha, check, n_ref, old)
    finally:
        # The report is written under the lock, so a second process cannot replace verdicts while it is read.
        lock.release()


def rescore(args, tasks, check, n_ref, session):
    simulated = session["sampler"].get("source") == "mock"
    if args.mock and not simulated:
        raise SystemExit(f"{args.out} holds a measured run, not a simulated one; leave out --mock")
    if simulated:
        log(SIMULATED)
    given = {k: getattr(args, k) for k in (*DEFAULTS, "idle_s", "cooldown_s") if getattr(args, k) is not None}
    same_or_stop(args, {k: session["settings"].get(k) for k in given}, given)
    log("--rescore: the energy is not measured again")
    if not apply_check(args.out, session, check, tasks, n_ref, rescore=True):
        raise SystemExit(f"{args.out} holds no finished model, so there is nothing to check")
    return write_results(args.out, tasks, args)


def measure(args, tasks, sha, check, n_ref, old):
    task_list = [(DATASET, t["id"]) for t in tasks]
    mock = awake = stop = sizes = None
    if old:
        same_check_or_stop(args, old, check)
    try:
        if args.mock:
            from .mockollama import MockOllama
            log(SIMULATED)
            busy = P.Busy()
            mock = MockOllama(busy, {t["prompt"]: (t["id"], t["reference"]) for t in tasks if "reference" in t},
                              {}).start()
            client, sampler = MockClient(mock.host), P.MockSampler(busy)
            models = [normalize(m) for m in (args.models or list(mock.models))]
        else:
            if args.api == "openai":
                sizes = named_sizes(args.models)
                client, models = OpenAIClient(args.base_url), list(sizes)
            else:
                client, models = PromptClient(args.host), [normalize(m) for m in args.models]
            try:
                sampler = P.build(args.energy, args.interval_ms, args.macmon)
            except P.SamplerError as e:
                raise SystemExit(f"energy source: {e}")
        client.request_timeout = args.request_timeout
        client.timeout_hint = (f". No reply came within {args.request_timeout:g} s. --request-timeout SECONDS sets another "
                               "limit, and the finished files of the folder are kept")
        if len(set(models)) != len(models):
            raise SystemExit("a model is named twice")
        if len({A.slug(m).casefold() for m in models}) != len(models):     # most disks of a Mac ignore the case
            raise SystemExit("two of these model names would share one folder; measure them in separate --out folders or "
                             "under other names")
        for m in models:
            bdir = runner.block_dir(args.out, m, 1)
            held = read_block(bdir).get("tag")
            if not held and os.path.isdir(bdir) and os.path.basename(bdir) not in os.listdir(os.path.dirname(bdir)):
                held = "a model with the same name in other letter case"
            if held not in (None, m):
                raise SystemExit(f"{args.out} already holds {held}, and {m} would use the same folder in it; measure "
                                 f"{m} in a new --out folder")
        settings = {"suite": DATASET, "datasets": [DATASET], "limit": 0, "n_tasks": len(tasks), "api": args.api,
                    "base_url": client.host if sizes is not None else None,
                    "max_tokens": args.max_tokens, "num_ctx": args.num_ctx, "seed": args.seed,
                    "idle_s": args.idle_s, "cooldown_s": args.cooldown_s}
        meter = {"energy source": sampler.name, "meter kind": sampler.kind,
                 "interval_ms": runner.sampler_interval_ms(sampler)}
        if old:
            osm = old["sampler"]
            if (osm.get("source") == "mock") != bool(args.mock):
                kinds = ("simulated (--mock)", "measured")
                raise SystemExit(f"{args.out} holds a {kinds[bool(args.mock)]} run, and this one is "
                                 f"{kinds[not args.mock]}; use a new folder, for example "
                                 f"--out {shlex.quote(args.out.rstrip('/') + '-2')}")
            same_or_stop(args, dict(old["settings"], **{"energy source": osm.get("source"), "meter kind": osm.get("kind"),
                                                        "interval_ms": osm.get("interval_ms")}), dict(settings, **meter))
        session = preflight(client, sampler, models, args, old, sizes)
        session["warnings"] = list(dict.fromkeys(((old or {}).get("warnings") or []) + session["warnings"]))
        for w in session["warnings"]:
            log(f"warning: {w}")
        # Until apply_check() has run, session.json names the check that made the verdicts in the folder.
        before = old["own_tasks"] if old else {"check": check.record, "earlier_checks": []}
        session.update(
            sampler=dict(sampler.describe(), kind=sampler.kind), settings=settings, dataset_hashes={DATASET: sha},
            models_order=models, reference=models[0], repeats=1, analysis={"rule": "dt", "idle": "pooled"},
            started_at=(old or {}).get("started_at") or time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            own_tasks={"schema": SCHEMA, "schema_version": SCHEMA_VERSION, "statement": NOT_A_BENCHMARK,
                       "simulated": bool(args.mock), "tasks_file": os.path.basename(args.tasks), "tasks_sha256": sha,
                       "n_tasks": len(tasks), "reference_answers_checked": n_ref, "check": before["check"],
                       "earlier_checks": before["earlier_checks"]})
        # {model: what the Mac ran on before and after its tasks}. A model measured earlier keeps its entry.
        power = session["own_tasks"]["power_source"] = dict(before.get("power_source") or {})
        if sizes is not None:                      # {model: every value its replies carried, None for none}
            said = session["own_tasks"]["server_reported_fingerprints"] = dict(before.get("server_reported_fingerprints") or {})
        runner.write_json(os.path.join(args.out, "session.json"), session)
        if not args.mock:
            awake = runner.keep_awake()
        log(f"{len(models)} files x {len(tasks)} own tasks")
        for k, tag in enumerate(models, 1):
            bdir, gb = runner.block_dir(args.out, tag, 1), session["files"][tag]["listed_gb"]
            if is_measured(bdir, session, tag):
                log(f"[{k}/{len(models)}] {tag}: already measured, skipped")
                b = read_block(bdir)
                if sizes is not None and b.get("listed_gb") != gb:         # the user's own figure, given later
                    runner.write_json(os.path.join(bdir, "block.json"), dict(b, listed_gb=gb))
                continue
            log(f"[{k}/{len(models)}] {tag} ({'no listed size' if gb is None else f'{gb:.3g} GB listed'})")
            try:
                runner.check_power_source(args)
                if sizes is not None:
                    client.fingerprints = []
                power[tag] = {"before": power_source(args), "after": None}
                runner.write_json(os.path.join(args.out, "session.json"), session)
                runner.run_block(client, sampler, Prompts(tasks), tag, task_list, bdir, session, args)
                power[tag]["after"] = power_source(args)
                if sizes is not None:
                    said[tag] = client.fingerprints
                runner.write_json(os.path.join(args.out, "session.json"), session)
            except SystemExit as e:                # finished files are still checked and reported below
                stop = SystemExit(str(e).replace("Ollama failed", "the server failed")) if sizes is not None else e
                break
    finally:
        if awake:
            awake.terminate()
            awake.wait()
        if mock:
            mock.stop()
    done = apply_check(args.out, session, check, tasks, n_ref)
    res = write_results(args.out, tasks, args) if done and any(
        is_measured(runner.block_dir(args.out, m, 1), session, m) for m in models) else None
    if stop:
        raise stop
    return res


# ----------------------------------------------------------------- results

def verdicts_of(run_dir, tag, check_id):
    """{task id: the check's result} or stop: a report never uses a verdict of another check."""
    path = verdict_path(runner.block_dir(run_dir, tag, 1), tag)
    rows = A.read_verdicts(path)
    if any(v.get("check_id") != check_id or not isinstance(v.get("check"), dict)
           or v["check"].get("status") != v.get("base_status") for v in rows):
        raise SystemExit(f"{path} holds verdicts that were not made by the check session.json names. "
                         "Run the own-tasks command again to check the saved answers")
    return {v["task_id"]: v["check"] for v in rows}


def server_line(said, tags):
    """What the replies said about the server behind --api openai, for the head of the report."""
    said = said or {}
    if not any(said.get(t) for t in tags):
        return "Server: no system_fingerprint was recorded for this run"
    seen = list(dict.fromkeys(x for t in tags for x in said.get(t) or []))
    if seen == [None]:
        return "Server: its replies carried no system_fingerprint, so this report cannot say which server it was"
    words = [escaped(x) if x else "none" for x in seen[:4]] + ([f"{len(seen) - 4} more"] if len(seen) > 4 else [])
    line = f"Server: system_fingerprint {', '.join(words)} (reported by the server in its replies, not checked)"
    lost = [t for t in tags if not said.get(t)]
    if lost:
        line += ". None was recorded for " + ", ".join(lost)
    if len(seen) > 1:
        line += (". It changed during the run, so the server or its settings may have changed, and the energy figures may "
                 "not belong to one server")
    return line


def battery_note(source):
    """The note for a model that was measured on battery power, as a list. source: its entry in power_source."""
    when = [k for k in ("before", "after") if (source or {}).get(k) == "battery"]
    return [f"the computer was on battery power {' and '.join(when)} the tasks of this model. That changes the power it "
            "draws, so do not compare these figures with a measurement on mains power"] if when else []


def environment(sess, simulated):
    """The machine and the programs, from session.json: what a reader of a shared result needs. No host name, user or path."""
    server = "stand-in (--mock)" if simulated else "Ollama"
    if sess["settings"].get("api") == "openai":
        server = "a server with the OpenAI chat completions interface"
    return {"platform": sess.get("platform"), "machine": sess.get("machine"), "python": sess.get("python"),
            "ram_bytes": sess.get("ram_bytes"),
            "model_server": {"name": server, "version": sess.get("ollama_version")},
            "meter": {k: sess["sampler"].get(k) for k in ("source", "version", "kind")}}


def run_line(r):
    """When, with which version and on what a run was made, for the head of the report."""
    e = r["environment"]
    ram, server = e["ram_bytes"], e["model_server"]
    parts = [f"on {e['platform']}", f"{ram / 2 ** 30:.3g} GiB memory" if type(ram) is int else "memory not known",
             f"Python {e['python']}"]
    if not r["simulated"] and r["settings"].get("api") != "openai":        # the Server line has the other server
        parts.append(f"{server['name']} {server['version'] or '(version not known)'}")
    return "Run: " + escaped(f"started {r['started_at']} with JoulePick {r['tool_version']} " + ", ".join(parts))


def reading_counts(run_dir, tag, kind, mets):
    """({task id: meter readings in its window}, readings between the first and the last task that are in no window).
    Power readings are assigned by the released rule (energy.assign), as for the joules."""
    path = os.path.join(runner.block_dir(run_dir, tag, 1), "power.jsonl")
    if kind == "power":
        power = A.load_power_log(path)[0]
        times, counts = [t for t, _ in power], {tid: len(ii) for tid, ii in assign(power, mets)[0].items()}
    else:
        times = A.load_counter(path)[0].raw_t
        counts = {tid: bisect.bisect_right(times, z) - bisect.bisect_left(times, a) for tid, a, z in windows(mets)}
    ws = windows(mets)
    span = bisect.bisect_right(times, max(z for _, _, z in ws)) - bisect.bisect_left(times, min(a for _, a, _ in ws))
    return counts, max(0, span - sum(counts.values()))


def reading_note(kind, tasks, unread, readings, outside):
    """The note for a file with tasks that no meter reading fell into."""
    out = f"{unread} of {tasks} tasks ({100 * unread / tasks:.0f}%) had no meter reading of their own, "
    if kind == "power":
        out += ("so their 0 J is not a measurement. A reading counts in full for the task in which it is taken, so the energy "
                "of a short task goes to a later task, or to none after the last reading. ")
    else:
        out += "so their joules are interpolated between two readings and are not a measurement of the task. "
    out += f"Joules per task and the 95% interval are rough. The energy of the file rests on {readings} readings in all"
    out += ", which is few, so it is rough too" if readings < A.MIN_SAMPLES_FOR_TOL else ""
    if outside and kind == "power":
        out += f". {outside} more fell between two tasks and are not counted, so the energy of the file is counted too low"
    return out + ". Use longer tasks"


def mostly_unread(f):
    return 2 * f.get("tasks_without_reading", 0) > f.get("tasks", 0)


NOT_QUIET = "the idle window before this file was not quiet"


def quiet_notes(res, tag):
    """An idle window was not quiet when its readings spread by more than half of their median (analyze.py's
    noisy idle rule, power samples only) or when its power is more than 10% of the pooled baseline above the
    quietest window of the run (analyze.py's idle spread rule)."""
    out = []
    for n in res["files"][tag]["notes"]:
        m = re.search(r"noisy idle window \((.*?)\)", n)
        if m:
            out.append(m.group(1))
    mine, base = res["files"][tag]["block_idle_w"], res["idle_pooled_w"]
    low = min(f["block_idle_w"] for f in res["files"].values())
    if base > 0 and (mine - low) / base > A.IDLE_SPREAD_NOTE:
        out.append(f"{mine:.2f} W, and {low:.2f} W before the quietest file")
    return [f"{NOT_QUIET} ({'; '.join(out)}). Close other programs and run again "
            "in a new --out folder"] if out else []


def not_apart(res, a, b):
    """None when the run can tell two files apart on J/solved, else the interval in words. The later file is divided
    by the earlier one, as in the ratio column, so the two never disagree."""
    order = list(res["per_task"])
    a, b = sorted((a, b), key=order.index)
    ci = A.bootstrap_ratio(res["per_task"], b, a)
    if ci is None:
        return f"{b} against {a} (no interval, too few tasks or solved tasks)"
    return f"{b} against {a} (95% interval of the ratio {ci[0]:.2f} to {ci[1]:.2f})" if ci[0] <= 1 <= ci[1] else None


def own_idle(run_dir, res, budgets):
    """The same analysis with each file's own idle window as its baseline, or None when that gives nothing to compare.
    `joulepick run` makes this check for its picks too."""
    if len(res["summary"]) < 2:
        return None
    try:
        return A.analyze(run_dir, budgets=budgets, idle_mode="pooled" if res["idle_mode"] == "block" else "block",
                         sensitivity=False)
    except SystemExit:
        return None


def idle_note(res, alt, files, tag):
    """A file that this run calls cheaper or more expensive than the reference, although that turns around with the
    other idle baseline."""
    ci, ref = files[tag]["ratio_ci95"], res["reference"]
    if not alt or not ci or tag == ref or ci[0] <= 1 <= ci[1]:
        return []
    here, there = files[tag]["ratio_to_reference"], [alt["summary"].get(t, {}).get("jps", math.nan) for t in (tag, ref)]
    if not all(map(math.isfinite, there)) or (there[0] < there[1]) == (here < 1):
        return []
    words = f"{there[0] / there[1]:.2f}" if min(there) > 0 else "not defined"        # a counter can end below idle
    return [f"the idle power changed during the run, so it cannot show whether {tag} or {ref} uses less energy: the ratio is "
            f"{here:.2f} with one idle baseline for the whole run and {words} with the idle window before each file. Close "
            "other programs and run again in a new --out folder"]


def shared_notes(res, files):
    """Notes about the whole comparison: tasks that separate nothing, and pairs the run cannot tell apart."""
    out, tags = [], list(files)
    if len(tags) < 2:
        return out
    states = [[files[t]["per_task"][i]["verdict"] for t in tags] for i in range(files[tags[0]]["tasks"])]
    none = sum(1 for x in states if all(v in ("fail", "timeout") for v in x))
    every = sum(1 for x in states if all(v == "pass" for v in x))
    out.append(f"of {len(states)} tasks, {none} were solved by no model and {every} by every model. These tasks do not separate "
               "the files by tasks solved")
    known = [t for t in tags if files[t]["joules_per_solved_task"] is not None]
    if len(known) > 1 and len(states) < 10:
        out.append("fewer than 10 tasks: no 95% interval is computed, so this run cannot show that two files differ in "
                   "J/solved")
    elif len(known) > 1:
        close = [x for i, a in enumerate(known) for b in known[i + 1:] for x in [not_apart(res, a, b)] if x]
        if close:
            out.append("this run cannot tell these files apart on J/solved: " + "; ".join(close))
    return out


def strict_objection(files, enough, best, close, loud):
    """Require a supported energy comparison, leaving the original per-file estimates intact."""
    if len(enough) < 2:
        return "fewer than two eligible files to compare"
    for tag, s in enough.items():
        f = files[tag]
        if s["solves"] < A.MIN_SOLVES:
            return f"{tag} solved fewer than {A.MIN_SOLVES} tasks"
        if (f["meter_readings"] < A.MIN_SAMPLES_FOR_TOL or f["tasks_without_reading"]
                or 2 * sum(t["meter_readings"] == 1 for t in f["per_task"]) > f["tasks"]):
            return f"{tag} has insufficient meter readings"
        if tag in loud:
            return f"{tag} has an unsteady idle baseline"
    ties = [t for t in enough if t != best and math.isclose(enough[t]["jps"], enough[best]["jps"], rel_tol=1e-6)]
    unresolved = list(dict.fromkeys(ties + close))
    if unresolved:
        return f"no clear energy advantage for {best} over " + ", ".join(unresolved)
    return None


def decisions(res, files, min_solved, alt=None, strict=False):
    """One row per --budget-gb: the file with the lowest J/solved among those that fit and solved enough tasks.

    select.picks decides what fits, select.frontier (cheapest first) decides what is cheapest, and the pick, the
    label and the reasons to withhold are the released ones from analyze.py for the same budget. alt is the analysis
    with the other idle baseline: a decision that turns around with it is withheld."""
    summary, out = res["summary"], []
    sizes = {t: res["files"][t]["listed_gb"] for t in summary}
    for row in res["picks"]:
        gb = row["budget_gb"]
        fits = [t for t in summary if S.picks({t: summary[t]}, sizes, (gb,))[0]["pick"]]
        enough = {t: summary[t] for t in fits if summary[t]["solves"] >= min_solved}
        why = list(dict.fromkeys(row["not_valid_because"] + [t for t in fits if files[t]["warnings"]]))
        other = [t for t in why if t in summary and t not in fits]
        d = {"budget_gb": gb, "file": None, "withheld_because": None, "cautions": [], "files_that_fit": len(fits),
             "most_solved": row["pick"], "most_solved_label": row["label"]}
        out.append(d)
        if why:
            # A partial run cannot identify a winner, even by its solved count.
            d.update(most_solved=None, most_solved_label=None)
            d["withheld_because"] = "not valid: see flags (" + ", ".join(why) + ")" + "".join(
                f"; {t} is not among the files that fit, but it has answers without a verdict" for t in other)
            continue
        if not enough:
            d["withheld_because"] = f"no file that fits solved at least {min_solved} tasks" if fits else "no file fits"
            continue
        unread = {t: f"{files[t]['tasks_without_reading']} of {files[t]['tasks']} tasks" for t in fits
                  if files[t].get("tasks_without_reading")}
        if any(mostly_unread(files[t]) for t in fits):
            d["withheld_because"] = "more than half of the tasks had no meter reading of their own (" + ", ".join(
                f"{t}: {x}" for t, x in unread.items() if mostly_unread(files[t])) + ")"
            continue
        best = S.frontier(enough)[0]
        also = {t: alt["summary"][t] for t in enough if alt and t in alt["summary"]}
        turned = [t for t in also if best in also and also[t]["jps"] < also[best]["jps"] and not not_apart(res, best, t)]
        if turned:
            other = min(turned, key=lambda t: also[t]["jps"])
            d["withheld_because"] = (
                f"the idle power changed during the run and the cheapest file depends on it: {best} uses less energy than "
                f"{other} with one idle baseline for the whole run, and more with the idle window before each file. Close "
                "other programs and run again in a new --out folder")
            continue
        close = [t for t in enough if t != best and not_apart(res, best, t)]
        loud = [t for t in fits if any(n.startswith(NOT_QUIET) for n in files[t].get("notes", ()))]
        if strict:
            objection = strict_objection(files, enough, best, close, loud)
            if objection:
                d["withheld_because"] = "strict decision withheld because " + objection
                continue
        d["file"] = best
        mine, top = summary[best], row["pick"]
        if len(fits) == 1:
            d["cautions"].append("only file that fits")
        elif best == top:
            d["cautions"].append(f"it also solved the most tasks of the files that fit ({row['label']})")
        else:
            note = row["energy_note"]
            tail = "; the two are not separable on solves" if note and note["file"] == best else ""
            d["cautions"].append(f"{top} solved more tasks ({summary[top]['solves']} against {mine['solves']}) and is the "
                                 f"pick of the rule `joulepick run` uses, most tasks solved first{tail}")
        if mine["solves"] < A.MIN_SOLVES:
            d["cautions"].append(f"it rests on only {mine['solves']} solved tasks")
        if unread:
            d["cautions"].append("tasks without a meter reading of their own, so the energy is rough: "
                                 + ", ".join(f"{t} {x}" for t, x in unread.items()))
        if close:
            d["cautions"].append("this run cannot tell it apart on J/solved from " + ", ".join(close))
        if loud and len(fits) > 1:
            d["cautions"].append("another program may have been active in the idle window before " + ", ".join(loud)
                                 + ", so the energy figures of this run are less certain. See the notes")
    return out


def summarize(run_dir, tasks, budgets=(), min_solved=None, include_text=False, strict=False):
    """The own-tasks result as one JSON-safe dict, and the full analysis it comes from."""
    res = A.analyze(run_dir, budgets=budgets, sensitivity=False)
    alt = own_idle(run_dir, res, budgets)
    sess, own = res["session"], res["session"]["own_tasks"]
    step = (sess["sampler"].get("interval_ms") or 1000) / 1000.0
    simulated = sess["sampler"]["source"] == "mock" or own["simulated"] is not False
    files = {}
    for tag, s in res["summary"].items():
        checks = verdicts_of(run_dir, tag, own["check"]["id"])
        count = {k: sum(1 for c in checks.values() if c["status"] == k) for k in ("pass", "fail", "timeout", "error")}
        info, why = res["files"][tag], None
        warnings = [w.replace("Ollama did not report it", "JoulePick does not read it from this server")
                    if sess["settings"].get("api") == "openai" else w for w in info["warnings"]]
        notes = [n for n in info["notes"] if "noisy idle window" not in n]
        if info["solves_doubtful"]:
            why = f"the check gave no verdict on {count['error']} answers" if count["error"] else "verdicts are missing"
        elif not s["solves"]:
            why = "no task was solved"
        elif not s["energy_j"] > 0:
            why = "the energy of its tasks was not above idle"
            warnings.append(why)
        if count["error"]:
            first = next(t for t, c in checks.items() if c["status"] == "error")
            warnings = [w for w in warnings if not w.endswith("inconsistent scoring records")]   # said better below
            warnings.append(f"the check failed to give a verdict on {count['error']} answers, first {first!r}, "
                            f"exit code {checks[first]['exit_code']}. See the private verdicts in blocks/")
        if count["timeout"]:
            notes.append(f"{count['timeout']} checks ran past {own['check']['timeout_s']:g} s and count as not solved")
        tb = sum(1 for c in checks.values() if c["status"] == "fail" and c.get("traceback"))
        if tb:
            notes.append(f"{tb} failed checks printed a Python traceback. Python also exits with 1 when a script crashes, "
                         "so make sure the check itself did not crash")
        few = f"J/solve rests on only {s['solves']} solved tasks"            # the shared note, in this report's words
        notes = [n.replace("J/solve ", "J/solved ") if n == few else n for n in notes if n != few or not why]
        rows = {tid: v for (_, tid), v in res["per_task"][tag].items()}
        if sess["settings"].get("api") == "openai":
            # Older clients wrote the requested name as 'model' even when another backend answered.
            # The second field lets us distinguish these rows when resuming or rescoring a folder.
            if any(v["m"].get("model") != tag or v["m"].get("requested_model") != tag
                   or v["m"].get("role") != "assistant" for v in rows.values()):
                why = "the saved metrics do not confirm which model answered every task"
                warnings.append(why + ". Measure again in a new --out folder")
        ctx = sess["settings"]["num_ctx"]
        full = sum(1 for v in rows.values() if ctx and
                   (v["m"].get("prompt_eval_count") or 0) + (v["m"].get("eval_count") or 0) >= ctx)
        if full:
            notes.append(f"prompt plus answer filled the {ctx}-token context in {full} tasks, so "
                         "the prompt may have been cut; try a larger --num-ctx")
        n_samples = sum(v["m"]["wall_s"] for v in rows.values()) / step
        counts, outside = reading_counts(run_dir, tag, res["kind"], [v["m"] for v in rows.values()])
        readings, unread = sum(counts.values()), sum(1 for tid in rows if not counts.get(tid))
        if unread:
            notes.append(reading_note(res["kind"], len(rows), unread, readings, outside))
        elif n_samples < A.MIN_SAMPLES_FOR_TOL:
            notes.append(f"all tasks together last about {n_samples:.0f} meter readings, so the energy is rough; use more "
                         "or longer tasks")
        single = sum(1 for tid in rows if counts.get(tid) == 1)
        if not unread and 2 * single > len(rows):
            notes.append(f"{single} of {len(rows)} tasks had only one meter reading, so joules per task and the 95% "
                         "interval are rough")
        if not unread and outside and res["kind"] == "power":       # with unread tasks, reading_note says it
            notes.append(f"{outside} meter readings fell between two tasks and are not counted, so the energy of the "
                         "file is counted too low")
        notes += quiet_notes(res, tag)
        power = (own.get("power_source") or {}).get(tag)
        notes += battery_note(power)
        per_task = [{"id": t["id"], "verdict": {"error": "no verdict"}.get(checks[t["id"]]["status"], checks[t["id"]]["status"])
                     if t["id"] in checks else "no verdict", "seconds": rows[t["id"]]["m"]["wall_s"],
                     "joules": rows[t["id"]]["j"], "meter_readings": counts.get(t["id"], 0)} for t in tasks]
        if include_text:
            answers = saved_answers(runner.block_dir(run_dir, tag, 1), tag, tasks)
            for t, row in zip(tasks, per_task):
                row.update(prompt=t["prompt"], answer=answers[t["id"]])
        files[tag] = {"listed_gb": info["listed_gb"], "size_bytes": info["size_bytes"], "digest": info["digest"],
                      "power_source": power, "tasks": s["n"], "solved": s["solves"], "failed": count["fail"], "check_timeouts": count["timeout"],
                      "check_errors": count["error"], "meter_readings": readings, "tasks_without_reading": unread,
                      "energy_j": s["energy_j"],
                      "joules_per_solved_task": None if why else s["jps"], "undefined_because": why,
                      "ratio_to_reference": None, "ratio_ci95": None, "warnings": warnings, "notes": notes,
                      "per_task": per_task}
    ref = res["reference"]
    for tag, f in files.items():
        if f["joules_per_solved_task"] is not None and files[ref]["joules_per_solved_task"]:
            f["ratio_to_reference"], f["ratio_ci95"] = res["ratios"][tag], res["ratio_ci95"][tag]
    notes = res["notes"] + shared_notes(res, files) + sess["warnings"]
    notes += [x for tag in files for x in idle_note(res, alt, files, tag)]
    n_min = min_solved or own["n_tasks"] // 2 + 1
    no_size = [t for t in files if files[t]["listed_gb"] is None]
    if budgets and no_size:
        notes.append("no listed size was given for " + ", ".join(no_size) + ", so the budget lines leave it out")
    out = {"schema": SCHEMA, "schema_version": SCHEMA_VERSION, "simulated": simulated, "workload": DATASET,
           "is_benchmark_score": False, "statement": NOT_A_BENCHMARK, "tool_version": sess["tool_version"],
           "started_at": sess["started_at"], "environment": environment(sess, simulated), "tasks_file": own["tasks_file"], "tasks_sha256": own["tasks_sha256"],
           "n_tasks": own["n_tasks"], "check": own["check"], "reference_answers_checked": own["reference_answers_checked"],
           "earlier_checks": own["earlier_checks"],
           "same_check_changed": sum(c.get("same_check_changed") or 0 for c in own["earlier_checks"]
                                     if c["check"]["id"] == own["check"]["id"]),
           "settings": sess["settings"],
           "energy": dict({k: v for k, v in sess["sampler"].items() if k != "binary"}, csv_scope=R.scope_of(res)),
           "server_reported_fingerprints": own.get("server_reported_fingerprints"),
           "energy_rule": res["rule"], "idle_rule": res["idle_mode"], "idle_w": res["idle_pooled_w"], "reference": ref,
           "files": files, "excluded": res["excluded"], "notes": notes, "min_solved": n_min if budgets else None,
           "strict_decision": strict, "budgets": decisions(res, files, n_min, alt, strict)}
    return R.json_safe(out)


SAME_NOTE = (
    (re.compile(r"J/solved rests on only (\d+) solved tasks"), "J/solved rests on only a few solved tasks: {}"),
    (re.compile(r"all tasks together last about (\d+) meter readings, so the energy is rough; use more or longer tasks"),
     "the energy is rough, use more or longer tasks. Meter readings of all tasks together: {}"),
)


def folded_notes(files):
    """The notes of the files for the text report. A note that several files share is one line with one number per file."""
    out = []
    for pattern, line in SAME_NOTE:
        hits = [(t, m.group(1)) for t, f in files.items() for m in map(pattern.fullmatch, f["notes"]) if m]
        if len(hits) > 1:
            out.append(line.format(", ".join(f"{t} {n}" for t, n in hits)))
        else:
            out += [f"{t}: {n}" for t, f in files.items() for n in f["notes"] if pattern.fullmatch(n)]
    return out + [f"{t}: {n}" for t, f in files.items() for n in f["notes"] if not any(p.fullmatch(n) for p, _ in SAME_NOTE)]


def text_report(r):
    rows, sim = [], " (simulated)" if r["simulated"] else ""
    for tag, f in sorted(r["files"].items(), key=lambda kv: (kv[1]["listed_gb"] or 0, kv[0])):
        ci, ratio = f["ratio_ci95"], f["ratio_to_reference"]
        solved = f"{f['solved']}/{f['tasks']}" + (f", {f['check_errors']} no verdict" if f["check_errors"] else "")
        star = "*" if f["tasks_without_reading"] else ""
        both = "*" if star or r["files"][r["reference"]]["tasks_without_reading"] else ""
        rows.append([tag, R.gb(f["listed_gb"]), solved, R.fmt_j(f["energy_j"]) + star,
                     "undefined" if f["undefined_because"] else R.fmt_j(f["joules_per_solved_task"]) + star,
                     "-" if ratio is None else f"{ratio:.2f}{both}", f"{ci[0]:.2f} to {ci[1]:.2f}{both}" if ci else "-"])
    short_ = [f"{t}: {f['tasks_without_reading']} of {f['tasks']}" for t, f in r["files"].items() if f["tasks_without_reading"]]
    out = ["joulepick: energy per solved task on YOUR OWN TASKS (not a benchmark score)", ""]
    if r["simulated"]:
        out += [SIMULATED, ""]
    out += [run_line(r), f"Tasks: {r['n_tasks']} from {printable(r['tasks_file'])} (sha256 {r['tasks_sha256'][:12]})",
            f"Solved: {describe(r['check'])}"]
    last = [c for c in r["earlier_checks"] if c["replaced_by"] == "--rescore"][-1:]
    for c in last:
        out.append(f"Rescored on {c['at']}: the saved answers were checked again and the energy was not measured again. "
                   f"Before: {short(c['check'])}. Its verdicts are in {c['verdicts']}")
    for c in [c for c in r["earlier_checks"] if c.get("same_check_changed") and c["check"]["id"] == r["check"]["id"]][-1:]:
        out.append(f"{c['same_check_changed']} verdicts changed when the same check ran again. A file that the check reads "
                   f"and its command does not name may have changed. The verdicts before are in {c['verdicts']}")
    out += [f"Energy: {r['energy']['source']} ({r['energy']['scope']}), idle baseline {r['idle_w']:.2f} W subtracted, "
            f"rule {r['energy_rule']}",
            *([server_line(r["server_reported_fingerprints"], list(r["files"]))] if r["settings"].get("api") == "openai"
              else []), "",
            R.table(rows, ["file", "listed GB", "solved", "energy J" + sim, "J/solved" + sim, f"vs {r['reference']}",
                           "95% CI"]),
            *(["* rough: tasks without a meter reading of their own (" + ", ".join(short_) + "). See the notes."] if short_
              else []), "",
            "J/solved: energy of all tasks, failed ones included, divided by the tasks solved.",
            "The time and energy of the check are not counted.", NOT_A_BENCHMARK]
    if r["budgets"]:
        out += ["", f"Decision per listed-size budget{sim}: the lowest J/solved among the files that fit and solved at least "
                    f"{r['min_solved']} of {r['n_tasks']} tasks."]
        if r.get("strict_decision"):
            out.append("Strict mode requires a clear energy advantage over every other eligible file.")
        for d in r["budgets"]:
            f = r["files"].get(d["file"])
            out.append(f"  {R.budget_text(d['budget_gb'])} GB: " + (
                f"{d['file']}, {R.fmt_j(f['joules_per_solved_task'])}{'*' if f['tasks_without_reading'] else ''} J/solved{sim}, {f['solved']}/{f['tasks']} solved" if f
                else f"no decision, {d['withheld_because']}"))
            out += [f"    - {c}" for c in d["cautions"]]
        out.append("Rounded decimal GB can hide extra file bytes. Check disk and memory limits separately.")
    und = [f"  - {t}: J/solved is undefined, {f['undefined_because']}" for t, f in r["files"].items()
           if f["undefined_because"]]
    flags = [f"  - {t}: {w}" for t, f in r["files"].items() for w in f["warnings"]]
    for title, lines in (
            ("Undefined:", und),
            ("Excluded files:", [f"  - {t}: {'; '.join(why)}" for t, why in r["excluded"].items()]),
            ("Flags (the figures of a flagged file may be wrong):", flags),
            ("Notes:", [f"  - {n}" for n in r["notes"]]
             + [f"  - {n}" for n in folded_notes(r["files"])])):
        if lines:
            out += ["", title] + lines
    return "\n".join(out)


CSV_COLS = ["schema", "schema_version", "simulated", "config", "dataset", "task_id", "verdict", "seconds", "joules",
            "energy_source", "energy_scope", "energy_rule", "idle_rule", "tasks_sha256", "check", "check_id",
            "same_check_changed", "max_tokens", "num_ctx", "seed", "file_listed_gb", "file_tasks", "file_solved", "file_energy_j",
            "file_joules_per_solved_task", "file_ratio_to_reference", "meter_readings", "no_meter_reading"]


def csv_text(r, include_text):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(CSV_COLS + (["prompt", "answer"] if include_text else []))
    blank = lambda x: "" if x is None else x  # noqa: E731
    for tag, f in r["files"].items():
        for t in f["per_task"]:
            row = [r["schema"], r["schema_version"], int(r["simulated"]), tag, DATASET, t["id"], t["verdict"], t["seconds"],
                   f"{t['joules']:.6f}", r["energy"]["source"], r["energy"]["csv_scope"], r["energy_rule"], r["idle_rule"],
                   r["tasks_sha256"], short(r["check"]), r["check"]["id"], r["same_check_changed"],
                   *(blank(r["settings"][k]) for k in ("max_tokens", "num_ctx", "seed")), blank(f["listed_gb"]), f["tasks"],
                   f["solved"], f["energy_j"], blank(f["joules_per_solved_task"]), blank(f["ratio_to_reference"]),
                   t["meter_readings"], int(not t["meter_readings"])]
            if include_text:
                row += [t["prompt"].replace("\0", "\ufffd"), t["answer"].replace("\0", "\ufffd")]
            w.writerow(row)
    return buf.getvalue()


def write_text(path, text):
    """UTF-8 with LF, complete or not at all."""
    with open(path + ".tmp", "w", encoding="utf-8", errors="replace", newline="\n") as f:
        f.write(text)
    os.replace(path + ".tmp", path)


def write_results(run_dir, tasks, args):
    try:
        r = summarize(run_dir, tasks, args.budget_gb, args.min_solved, args.include_text, args.strict_decision)
        txt, table = text_report(r), csv_text(r, args.include_text)
    except (LookupError, TypeError, AttributeError, ValueError, ArithmeticError, RecursionError) as e:
        raise SystemExit(f"{run_dir} is damaged and no report was written ({type(e).__name__}: {e}); use a new --out folder")
    out = os.path.join(run_dir, "results")
    os.makedirs(out, exist_ok=True)
    fence = "```"
    while fence in txt:
        fence += "`"
    write_text(os.path.join(out, "own_tasks_result.json"), json.dumps(r, indent=1) + "\n")
    write_text(os.path.join(out, "own_tasks_per_task.csv"), table)
    write_text(os.path.join(out, "own_tasks_report.md"), f"{fence}\n{txt}\n{fence}\n")
    log("\n" + txt)
    return r


# ----------------------------------------------------------------- command line

def positive(kind):
    def parse(s):
        x = kind(s)
        if not math.isfinite(x) or x <= 0:
            raise ValueError
        return x
    parse.__name__ = f"positive {kind.__name__}"
    return parse


def budget_list(s):
    """--budget-gb 2 or --budget-gb 2,4, with the rule of `joulepick run --budgets`."""
    from .cli import budgets
    out = budgets(s)
    if any(not math.isfinite(b) or b <= 0 for b in out):
        raise argparse.ArgumentTypeError("budgets must be above 0")
    return out


def parser():
    p = argparse.ArgumentParser(
        prog="joulepick own-tasks",
        description="Measure energy per solved task on your own tasks. The figures are not a benchmark score.",
        epilog="A check command is your own program and it runs on this machine on text a model wrote. If it executes "
               "that text, use a throwaway virtual machine or container.")
    p.add_argument("models", nargs="*", help="Ollama tags; the first is the reference for the ratios. With --api openai: "
                                             "NAME or NAME=GB, the name the server lists and the size you call its listed size")
    p.add_argument("--tasks", required=True, metavar="FILE",
                   help='JSONL, one task per line: {"id": "...", "prompt": "..."}; optional "reference": a known good answer')
    how = p.add_mutually_exclusive_group(required=True)
    how.add_argument("--match", choices=list(MATCHES),
                     help="built-in check of the answer against the task's \"reference\" (exact, contains, json) or its "
                          "\"pattern\" (regex)")
    how.add_argument("--check", metavar="COMMAND",
                     help="your own check, run as COMMAND ANSWER_FILE for each answer; exit 0 is solved, exit 1 is not "
                          "solved, anything else means the check itself failed")
    p.add_argument("--check-timeout", type=positive(float), default=60.0, metavar="S",
                   help="stop a check after S seconds and count the task as not solved (default 60)")
    p.add_argument("--rescore", action="store_true",
                   help="use the saved answers and the measured energy of the --out folder and check every answer again "
                        "with this check. Nothing is measured. The earlier verdicts are kept")
    p.add_argument("--budget-gb", type=budget_list, action="append", metavar="GB",
                   help="print the file with the lowest J/solved among the files that fit this listed size in decimal GB; "
                        "2,4 gives two budgets")
    p.add_argument("--min-solved", type=positive(int), metavar="N",
                   help="with --budget-gb: only files that solved at least N tasks (default: more than half)")
    p.add_argument("--require-decision", action="store_true",
                   help=f"with --budget-gb: exit with status {NO_DECISION} when a budget has no decision (default: status 0)")
    p.add_argument("--strict-decision", action="store_true",
                   help="with --budget-gb, require at least two eligible files and a clear energy winner. "
                        "Implies --require-decision")
    p.add_argument("--include-text", action="store_true",
                   help="put the prompts and the answers into the JSON and CSV result files (default: leave them out)")
    p.add_argument("--out", help="run folder (resumable; default ./joulepick-own-run, with --mock ./joulepick-own-mock)")
    p.add_argument("--energy", choices=["auto", "macmon", "nvml"], help="(default auto)")
    p.add_argument("--macmon", help="path to the macmon binary")
    p.add_argument("--interval-ms", type=positive(int), help="sampling interval (default 200 for macmon, 100 for NVML)")
    p.add_argument("--idle-s", type=positive(float), help="idle window before each file (default 30 s)")
    p.add_argument("--cooldown-s", type=float, help="pause before each file's idle window (default 30 s)")
    p.add_argument("--host", help="Ollama address (default $OLLAMA_HOST or 127.0.0.1:11434)")
    p.add_argument("--api", choices=["ollama", "openai"],
                   help="openai: a local server with the OpenAI chat completions interface, at --base-url. Run "
                        "once with a real server, llama-server of llama.cpp build b10434, on 2026-12-22. No other server "
                        "was run (default ollama)")
    p.add_argument("--base-url", metavar="URL", help="with --api openai, for example http://127.0.0.1:8080/v1")
    p.add_argument("--allow-battery", action="store_true", help="measure on a Mac running on battery")
    p.add_argument("--request-timeout", type=positive(float), metavar="SECONDS",
                   help="wait at most this long for one answer or for a model to load (default 600). It can change "
                        "between two commands on one folder")
    p.add_argument("--max-tokens", type=positive(int), help="answer length limit (default 768)")
    p.add_argument("--num-ctx", type=positive(int), help="context size; prompt and answer must fit in it (default 2048)")
    p.add_argument("--seed", type=int, help="(default 42)")
    p.add_argument("--mock", action="store_true",
                   help="no model and no power meter: a stand-in server that returns the reference answer for some tasks, "
                        "and simulated energy")
    return p


def parse(argv=None):
    """The arguments with their defaults. With --rescore a setting that was not given stays None."""
    p = parser()
    a = p.parse_args(argv)
    a.budget_gb = tuple(b for part in a.budget_gb or [] for b in part)
    if len(set(a.budget_gb)) != len(a.budget_gb):
        p.error("--budget-gb names a budget twice")
    if a.min_solved and not a.budget_gb:
        p.error("--min-solved needs --budget-gb")
    if a.strict_decision and not a.budget_gb:
        p.error("--strict-decision needs --budget-gb")
    if a.strict_decision:
        a.require_decision = True
    if a.require_decision and not a.budget_gb:
        p.error("--require-decision needs --budget-gb")
    if a.request_timeout and a.request_timeout > REQUEST_TIMEOUT_MAX_S:
        p.error(f"--request-timeout can be at most {REQUEST_TIMEOUT_MAX_S:.0f} seconds")
    if a.out is None:
        a.out = "joulepick-own-mock" if a.mock else "joulepick-own-run"
    if a.cooldown_s is not None and not (math.isfinite(a.cooldown_s) and a.cooldown_s >= 0):
        p.error("--cooldown-s cannot be negative")
    if a.rescore:
        if a.models:
            p.error("--rescore checks the models the folder already holds; leave out the model names")
        unused = ["--" + k.replace("_", "-") for k in ("energy", "macmon", "interval_ms", "host", "api", "base_url",
                                                       "allow_battery", "request_timeout") if getattr(a, k) not in (None, False)]
        if unused:
            p.error("--rescore measures nothing and asks no server; leave out " + ", ".join(unused))
        return a
    a.energy, a.api, a.request_timeout = a.energy or "auto", a.api or "ollama", a.request_timeout or REQUEST_TIMEOUT_S
    if a.mock:
        from .mockollama import MOCK_MODELS
        if a.api != "ollama":
            p.error("--mock brings its own stand-in server; leave out --api")
        if any(normalize(m) not in MOCK_MODELS for m in a.models):
            p.error("--mock has its own stand-in models; leave out the model names, or use " + ", ".join(MOCK_MODELS))
    elif not a.models:
        p.error("name at least one model")
    if a.api == "openai":
        if a.num_ctx is not None or a.host:
            p.error("with --api openai the server sets the context size and --base-url its address; leave out --num-ctx "
                    "and --host")
        try:
            base_url(a.base_url or "")
            named_sizes(a.models)
        except ValueError as e:
            p.error(str(e))
    elif a.base_url:
        p.error("--base-url needs --api openai")
    elif not a.mock:
        try:
            Ollama(a.host).check_local()
        except ValueError as e:
            p.error(str(e))
    for k, v in dict(DEFAULTS, idle_s=1.0 if a.mock else 30.0, cooldown_s=0.5 if a.mock else 30.0).items():
        if getattr(a, k) is None and not (k == "num_ctx" and a.api == "openai"):
            setattr(a, k, v)
    if not a.mock and a.idle_s < 5:
        p.error("--idle-s must be at least 5 seconds: the idle baseline needs enough samples")
    if a.mock:
        a.retry_wait_s = 0.2
    return a


def command(argv):
    a = parse(argv)
    runner.need_unix()
    handlers = stop_on_signals()
    try:
        r = run(a)
    except BadInput as e:
        print(f"joulepick own-tasks: {e}", file=sys.stderr)
        return 2
    except SystemExit as e:                        # the shared messages name the check of the machine for `joulepick run`
        if isinstance(e.code, str):
            raise SystemExit(e.code.replace("`joulepick doctor`", f"`{doctor_command(a)}`"))
        raise
    except KeyboardInterrupt as e:
        code = 128 + (e.args[0] if isinstance(e, Stopped) else signal.SIGINT)
        try:
            print("\nstopped. Run the same command again to continue; finished files are kept.", file=sys.stderr)
        except OSError:                            # the terminal is gone
            pass
        return code
    finally:
        for s, h in handlers.items():
            signal.signal(s, h)
    if any(f["check_errors"] for f in r["files"].values()):
        return 1
    if a.require_decision and any(d["file"] is None for d in r["budgets"]):
        print("joulepick own-tasks: a budget has no decision (--require-decision). The report gives the reason",
              file=sys.stderr)
        return NO_DECISION
    return 0


def flush_or_discard():
    """Flush both streams. A stream whose reader is gone is pointed at the null device, so that Python prints no
    message about it on the way out. Returns True when a reader was gone."""
    gone = False
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream is not None:
                stream.flush()
        except BrokenPipeError:
            gone = True
            try:
                null = os.open(os.devnull, os.O_WRONLY)
                os.dup2(null, stream.fileno())
                os.close(null)
            except (OSError, ValueError):
                pass
    return gone


def main(argv=None):
    """Exit status: 0 measured and checked, 1 stopped or a check gave no verdict, 2 unusable input, 3 a budget has
    no decision and --require-decision was given, 128 plus the
    signal number after a signal, 141 when the reader of the output has gone (`| head`), as the shell reports it."""
    try:
        code = command(argv)
    except BrokenPipeError:
        flush_or_discard()
        return 128 + signal.SIGPIPE
    except SystemExit:                             # --help and usage errors print before they exit
        if flush_or_discard():
            return 128 + signal.SIGPIPE
        raise
    return 128 + signal.SIGPIPE if flush_or_discard() else code
