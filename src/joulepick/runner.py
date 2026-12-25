"""`joulepick run`: preflight, then for each model file an idle window, a warm load, the tasks, and
afterwards serial scoring. Nothing is downloaded unless --pull is given.

Run folder:
  session.json                      machine, versions, settings, files and their sizes
  blocks/<slug>/block.json          one block per model file (complete=True when all tasks ran and the
                                    energy log passed its checks); with --repeats N, pass k >= 2 of a
                                    file is in blocks/<slug>@k (pass 2 runs the files in reverse order)
  blocks/<slug>/power.jsonl         energy log of the block, idle window included
  blocks/<slug>/<slug>.<ds>.samples.jsonl / .metrics.jsonl / .serial.jsonl   P1's file formats
  results/                          per_task_energy.csv, per_file_summary.csv, picks.csv, report.md, result.json
"""
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import time

from . import __version__
from . import analyze as A
from . import power as P
from . import scoring
from . import select as S
from . import tasks as T
from .analyze import slug
from .energy import read_jsonl
from .mockollama import MOCK_MODELS, MockOllama
from .ollama import Ollama, OllamaError, WrongReply, metrics_row, normalize, ollama_address

try:
    import fcntl
except ImportError:                            # Windows
    fcntl = None


def need_unix():
    if fcntl is None:
        print("JoulePick does not run on Windows: it locks a run folder with a Unix call (fcntl), and it reads no energy "
              "meter there. Use macOS or Linux.", file=sys.stderr)
        raise SystemExit(2)


def log(msg):
    print(msg, flush=True)


def write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, indent=1)
    os.replace(tmp, path)


def mac_on_ac():
    """True on AC power, False on battery, None when it cannot tell (desktop Macs, errors)."""
    try:
        out = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=10).stdout
    except Exception:                          # noqa: BLE001
        return None
    if "AC Power" in out:
        return True
    if "Battery Power" in out:
        return False
    return None


def mac_low_power():
    try:
        out = subprocess.run(["pmset", "-g"], capture_output=True, text=True, timeout=10).stdout
    except Exception:                          # noqa: BLE001
        return None
    for line in out.splitlines():
        if "lowpowermode" in line:
            return line.split()[-1] == "1"
    return None


def ram_bytes():
    try:
        if platform.system() == "Darwin":
            return int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True,
                                      timeout=10).stdout.strip())
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except Exception:                          # noqa: BLE001
        return None


def check_power_source(args):
    """Stop on a Mac running on battery (checked before the run and again before every file)."""
    if platform.system() == "Darwin" and not args.mock:
        if mac_on_ac() is False and not args.allow_battery:
            raise SystemExit("on battery power: plug in the charger (battery mode changes power draw) and run the "
                             "same command again to continue, or pass --allow-battery")


def keep_awake():
    """macOS: hold an idle-sleep assertion for the life of this process (a sleep would stall the run and
    leave holes in the energy log). Returns the caffeinate process or None."""
    if platform.system() != "Darwin" or not shutil.which("caffeinate"):
        return None
    try:
        return subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return None


def selftest_key(ver, hashes, task_list):
    tl = hashlib.sha256(json.dumps(task_list).encode()).hexdigest()[:16]
    return {"evalplus": ver, "dataset_hashes": hashes, "tasks": tl, "python": sys.version.split()[0],
            "platform": platform.platform(), "evalplus_max_memory_bytes": os.environ.get("EVALPLUS_MAX_MEMORY_BYTES")}


def sampler_interval_ms(sampler):
    ms = getattr(sampler, "interval_ms", None)
    return int(ms) if ms else int(round(getattr(sampler, "interval_s", 0) * 1000))


