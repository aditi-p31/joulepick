"""Repeated measurements. Reading a completed report never imports EvalPlus or runs answers."""
import csv
from functools import lru_cache
import hashlib
import json
import math
import os
from pathlib import Path
import re
import socket
import statistics
import sys

from . import __version__, analyze as A, energy as E, select as S, tasks as T


class InvalidRun(ValueError):
    """Input or scoring evidence cannot support a repeat comparison."""


def require(condition, message):
    if not condition:
        raise InvalidRun(message)


def digest(blob):
    return hashlib.sha256(blob).hexdigest()


def measurement_id(session):
    """Detect resumed blocks from a different measurement or scoring setup."""
    fields = ("settings", "sampler", "dataset_hashes", "evalplus_version", "ollama_version",
              "machine", "platform", "python", "tool_version", "models_order")
    return digest(json.dumps({k: session[k] for k in fields}, sort_keys=True).encode())


def _read(path, worker=False):
    require(path.is_file() and not path.is_symlink(), "missing or linked input file")
    if worker:
        require(os.statvfs(path).f_flag & os.ST_RDONLY, "mount the run directory read-only")
    return path.read_bytes()


def _positive(x):
    return type(x) in (float, int) and math.isfinite(x) and x > 0


def _energy_input(rows, kind, source, block, metrics):
    d = {"block": block, "mets": metrics}
    if kind == "power":
        if source == "macmon":
            data = [(E.macmon_ts(row), E.macmon_power(row)) for row in rows]
        else:
            data = [(row["t"], row["w"]) for row in rows]
        d["power"] = data
        d["idle"] = A.block_idle(block, kind, power=data)
        require(d["idle"], "no idle samples")
        d["idle_w"] = statistics.median(d["idle"])
    else:
        data = [(row["t"], row["e_mj"] / 1000) for row in rows]
        d["counter"] = E.Counter(data)
        d["idle_w"] = A.block_idle(block, kind, counter=d["counter"])
    require(all(math.isfinite(t) and math.isfinite(w) and w >= 0 for t, w in data)
            and all(b[0] > a[0] for a, b in zip(data, data[1:])), "invalid power log")
    return d


@lru_cache(maxsize=1)
def _catalog():
    with Path(__file__).with_name("data").joinpath("p1_per_task_energy.csv").open() as f:
        return frozenset((row["dataset"], row["task_id"]) for row in csv.DictReader(f))


def _check_tasks(s, tasks):
    cfg, test = s["settings"], s["selftest"]
    known = [tid for ds, tid in tasks if (ds, tid) in T.QUICK_SKIP]
    require(test["known_unpassable"] == known and test["passed"] == test["of"] == len(tasks) - len(known),
            "scorer self-test does not cover the selected tasks")
    for ds in cfg["datasets"]:
        selected = {k for k in tasks if k[0] == ds}
        eligible = {k for k in _catalog() if k[0] == ds}
        count = T.N_FULL[ds] if cfg["suite"] == "full" else T.QUICK[ds]
        if cfg["suite"] == "quick":
            eligible.difference_update(T.QUICK_SKIP)
        require(selected <= eligible and len(selected) == min(count, cfg["limit"] or count),
                "tasks disagree with the declared dataset, suite or limit")