def live_probe(sampler, seconds=2.5):
    """Run the energy source briefly and read the result with the analysis code, so a format change or a
    meter that reads nothing stops the run before any measurement. Returns a short description."""
    import tempfile
    tmp = tempfile.mkdtemp(prefix="joulepick-probe-")
    path = os.path.join(tmp, "probe.jsonl")
    try:
        sampler.start(path)
        try:
            time.sleep(seconds)
        finally:
            sampler.stop()
        errors = []
        if sampler.kind == "power":
            rows, _ = A.load_power_log(path, errors=errors)
            if len(rows) < 3:
                raise SystemExit(f"energy source: {len(rows)} readable samples in {seconds:g} s (need at least 3). "
                                 "The meter's output format may have changed; run `joulepick doctor`.")
            if errors:
                raise SystemExit("energy source: invalid power reading. Check the meter fields before measuring.")
            if max(w for _, w in rows) <= 0:
                raise SystemExit("energy source: every sample reads zero watts; the meter's fields may have changed.")
            return f"{len(rows)} samples, {min(w for _, w in rows):.2f} to {max(w for _, w in rows):.2f} W"
        c, _ = A.load_counter(path, errors=errors)
        if errors or not c.monotonic():
            raise SystemExit("energy source: invalid or decreasing counter. Check the meter before measuring.")
        if len(c.raw_t) < 3:
            raise SystemExit(f"energy source: {len(c.raw_t)} readable counter samples in {seconds:g} s (need 3).")
        j = c.at(c.t[-1]) - c.at(c.t[0]) if c.t else 0.0
        if not j > 0:
            raise SystemExit("energy source: the energy counter did not advance.")
        return f"{len(c.raw_t)} samples, counter advanced {j:.2f} J"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def block_dir(out, tag, pass_no):
    return os.path.join(out, "blocks", slug(tag) + ("" if pass_no == 1 else f"@{pass_no}"))