def read_run(run_dir, worker=False):
    """Read the declared panel only. Reject missing passes and different task orders."""
    root = Path(run_dir)
    signature = hashlib.sha256()
    solutions, blocks, flags = {}, [], []

    def read(relative, lines=False):
        path = root / relative
        raw = _read(path, worker)
        signature.update(json.dumps([Path(relative).as_posix(), digest(raw)]).encode())
        if lines:
            return [json.loads(line) for line in raw.splitlines() if line.strip()]
        return json.loads(raw)

    s = read("session.json")
    cfg, meter, tags, n = s["settings"], s["sampler"], s["models_order"], s["repeats"]
    kind, source = meter["kind"], meter["source"]
    require((kind, source) in {("power", "macmon"), ("counter", "nvml"),
                              ("power", "mock"), ("counter", "mockctr")}
            and meter["scope"] and _positive(meter["interval_ms"]), "unknown meter or sampling interval")
    interval = meter["interval_ms"] / 1000
    require(type(n) is int and n >= 2, "at least two planned passes are required")
    require(isinstance(tags, list) and tags and len(set(tags)) == len(tags) and
            len({A.slug(tag) for tag in tags}) == len(tags), "missing or colliding model tags")
    datasets = cfg["datasets"]
    require(isinstance(datasets, list) and datasets and set(datasets) <= set(T.DATASETS)
            and len(set(datasets)) == len(datasets), "unknown or duplicate dataset")
    require(s["evalplus_version"] == T.P1_EVALPLUS_VERSION and
            s["dataset_hashes"] == {d: T.P1_DATASET_HASH[d] for d in datasets},
            "requires the pinned EvalPlus 0.3.1 scorer and matching datasets")
    require(s["selftest"]["ok"] is True and s["selftest"]["key"]["evalplus"] == s["evalplus_version"]
            and s["selftest"]["key"]["dataset_hashes"] == s["dataset_hashes"], "missing scorer self-test")
    require(cfg["suite"] in {"quick", "full"} and type(cfg["limit"]) is int and cfg["limit"] >= 0,
            "invalid task selection")
    if source in {"mock", "mockctr"} or cfg["limit"] or cfg["suite"] != "full":
        flags.append("simulation, screening or limited run")
    if any(not w.startswith("HumanEval/32 cannot be passed under EvalPlus 0.3.1 ") for w in s["warnings"]):
        flags.append("review measurement warnings in session.json")
    if len({s["files"][t]["digest"].removeprefix("sha256:") for t in tags}) != len(tags):
        flags.append("multiple tags identify the same model")
    rule, idle = s["analysis"]["rule"], s["analysis"]["idle"]
    require(rule in {"dt", "count"} and idle in {"pooled", "block"}, "unknown energy or idle rule")
    dirs = root / "blocks"
    require(dirs.is_dir() and not dirs.is_symlink(), "missing or linked blocks directory")
    expected, seen = None, set()
    for tag in tags:
        slug, model = A.slug(tag), s["files"][tag]
        require(slug not in {"", ".", ".."} and Path(slug).name == slug and tag.isprintable(),
                "invalid block name")
        require(model["digest"] and _positive(model["size_bytes"]) and _positive(model["listed_gb"])
                and S.listed_gb(model["size_bytes"]) == model["listed_gb"], "missing model identity or size")
        if source in {"macmon", "nvml"}:
            require(re.fullmatch(r"(sha256:)?[a-f0-9]{64}", model["digest"]), "invalid model digest")
        for number in range(1, n + 1):
            where = Path("blocks") / (slug if number == 1 else f"{slug}@{number}")
            require(where not in seen and (root / where).is_dir() and not (root / where).is_symlink(),
                    f"missing, linked or colliding pass {number} directory")
            seen.add(where)
            b = read(where / "block.json")
            require(b["complete"] is True and b["pass"] == number and b["tag"] == tag and b["slug"] == slug
                    and b["datasets"] == datasets and b["n_tasks"] == cfg["n_tasks"]
                    and all(b[k] == model[k] for k in ("digest", "size_bytes", "listed_gb")),
                    f"incomplete or inconsistent pass {number}")
            if "measurement_id" in b:
                require(b["measurement_id"] == measurement_id(s), "measurement setup changed between passes")
            else:
                flags.append("older block lacks per-pass measurement provenance")
            if kind == "counter":
                require(_positive(b.get("size_loaded")) and b.get("size_vram") == b["size_loaded"],
                        "full GPU residency not confirmed on every pass")
            metrics, keys = [], []
            for ds in datasets:
                samples = read(where / f"{slug}.{ds}.samples.jsonl", lines=True)
                ms = read(where / f"{slug}.{ds}.metrics.jsonl", lines=True)
                require(len(ms) == len(samples) and ms, "sample and metric counts differ")
                for sample, m in zip(samples, ms):
                    tid, raw = sample["task_id"], sample["solution"]
                    require(isinstance(tid, str) and tid and isinstance(raw, str) and
                            (m["dataset"], m["task_id"]) == (ds, tid), "sample and metric keys differ")
                    require(_positive(m["ts"]) and _positive(m["wall_s"]), "unusable task window")
                    key = (ds, tid, digest(raw.encode("utf-8")))
                    keys.append(key)
                    solutions[key] = raw if worker else None
                metrics.extend(ms)
            idle_start, previous = b["t_idle"]
            require(math.isfinite(idle_start) and math.isfinite(previous) and previous > idle_start,
                    "invalid idle window")
            for _, start, end in E.windows(metrics):
                require(start >= previous - 0.001, "overlapping or unordered task windows")
                previous = end
            tasks = [k[:2] for k in keys]
            if expected is None:
                expected = tasks
                require(len(tasks) == cfg["n_tasks"] == len({tid for _, tid in tasks})
                        and digest(json.dumps(tasks).encode())[:16] == s["selftest"]["key"]["tasks"],
                        "task list differs from the tested plan or contains duplicates")
                _check_tasks(s, tasks)
            require(tasks == expected, "passes do not have the same ordered tasks")
            d = _energy_input(read(where / "power.jsonl", lines=True), kind, source, b, metrics)
            require(not A._problems(d, kind, interval), f"unusable energy log in pass {number}")
            if (A._stalls(d, kind, interval) or b.get("other_models_loaded")
                    or any(m.get("retried") or (m.get("load_duration_ns") or 0) > A.RELOAD_S * 1e9
                           for m in metrics)):
                flags.append(f"{tag} pass {number} has a sampling, retry, reload or concurrency warning")
            d["keys"] = keys
            blocks.append(d)

    pooled = statistics.median([w for d in blocks for w in d["idle"]] if kind == "power"
                               else [d["idle_w"] for d in blocks])
    for d in blocks:
        baseline = pooled if idle == "pooled" else d["idle_w"]
        joules, _, coverage, gap = A._energy(d, kind, baseline, rule, interval)
        require(all(_positive(coverage[tid]) for _, tid in expected), "a task lacks energy coverage")
        d["energy_j"] = math.fsum(joules[tid] for _, tid in expected)
        require(_positive(d["energy_j"]), "invalid marginal energy")
        if gap > A.MAX_GAP_S:
            flags.append("energy counter gap exceeds one second")
    return {"session": s, "tasks": expected, "solutions": solutions, "blocks": blocks,
            "run_sha256": signature.hexdigest(), "flags": list(dict.fromkeys(flags))}