class Lock:
    def __init__(self, path):
        self.fh = open(path, "w")
        try:
            fcntl.flock(self.fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise SystemExit(f"another joulepick run holds {path}")

    def release(self):
        fcntl.flock(self.fh, fcntl.LOCK_UN)
        self.fh.close()


def preflight(client, sampler, scorer, models, task_list, args, old=None):
    """Checks that stop a run before any measurement. Returns (session info, warnings).
    With scorer None only the quick ones that print nothing: Ollama, the models, the meter program, the charger."""
    warn = []
    try:
        ollama_version = client.version()
    except OllamaError as e:
        raise SystemExit(f"Ollama is not reachable at {client.host}: start it with `ollama serve`.\n{e}")
    have = client.tags()
    missing = [m for m in models if m not in have]
    if missing and not args.pull:
        raise SystemExit("These models are not on this machine:\n" + "\n".join(f"  ollama pull {m}" for m in missing)
                         + "\njoulepick downloads no model by itself; pull them first, or pass --pull.")
    try:
        sampler.check()
    except P.SamplerError as e:
        raise SystemExit(f"energy source: {e}")
    check_power_source(args)
    if scorer is None:
        return None
    log(f"energy source check: {live_probe(sampler, 0.5 if args.mock else 2.5)}")
    for m in missing:
        log(f"pulling {m} (asked for with --pull)")
        client.pull(m)
    if missing:
        have = client.tags()
    if platform.system() == "Darwin" and not args.mock and mac_low_power():
        warn.append("Low Power Mode is on; it slows the machine and changes energy")
    ver = scoring.evalplus_version()
    if ver != T.P1_EVALPLUS_VERSION:
        warn.append(f"EvalPlus {ver}: results are comparable with P1 only under EvalPlus {T.P1_EVALPLUS_VERSION}")
    hashes = {ds: scorer.dataset(ds)[2] for ds in args.datasets}
    for ds, h in hashes.items():
        if h != T.P1_DATASET_HASH[ds]:
            warn.append(f"{ds} dataset hash {h} differs from the one P1 used ({T.P1_DATASET_HASH[ds]})")
    key = selftest_key(ver, hashes, task_list)
    prev = (old or {}).get("selftest") or {}
    if prev.get("key") == key and prev.get("ok"):
        ok, n, known = prev["passed"], prev["of"], prev.get("known_unpassable", [])
        log(f"self-test passed earlier for these tasks under EvalPlus {ver}; not repeated")
    else:
        log(f"self-test: scoring the reference solutions of {len(task_list)} tasks ...")
        ok, n, failed, known = scorer.selftest(task_list)
        if failed:
            raise SystemExit(f"self-test FAILED: {len(failed)} reference solutions scored wrongly, e.g. {failed[:3]}\n"
                             + scoring.SELFTEST_HINT)
        log(f"self-test passed: {ok}/{n} reference solutions pass")
    if known:
        warn.append(f"{', '.join(known)} cannot be passed under EvalPlus {ver} (an upstream bug; P1 has the same), "
                    "so it counts as unsolved for every file")
    seen = {}
    for m in models:
        d = have[m].get("digest")
        if d in seen:
            warn.append(f"{m} and {seen[d]} are the same file (same digest), measured twice")
        seen.setdefault(d, m)
    info = {
        "tool": "joulepick", "tool_version": __version__, "python": sys.version.split()[0],
        "platform": platform.platform(), "machine": platform.machine(), "ram_bytes": ram_bytes(),
        "ollama_host": client.host, "ollama_version": ollama_version, "evalplus_version": ver,
        "dataset_hashes": hashes, "evalplus_max_memory_bytes": os.environ.get("EVALPLUS_MAX_MEMORY_BYTES"),
        "selftest": {"ok": True, "key": key, "passed": ok, "of": n, "known_unpassable": known},
        "files": {m: {"size_bytes": have[m]["size"], "listed_gb": S.listed_gb(have[m]["size"]),
                      "digest": have[m]["digest"], "details": have[m].get("details")} for m in models},
    }
    return info, warn


def run_block(client, sampler, scorer, tag, task_list, bdir, info, args, pass_no=1):
    sl = slug(tag)
    os.makedirs(bdir, exist_ok=True)
    for f in os.listdir(bdir):                   # an unfinished block is redone from the start
        os.remove(os.path.join(bdir, f))
    block = {"tag": tag, "slug": sl, "pass": pass_no, "complete": False,
             "datasets": list(dict.fromkeys(ds for ds, _ in task_list)),
             "n_tasks": len(task_list), "size_bytes": info["files"][tag]["size_bytes"],
             "listed_gb": info["files"][tag]["listed_gb"], "digest": info["files"][tag]["digest"]}
    if "settings" in info:
        from .repeats import measurement_id
        block["measurement_id"] = measurement_id(info)

    def ollama_stop(what, e):
        raise SystemExit(f"{tag}: Ollama failed to {what}: {e}\nIf the file is too large for this machine, leave it "
                         "out of the command; otherwise run the same command again. Finished files are kept.")
    try:
        client.unload_all()
    except OllamaError as e:
        ollama_stop("unload the other models", e)
    if args.cooldown_s:
        log(f"  cooldown {args.cooldown_s:.0f} s")
        time.sleep(args.cooldown_s)
    sampler.start(os.path.join(bdir, "power.jsonl"))
    healthy = False
    files = {}
    try:
        time.sleep(min(2.0, args.idle_s))         # let the sampler settle before the idle window
        a = time.time()
        time.sleep(args.idle_s)
        block["t_idle"] = [a, time.time()]
        # warm load with the chat's options, so Ollama does not reload inside the first task's window
        try:
            block["load_s"] = round(client.load(tag, num_ctx=args.num_ctx), 3)
            block["t_start"] = time.time()
            ps = client.ps()
        except OllamaError as e:
            ollama_stop("load the model", e)
        block["size_loaded"] = ps.get(tag, {}).get("size")
        block["size_vram"] = ps.get(tag, {}).get("size_vram")
        block["other_models_loaded"] = [m for m in ps if m != tag]
        if sampler.kind == "counter" and block["size_vram"] is not None and block["size_loaded"] \
                and block["size_vram"] < block["size_loaded"]:
            share = 100.0 * (1 - block["size_vram"] / block["size_loaded"])
            raise SystemExit(f"{tag} does not fit in GPU memory: {share:.0f}% of it runs on the CPU, which the GPU "
                             "energy meter does not see, so its energy cannot be compared. Leave it out of the "
                             "command; finished files are kept.")
        wait = getattr(args, "retry_wait_s", 10.0)
        for i, (ds, tid) in enumerate(task_list, 1):
            if ds not in files:
                files[ds] = (open(os.path.join(bdir, f"{sl}.{ds}.samples.jsonl"), "a"),
                             open(os.path.join(bdir, f"{sl}.{ds}.metrics.jsonl"), "a"))
            sf, mf = files[ds]
            prompt = scorer.prompt(ds, tid)
            retried = False
            try:
                resp, wall = client.chat(tag, prompt, args.max_tokens, args.num_ctx, args.seed)
            except WrongReply as e:
                raise SystemExit(f"{tag} stopped at {tid}: {e}")
            except OllamaError as e:
                log(f"  {tid}: {e}; retrying once in {wait:g} s")
                time.sleep(wait)
                retried = True
                try:
                    resp, wall = client.chat(tag, prompt, args.max_tokens, args.num_ctx, args.seed)
                except OllamaError as e2:
                    raise SystemExit(f"{tag} failed twice on {tid}: {e2}\nRun the same command again to measure "
                                     "this file from the start; finished files are kept.")
            # Stamp the request before encoding or writing the answer. A slow
            # write would otherwise shift this task's inferred energy window.
            row = metrics_row(tid, ds, resp, wall)
            if info.get("settings", {}).get("api") == "openai":
                row["requested_model"] = tag   # 'model' holds the server's answer, unlike earlier runs
            sf.write(json.dumps({"task_id": tid, "solution": resp.get("message", {}).get("content", "")}) + "\n")
            if retried:
                row["retried"] = True
            mf.write(json.dumps(row) + "\n")
            sf.flush(); mf.flush()
            if i % 10 == 0 or i == len(task_list):
                log(f"  {i}/{len(task_list)} tasks")
        block["t_end"] = time.time()
        time.sleep(min(1.0, args.idle_s))         # the last window ends inside the log
        healthy = sampler.healthy()
    except SystemExit as e:                       # an early stop leaves a record of why
        block["stopped"] = str(e).split("\n")[0]
        write_json(os.path.join(bdir, "block.json"), block)
        raise
    finally:
        sampler.stop()
        try:
            client.unload(tag)
        except OllamaError:
            pass
        for sf, mf in files.values():
            sf.close()
            mf.close()
    problems = [] if healthy else ["the energy sampler stopped or failed during the block"]
    problems += A.block_problems(bdir, block, sampler.kind, interval_s=sampler_interval_ms(sampler) / 1000.0)
    if problems:
        block["problems"] = problems
        write_json(os.path.join(bdir, "block.json"), block)
        raise SystemExit(f"the energy log of {tag} is not usable: {'; '.join(problems)}.\n"
                         "Check the energy source with `joulepick doctor`, then run the same command again: "
                         "this file is measured again and finished files are kept.")
    block["complete"] = True
    write_json(os.path.join(bdir, "block.json"), block)


def score_block(scorer, bdir):
    block = A.read_json(os.path.join(bdir, "block.json"))
    sl = block["slug"]
    n_pass = n = 0
    for ds in block["datasets"]:
        raw = os.path.join(bdir, f"{sl}.{ds}.samples.jsonl")
        out = os.path.join(bdir, f"{sl}.{ds}.serial.jsonl")
        warnings = []
        done = {r["task_id"] for r in A.read_verdicts(out, warnings=warnings)}
        for warning in warnings:
            log(f"  {warning}. Check the report before relying on these grades.")
        if os.path.exists(out) and os.path.getsize(out):
            with open(out, "rb") as fh:            # a torn last line must not swallow the next verdict
                fh.seek(-1, os.SEEK_END)
                torn = fh.read(1) != b"\n"
            if torn:
                with open(out, "a") as fh:
                    fh.write("\n")
        with open(out, "a") as fh:
            for s in read_jsonl(raw):
                if s["task_id"] in done:
                    continue
                try:
                    sol = scorer.sanitize(ds, s["task_id"], s["solution"])
                    v = scorer.evaluate(ds, s["task_id"], sol)
                except Exception as e:             # noqa: BLE001  one strange answer must not stop scoring
                    v = {"task_id": s["task_id"], "dataset": ds, "pass": False, "base_status": "error",
                         "plus_status": "error", "error": f"{type(e).__name__}: {e}"[:300]}
                fh.write(json.dumps(v) + "\n")
                fh.flush()
        vs = A.read_verdicts(out)
        n += len(vs)
        n_pass += sum(1 for v in vs if v.get("pass") is True)
    return n_pass, n


def run(args):
    if not args.mock:
        try:
            Ollama(args.host).check_local()
        except ValueError as e:
            raise SystemExit(str(e))
    scorer = None if os.path.exists(args.out) else scoring.Scorer()      # without EvalPlus no new folder is made
    os.makedirs(args.out, exist_ok=True)
    lock = Lock(os.path.join(args.out, ".lock"))
    mock = awake = None
    try:
        sp = os.path.join(args.out, "session.json")
        old = A.read_json(sp)
        defer = getattr(args, "defer_scoring", False)
        if os.path.exists(sp) or os.path.isdir(os.path.join(args.out, "blocks")):
            if not isinstance(old, dict) or old.get("tool_version") != __version__:
                raise SystemExit("resume with the original JoulePick version or choose a new --out folder")
            if old.get("defer_scoring") and not defer:
                raise SystemExit("this run defers generated code execution, resume with --defer-scoring")
        scorer = scorer or scoring.Scorer()
        models = [normalize(m) for m in (args.models or (list(MOCK_MODELS) if args.mock else []))]
        if not models:
            raise SystemExit("name at least one model, e.g. joulepick run qwen2.5-coder:1.5b qwen2.5-coder:3b")
        if len(set(models)) != len(models):
            raise SystemExit("a model is named twice")
        if args.reference and normalize(args.reference) not in models:
            raise SystemExit(f"--reference {args.reference} is not among the models")
        if not args.mock:                      # what is quick to ask comes before the benchmark data is loaded
            client = Ollama(args.host)
            try:
                sampler = P.build(args.energy, args.interval_ms, args.macmon)
            except P.SamplerError as e:
                raise SystemExit(f"energy source: {e}")
            preflight(client, sampler, None, models, None, args)
        ids = {ds: scorer.ids(ds) for ds in args.datasets}
        task_list = T.select(ids, args.suite, args.datasets, args.limit)
        if args.mock:
            busy = P.Busy()
            ref = {scorer.prompt(ds, t): (t, scorer.reference(ds, t)) for ds, t in task_list}
            entry = {t: scorer.dataset(ds)[0][t]["entry_point"] for ds, t in task_list}
            mock = MockOllama(busy, ref, entry).start()
            client = Ollama(mock.host)
            sampler = (P.MockCounterSampler if args.mock == "counter" else P.MockSampler)(busy)
        settings = {"suite": args.suite, "datasets": list(args.datasets), "limit": args.limit,
                    "max_tokens": args.max_tokens, "num_ctx": args.num_ctx, "seed": args.seed,
                    "idle_s": args.idle_s, "cooldown_s": args.cooldown_s, "n_tasks": len(task_list)}
        osm = (old or {}).get("sampler", {})
        if old and (old.get("settings") != settings or osm.get("kind") != sampler.kind
                    or osm.get("source") != sampler.name or osm.get("interval_ms") != sampler_interval_ms(sampler)):
            raise SystemExit(f"{args.out} holds a run with other settings or another energy source; "
                             "use a new --out folder")
        info, warn = preflight(client, sampler, scorer, models, task_list, args, old)
        if old:
            # 0.1.1 stored the address as it was typed, and measurement_id includes it: another spelling of the same
            # address is no change of the setup, so the folder keeps the one it has.
            stored = old.get("ollama_host")
            if isinstance(stored, str) and ollama_address(stored) == client.host:
                info["ollama_host"] = stored
            for k in ("ollama_version", "evalplus_version"):
                if old.get(k) != info.get(k):
                    warn.append(f"{k} changed between sessions of this run: {old.get(k)} then {info.get(k)}")
        for w in warn:
            log(f"warning: {w}")
        desc = sampler.describe()
        desc["kind"] = sampler.kind
        warnings = list(dict.fromkeys(((old or {}).get("warnings") or []) + warn))
        repeats = max(args.repeats, (old or {}).get("repeats") or 1)
        session = dict(info, sampler=desc, settings=settings, models_order=models, repeats=repeats,
                       reference=normalize(args.reference) if args.reference else models[0],
                       analysis={"rule": args.rule, "idle": args.idle},
                       started_at=(old or {}).get("started_at") or time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                       warnings=warnings)
        if defer:
            session["defer_scoring"] = True
        write_json(sp, session)
        if not args.mock:
            awake = keep_awake()
        est = repeats * len(models) * (args.cooldown_s + args.idle_s + 2)
        log(f"{len(models)} files x {len(task_list)} tasks x {repeats} pass(es); "
            f"fixed waits about {est / 60:.0f} min plus generation")
        stop = None
        for pass_no in range(1, repeats + 1):
            if stop:
                break
            order = models if pass_no % 2 == 1 else models[::-1]
            for k, tag in enumerate(order, 1):
                bdir = block_dir(args.out, tag, pass_no)
                bj = A.read_json(os.path.join(bdir, "block.json")) or {}
                where = f"[pass {pass_no}, {k}/{len(order)}]" if repeats > 1 else f"[{k}/{len(order)}]"
                if bj.get("complete"):
                    if bj.get("digest") == info["files"][tag]["digest"]:
                        log(f"{where} {tag}: already complete, skipped")
                        continue
                    log(f"{where} {tag}: the file changed since it was measured (new digest); measuring again")
                check_power_source(args)
                log(f"{where} {tag} ({info['files'][tag]['listed_gb']:.3g} GB listed)")
                try:
                    run_block(client, sampler, scorer, tag, task_list, bdir, session, args, pass_no)
                except SystemExit as e:           # finished files are still scored and reported below
                    stop = e
                    break
        if defer:
            if stop:
                raise stop
            log("Measurements complete. Run repeat-score in isolation, then repeat-report offline.")
            return
        log("scoring pass 1 answers with EvalPlus (serial, base and plus tests) ...")
        for tag in models:
            bd = block_dir(args.out, tag, 1)
            if not (A.read_json(os.path.join(bd, "block.json")) or {}).get("complete"):
                continue
            p, n = score_block(scorer, bd)
            log(f"  {tag}: {p}/{n} solved")
    finally:
        if awake:
            awake.terminate()
        if mock:
            mock.stop()
        lock.release()
    from .report import write_all
    if stop:
        try:
            log("\npartial results for the files finished so far:\n")
            write_all(args.out, reference=session["reference"], budgets=args.budgets, rule=args.rule,
                      idle_mode=args.idle)
        except SystemExit:
            pass
        raise stop
    return write_all(args.out, reference=session["reference"], budgets=args.budgets, rule=args.rule,
                     idle_mode=args.idle)


def which_macmon():
    return shutil.which("macmon")