def _header(run):
    s = run["session"]
    return {"schema": "joulepick-repeat-scores-v1", "run_sha256": run["run_sha256"],
            "evalplus_version": s["evalplus_version"], "dataset_hashes": s["dataset_hashes"]}


def _score(run, scorer):
    """Score each distinct raw answer to each task once. Only an explicit worker calls this."""
    scores = []
    for (ds, tid, h), raw in run["solutions"].items():
        v = scorer.evaluate(ds, tid, scorer.sanitize(ds, tid, raw))
        scores.append(dict(v, solution_sha256=h))
    worker = {"platform": sys.platform, "python": sys.version.split()[0], "joulepick": __version__,
              "evalplus_max_memory_bytes": os.environ.get("EVALPLUS_MAX_MEMORY_BYTES"),
              "reference_check": run["session"]["selftest"]["key"]["tasks"]}
    return dict(_header(run), method="evalplus-serial-v1", worker=worker, scores=scores)


def _validated_scores(run, bundle):
    require(all(bundle.get(k) == v for k, v in _header(run).items()), "scores do not match this run and scorer")
    require(bundle.get("method") in {"evalplus-serial-v1", "fixture"}, "unknown scoring method")
    if bundle["method"] == "evalplus-serial-v1":
        w = bundle["worker"]
        require(w["platform"] == "linux" and w["python"] and w["joulepick"]
                and "evalplus_max_memory_bytes" in w
                and w["reference_check"] == run["session"]["selftest"]["key"]["tasks"],
                "missing or inconsistent worker provenance")
    results = {}
    for item in bundle["scores"]:
        key = (item["dataset"], item["task_id"], item["solution_sha256"])
        require(key in run["solutions"] and key not in results, "unexpected or duplicate score")
        states = (item["base_status"], item["plus_status"])
        require(all(status in {"pass", "fail", "timeout"} for status in states)
                and item["pass"] is (states == ("pass", "pass")), "inconsistent or failed scoring")
        require(not item["pass"] or key[:2] not in T.QUICK_SKIP, "impossible pass under pinned scorer")
        results[key] = item["pass"]
    require(len(results) == len(run["solutions"]), "missing score for a distinct solution")
    return results


def score_worker(run_dir, out, confirmed):
    """Refuse accidental host execution. The operator supplies the isolated environment."""
    require(confirmed, "read the isolation instructions before enabling generated code execution")
    require(sys.platform == "linux" and os.geteuid() != 0, "use a non-root isolated Linux worker")
    require(all(name == "lo" for _, name in socket.if_nameindex()), "disconnect the worker network")
    require(not os.path.lexists(out), "choose a new output file")
    run = read_run(run_dir, worker=True)
    from . import scoring
    require(scoring.evalplus_version() == T.P1_EVALPLUS_VERSION, "install EvalPlus 0.3.1")
    scorer = scoring.Scorer()
    for ds, expected in run["session"]["dataset_hashes"].items():
        require(scorer.dataset(ds)[2] == expected, "worker dataset mismatch")
    cfg = run["session"]["settings"]
    selected = T.select({ds: scorer.ids(ds) for ds in cfg["datasets"]},
                        cfg["suite"], cfg["datasets"], cfg["limit"])
    require(selected == run["tasks"], "worker task selection mismatch")
    passed, total, failed, known = scorer.selftest(run["tasks"])
    test = run["session"]["selftest"]
    require(not failed and passed == total == test["of"] and known == test["known_unpassable"],
            "worker self-test failed")
    bundle = _score(run, scorer)
    _validated_scores(run, bundle)
    with open(out, "x", encoding="utf-8") as f:
        json.dump(bundle, f, allow_nan=False)


def _ratio(energy, solves):
    return energy / solves if solves else None


def _summary(blocks, grades):
    first = blocks[0]["keys"]
    reference = [grades[k] for k in first]
    passes, flipped = [], set()
    for block in blocks:
        keys = block["keys"]
        solves = sum(grades[k] for k in keys)
        changed = [i for i, k in enumerate(keys) if grades[k] != reference[i]]
        flipped.update(changed)
        losses = sum(reference[i] for i in changed)
        joules = block["energy_j"]
        passes.append({"number": block["block"]["pass"], "energy_j": joules, "successes": solves,
                       "j_per_solve": _ratio(joules, solves),
                       "answer_changes_from_first": sum(x != y for x, y in zip(keys, first)),
                       "losses_from_first": losses, "gains_from_first": len(changed) - losses})
    energy = math.fsum(p["energy_j"] for p in passes)
    successes = sum(p["successes"] for p in passes)
    return {"passes": passes, "unique_tasks": len(first), "attempts": len(passes) * len(first),
            "energy_j": energy, "successes": successes, "j_per_solve": _ratio(energy, successes),
            "first_pass_formula_j_per_solve": _ratio(energy / len(passes), sum(reference)),
            "solve_flips": len(flipped), "flipped_tasks": [first[i][1] for i in sorted(flipped)]}


def _leader(fits, index=None):
    """Most successes first, then lowest J/solve. Leave exact ties unresolved."""
    def key(tag):
        d = fits[tag] if index is None else fits[tag]["passes"][index]
        return -d["successes"], d["j_per_solve"] or math.inf

    order = sorted(fits, key=key)
    if not order or key(order[0])[0] == 0 or (len(order) > 1 and key(order[0]) == key(order[1])):
        return None
    return order[0]


def _pick(files, budget, n, flags):
    fits = {t: d for t, d in files.items() if d["listed_gb"] <= budget + 1e-9}
    leaders = [_leader(fits, i) for i in range(n)]
    pooled = _leader(fits)
    why = list(flags)
    if len(fits) < 2:
        why.append("fewer than two files fit")
    if not pooled or None in leaders:
        why.append("no unique positive leader in all comparisons")
    if len(set(leaders + [pooled]) - {None}) > 1:
        why.append("leader changes across passes or pooling")
    if any(p["successes"] < A.MIN_SOLVES for f in fits.values() for p in f["passes"]):
        why.append(f"fewer than {A.MIN_SOLVES} successes on a fitting file in a pass")
    return {"budget_gb": budget, "n_fit": len(fits), "observed_leader": pooled, "pass_leaders": leaders,
            "recommendation": None if why else pooled, "withheld_because": why}


def summarize(run, bundle, budgets):
    require(budgets and all(_positive(b) for b in budgets), "budgets must be positive finite GB values")
    grades = _validated_scores(run, bundle)
    s = run["session"]
    files = {}
    for tag in s["models_order"]:
        rows = [b for b in run["blocks"] if b["block"]["tag"] == tag]
        info = {k: s["files"][tag][k] for k in ("digest", "size_bytes", "listed_gb")}
        files[tag] = dict(_summary(rows, grades), **info)
    flags = list(run["flags"])
    if bundle["method"] == "fixture":
        flags.append("synthetic verdicts")
    return {"schema": "joulepick-repeat-report-v1", "run_sha256": run["run_sha256"],
            "scoring": bundle["method"], "evalplus_version": s["evalplus_version"],
            "worker": ({k: bundle["worker"][k] for k in ("platform", "python", "joulepick",
                                                          "evalplus_max_memory_bytes", "reference_check")}
                       if bundle["method"] == "evalplus-serial-v1" else None),
            "dataset_hashes": s["dataset_hashes"], "known_unpassable": s["selftest"]["known_unpassable"],
            "meter": s["sampler"]["source"], "scope": s["sampler"]["scope"],
            "analysis": {k: s["analysis"][k] for k in ("rule", "idle")},
            "repeats": s["repeats"], "files": files, "flags": flags,
            "budgets": [_pick(files, b, s["repeats"], flags) for b in budgets]}


def report(run_dir, verdicts, budgets=S.DEFAULT_BUDGETS_GB):
    """Read local JSON data only, leaving the run and any existing historical reports unchanged."""
    blob = _read(Path(verdicts))
    return dict(summarize(read_run(run_dir), json.loads(blob), budgets), verdicts_sha256=digest(blob))
