"""Turn a run folder into per-task energies, per-file summaries and the pick per budget.

Three kinds of finding come out of the checks:
  excluded  the file's energy is known to be wrong (no samples, no idle, poor coverage, a counter that
            does not cover the tasks, a model partly on the CPU under a GPU-only meter). The file is left
            out of picks, the frontier, the ratios and the tests, and the report says why.
  warning   the numbers may be off (unscored tasks, a reload inside a task, a retried request, scoring
            errors, a coarse counter). The file stays in, but a pick or runner-up carrying one gets the
            label "not valid: see flags".
  note      context for reading the numbers (decode speed changes, truncation, few solves, noisy idle, memory pressure).
"""
import bisect
from collections import Counter
import glob
import json
import math
import os
import random
import re
import statistics as st

from . import energy as E
from . import select as S

TOL_COVERAGE = 0.95          # power samples must cover 95% of task time ...
MIN_SAMPLES_FOR_TOL = 50     # ... judged once the task windows should hold 50 samples (one sample at a window
                             # edge moves coverage by a full gap, so a few-sample test run cannot be held to 95%)
FLOOR_COVERAGE = 0.5         # below this the log is unusable at any size
STALL_S = 5.0                # a hole longer than this inside the task span is warned
MAX_GAP_S = 1.0              # largest counter sampling gap allowed inside a task window
IDLE_SPREAD_NOTE = 0.10      # note when block idle powers differ by more than 10% of their median
NOISY_IDLE_IQR = 0.5         # note an idle window whose IQR exceeds half its median (P1's clean idle: 0.08)
RELOAD_S = 0.5               # a task whose load_duration exceeds this paid for a model reload
MIN_SOLVES = 10              # fewer solves make J/solve unstable
TRUNC_NOTE = 0.05            # share of answers stopped by the token cap
DRIFT_NOTE = 0.20            # median decode speed, first third against last third of a benchmark's tasks
RAM_SHARE_NOTE = 0.70        # a file larger than 70% of RAM on a Mac risks memory pressure
BOOT_N, BOOT_SEED = 1000, 20261206


def slug(tag):
    """The folder and file name of a model. A leading dot would hide the folder from the search for finished models."""
    s = tag.replace(":", "_").replace("/", "_")
    return "_" + s if s.startswith(".") else s


def read_json(path, default=None):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return default


def tag_size_quant(tag, details=None):
    """Nominal parameter count (billions) and quantization recipe. The tag text comes first, because P1's
    columns hold the nominal size the tag names (3, not 3.1); Ollama's model details fill what it lacks."""
    t = tag.lower()
    m = re.search(r"(?<![\w.])(\d+(?:\.\d+)?)b(?![a-z])", t.split(":", 1)[-1]) or re.search(r"(\d+(?:\.\d+)?)b\b", t)
    q = re.search(r"(iq\d\w*|q\d_k_[sml]|q\d_k|q\d_[01]|fp16|bf16|f16|f32)", t)
    quant = None
    if q:
        quant = q.group(1)
        quant = re.sub(r"_k", "_K", quant)
        quant = re.sub(r"_K_([sml])", lambda x: "_K_" + x.group(1).upper(), quant)
    size = float(m.group(1)) if m else None
    details = details or {}
    if quant is None and details.get("quantization_level"):
        ql = str(details["quantization_level"])
        quant = ql[0].lower() + ql[1:] if ql[:1] in ("Q", "F", "I", "B") else ql
    if size is None and details.get("parameter_size"):
        mm = re.match(r"\s*(\d+(?:\.\d+)?)\s*([BM])", str(details["parameter_size"]), re.I)
        if mm:
            size = float(mm.group(1)) / (1000.0 if mm.group(2).upper() == "M" else 1.0)
    return size, quant


# ----------------------------------------------------------------- loading a block

def _measurement_rows(path, errors, label):
    try:
        return E.read_jsonl(path, errors)
    except (OSError, UnicodeError, RecursionError):
        if errors is None:
            raise
        # A failed read must leave earlier reports intact, including on a rescore.
        raise SystemExit(f"The saved {label} file is damaged or unreadable. No report was written.") from None


def _meter_order(rows, errors):
    """Check capture order before sorting can conceal a clock reset or two readings at one instant."""
    if errors is not None:
        for i in range(1, len(rows)):
            if rows[i][0] <= rows[i - 1][0]:
                errors.append("meter timestamps must strictly increase")


def load_power_log(path, scope="rails", *, errors=None):
    """[(t, watts)] and [(t, hottest of CPU/GPU temperature)] from a macmon or mock power log."""
    rows, temps = [], []
    if not os.path.exists(path):
        return rows, temps
    for s in _measurement_rows(path, errors, "meter"):
        try:
            if not isinstance(s, dict):
                raise ValueError
            if "timestamp" in s:
                t = E.macmon_ts(s)
                rows.append((t, E.macmon_power(s, scope)))
                tp = s["temp"] if isinstance(s.get("temp"), dict) else {}
                vals = [v for v in (tp.get("cpu_temp_avg"), tp.get("gpu_temp_avg")) if isinstance(v, (int, float))]
                if vals:
                    temps.append((t, max(vals)))
            else:
                rows.append((float(E.reading(s["t"])), float(E.reading(s["w"]))))
        except (KeyError, ValueError, TypeError, OverflowError, OSError):
            if errors is not None:
                errors.append("invalid power reading")
    _meter_order(rows, errors)
    rows.sort()
    temps.sort()
    return rows, temps


def load_power_rows(path, scope="rails"):
    return load_power_log(path, scope)[0]


def load_counter(path, *, errors=None):
    """(Counter, [(t, temp_c)]) from an NVML-format log."""
    rows, temps = [], []
    if os.path.exists(path):
        for s in _measurement_rows(path, errors, "meter"):
            try:
                rows.append((float(E.reading(s["t"])), E.reading(s["e_mj"]) / 1000.0))
                if isinstance(s.get("temp_c"), (int, float)):
                    temps.append((float(s["t"]), float(s["temp_c"])))
            except (KeyError, TypeError, ValueError, OverflowError):
                if errors is not None:
                    errors.append("invalid counter reading")
    _meter_order(rows, errors)
    return E.Counter(rows), sorted(temps)


def block_metrics(bdir, slug_, datasets, *, errors=None):
    mets = []
    for ds in datasets:
        p = os.path.join(bdir, f"{slug_}.{ds}.metrics.jsonl")
        rows = _measurement_rows(p, errors, "task metrics") if os.path.exists(p) else []
        for m in rows:
            if errors is not None and not isinstance(m, dict):
                errors.append("invalid metric record")
                continue
            m.setdefault("dataset", ds)
            mets.append(m)
    return mets


def _verdict_fields(items):
    row = dict(items)
    if len(row) != len(items):
        raise ValueError("repeated field in verdict")
    return row


def _invalid_constant(value):
    raise ValueError("invalid JSON number")


def read_verdicts(path, *, warnings=None):
    """Read completed grading rows without concealing damage after a resumed write."""
    if not os.path.exists(path):
        return []
    rows = []
    malformed = invalid = 0
    # Preserve universal newlines, and isolate a bad UTF-8 byte to its own record.
    with open(path, encoding="utf-8", errors="surrogateescape") as stream:
        for line in stream:
            if not line.strip(" \t\r\n"):
                continue
            try:
                if re.search(r"[\udc80-\udcff]", line):
                    raise ValueError("invalid UTF-8")
                row = json.loads(line, object_pairs_hook=_verdict_fields, parse_constant=_invalid_constant)
            except (ValueError, RecursionError):
                malformed += 1
                continue
            task = row.get("task_id") if isinstance(row, dict) else None
            if not isinstance(task, str) or not task.strip():
                invalid += 1
                continue
            rows.append(row)
    if warnings is not None:
        if malformed:
            warnings.append(f"malformed grading lines: {malformed} (check the original .serial.jsonl)")
        if invalid:
            warnings.append(f"{invalid} scoring records with invalid task IDs")
    return rows


def block_verdicts(bdir, slug_, datasets, *, warnings=None):
    """Keep historical last-row totals, but flag ambiguous verdicts before overwriting."""
    out = {}
    invalid = duplicates = 0
    for ds in datasets:
        p = os.path.join(bdir, f"{slug_}.{ds}.serial.jsonl")
        for v in read_verdicts(p, warnings=warnings):
            task = v["task_id"]
            # Older rows can omit dataset. An explicit conflict is never safe.
            if v.get("dataset", ds) != ds:
                invalid += 1
            if (ds, task) in out:
                duplicates += 1
            out[(ds, task)] = v
    if warnings is not None:
        if invalid:
            warnings.append(f"{invalid} scoring records with conflicting datasets")
        if duplicates:
            warnings.append(f"{duplicates} duplicate scoring records (last verdict shown)")
    return out


def _complete_verdict(v):
    """A present row alone cannot establish a successful grading attempt."""
    states = v.get("base_status"), v.get("plus_status")
    return (v.get("error") is None and all(s in ("pass", "fail", "timeout") for s in states)
            and v.get("pass") is (states == ("pass", "pass")))


def block_answers(bdir, slug_, datasets):
    out = {}
    for ds in datasets:
        p = os.path.join(bdir, f"{slug_}.{ds}.samples.jsonl")
        for s in (E.read_jsonl(p) if os.path.exists(p) else []):
            out[(ds, s["task_id"])] = s.get("solution", "")
    return out


def finite_number(x):
    try:
        return type(x) in (float, int) and math.isfinite(x)
    except OverflowError:
        return False


def valid_task_window(row):
    """Never silently drop a task or round its start up to the end timestamp."""
    t, seconds = row.get("ts"), row.get("wall_s")
    return (finite_number(t) and t > 0 and finite_number(seconds) and seconds > 0
            and float(t) - float(seconds) < float(t))


def valid_idle(span):
    return (isinstance(span, (list, tuple)) and len(span) == 2
            and all(finite_number(t) for t in span) and span[0] < span[1])


def block_idle(block, kind, power=None, counter=None):
    """Idle samples (power) or idle watts (counter) over the block's idle window."""
    if not valid_idle(block.get("t_idle")):
        return [] if kind == "power" else float("nan")
    a, b = block["t_idle"]
    if kind == "power":
        return [w for t, w in power if a <= t <= b]
    return counter.mean_power(a, b)


def _load(b, kind, scope):
    """Read one block's energy log and metrics; returns a dict with everything the analysis needs."""
    pp = os.path.join(b["dir"], "power.jsonl")
    d = {"block": b, "metric_errors": [], "meter_errors": []}
    d["mets"] = block_metrics(b["dir"], b["slug"], b["datasets"], errors=d["metric_errors"])
    if kind == "power":
        d["power"], d["temps"] = load_power_log(pp, scope, errors=d["meter_errors"])
        d["idle"] = block_idle(b, kind, power=d["power"])
        d["idle_w"] = st.median(d["idle"]) if d["idle"] else float("nan")
    else:
        d["counter"], d["temps"] = load_counter(pp, errors=d["meter_errors"])
        d["idle_w"] = block_idle(b, kind, counter=d["counter"])
    return d


def _check_passes(loaded, session):
    """Reject ambiguous passes before pooling idle windows or averaging task energy."""
    planned = session.get("repeats")
    if "repeats" in session and (type(planned) is not int or planned < 1):
        raise SystemExit("session.json needs a positive integer repeat count")
    settings = session.get("settings") or {}
    counts = Counter((d["block"]["tag"], d["block"]["pass"]) for d in loaded)
    expected_ids = None
    first_tasks = {}
    for d in loaded:
        b, mets = d["block"], d["mets"]
        tag, number = b["tag"], b["pass"]
        issues = d["problems"] = []
        if counts[tag, number] != 1 or (planned is not None and number > planned):
            issues.append("duplicate or unplanned pass number")
        # A legacy single-pass resume can change the active model list.
        # Validate setup IDs when combining multiple passes of the same file.
        if "measurement_id" in b and (number > 1 or (planned or 1) > 1):
            if expected_ids is None:
                from .repeats import measurement_id
                try:
                    # Older setup IDs did not bind the server address.
                    expected_ids = (measurement_id(session), measurement_id(session, include_host=False))
                except KeyError:
                    expected_ids = ()
            if b["measurement_id"] not in expected_ids:
                issues.append("measurement setup does not match session.json")
        if any("n_tasks" in record and (type(record["n_tasks"]) is not int
                                       or record["n_tasks"] != len(mets)) for record in (settings, b)):
            issues.append("metric rows do not match the planned task count")
        keys = [(m.get("dataset"), m.get("task_id")) for m in mets]
        # Energy is indexed by task ID, while the grades also include the dataset.
        if (not all(isinstance(k, str) and k.strip() for pair in keys for k in pair)
                or len({tid for _, tid in keys}) != len(keys)
                or {ds for ds, _ in keys} != set(b["datasets"])):
            issues.append("missing, duplicate or inconsistent task identities")
        elif number == 1:
            first_tasks[tag] = set(keys)
        elif set(keys) != first_tasks.get(tag):
            issues.append("task identities differ from pass 1")


def serial_overlap(windows, d, source, interval_s, *, ordered=False):
    """Return 'invalid', 'legacy' or None. Repeat runs additionally require the planned task order."""
    spans = [(a, b) for _, a, b in windows]
    legacy = source == "macmon" and "measurement_id" not in d["block"] and bool(interval_s)
    if not ordered:
        # Measurements can be loaded in dataset order. The historical timestamp
        # exception only applies to adjacent tasks in their original order.
        sorted_spans = sorted(spans)
        legacy = legacy and spans == sorted_spans
        spans = sorted_spans
    sample_times = None
    for (lo, hi), (next_lo, next_hi) in zip(spans, spans[1:]):
        if not (lo < next_lo and hi < next_hi):
            return "invalid"
        if next_lo >= hi - 0.001:  # The serial runner rounds task durations to milliseconds.
            continue
        # Older Mac logs stamped the previous answer after writing it. Allow
        # descriptive results only when there is no sample to assign twice.
        if not legacy or hi - next_lo >= interval_s:
            return "invalid"
        if sample_times is None:
            sample_times = [t for t, _ in d["power"]]
        if bisect.bisect_left(sample_times, next_lo) != bisect.bisect_right(sample_times, hi):
            return "invalid"
    return "legacy" if sample_times is not None else None


def _problems(d, kind, interval_s=None, *, source=None, warnings=None):
    """Reasons a block's energy is known to be wrong (empty list when usable).
    interval_s: the requested sampling interval (from session.json); it sets how many samples the task
    windows should hold, so a degraded sampler cannot lower its own bar."""
    b, mets, out = d["block"], d["mets"], []
    if not valid_idle(b.get("t_idle")):
        return ["the block has no usable idle window"]
    if d.get("meter_errors"):
        return [f"the energy log contains {len(d['meter_errors'])} invalid meter reading(s)"]
    if d.get("metric_errors"):
        return ["invalid task metric record"]
    # The live runner also calls this gate before a completed pass exists.
    ids = [m.get("task_id") for m in mets]
    if (not all(isinstance(tid, str) and tid.strip() for tid in ids)
            or len(set(ids)) != len(ids)):
        return ["invalid or duplicate task identifier"]
    if "n_tasks" in b and (type(b["n_tasks"]) is not int or b["n_tasks"] != len(mets)):
        return ["metric rows do not match the planned task count"]
    if not mets or not all(valid_task_window(m) for m in mets):
        return ["invalid task window: each timestamp and duration must be finite and positive"]
    ws = E.windows(mets)
    first, last = min(a for _, a, _ in ws), max(z for _, _, z in ws)
    idle_end = b["t_idle"][1]
    begin, end = b.get("t_start", idle_end), b.get("t_end", last)
    # Same millisecond tolerance as repeat analysis. Dataset order can differ from time order.
    if not (finite_number(begin) and finite_number(end)
            and idle_end <= begin <= first + 0.001 and last <= end):
        return ["task windows fall outside the measurement period"]
    overlap = serial_overlap(ws, d, source if kind == "power" else None, interval_s)
    if overlap == "invalid":
        if kind == "counter":
            return ["overlapping task windows would count board energy more than once"]
        return ["overlapping task windows prevent serial energy attribution"]
    if overlap == "legacy" and warnings is not None:
        warnings.append("legacy task windows overlap between power samples")
    task_s = sum(m["wall_s"] for m in mets)
    if kind == "power":
        if not d["power"]:
            return ["the energy log has no readable samples"]
        if any(z < d["power"][0][0] or a > d["power"][-1][0] for _, a, z in ws):
            return ["insufficient coverage. A task window lies entirely outside the power log"]
        if max(w for _, w in d["power"]) <= 0:
            return ["the energy log reads zero power throughout"]
        if not d["idle"]:
            out.append("no energy samples in the idle window")
        cov = E.coverage(d["power"], mets)
        step = interval_s if interval_s and interval_s > 0 else st.median(E.gaps(d["power"]) or [float("nan")])
        need = TOL_COVERAGE if step > 0 and task_s / step >= MIN_SAMPLES_FOR_TOL else FLOOR_COVERAGE
        if not math.isfinite(cov):
            out.append("no task windows to measure")
        elif cov < need:
            out.append(f"energy samples cover {math.floor(1000 * cov + 1e-9) / 10:.1f}% of task time "    # rounded down, so
                       f"(needs {100 * need:.0f}%)")                                           # never "95% (needs 95%)"
        elif d["idle"] and task_s > 0:
            idx = [i for ii in E.assign(d["power"], mets)[0].values() for i in ii]
            busy = st.fmean(d["power"][i][1] for i in idx) if idx else 0.0
            if busy <= st.median(d["idle"]):
                out.append("power during the tasks was not above idle")
    else:
        c = d["counter"]
        if len(c.raw_t) < 2:
            return ["the energy log has no readable samples"]
        if not math.isfinite(d["idle_w"]):
            out.append("the energy counter does not cover the idle window")
        bad = sum(1 for _, a, z in ws if not math.isfinite(c.window(a, z)[0]))
        if bad:
            out.append(f"the energy counter does not cover {bad} task windows")
        if not c.monotonic():
            out.append("the energy counter went backwards")
        if not bad:
            span = c.window(first, last)[0]
            if not span > 0:
                out.append("the energy counter did not advance during the tasks")
    return out


def _stalls(d, kind, interval_s):
    """Warnings for holes in a power log that coverage alone lets through (gaps under the 1 s cap count as
    covered, and a task inside a hole gets 0 J)."""
    if kind != "power" or not d["power"] or not d["mets"]:
        return []
    out = []
    ws = E.windows(d["mets"])
    if not ws:
        return []
    a0, z0 = min(a for _, a, _ in ws), max(z for _, _, z in ws)
    ts = [t for t, _ in d["power"] if a0 <= t <= z0]
    big = max((ts[i] - ts[i - 1] for i in range(1, len(ts))), default=0.0)
    if big > STALL_S:
        out.append(f"the energy log stops for {big:.1f} s during the tasks")
    step = interval_s if interval_s and interval_s > 0 else 0.2
    # A task shorter than the requested interval can fall between two regular
    # readings. At a full interval or longer, even one unsampled task can
    # change the pick. Compare the recorded duration to avoid clock rounding.
    idx, durations = E.assign(d["power"], d["mets"])
    empty = sum(1 for tid, seconds in durations.items() if seconds >= step and not idx[tid])
    if empty:
        out.append(f"{empty} task windows hold no energy sample (counted as 0 J)")
    return out


def decode_drift(mets, datasets):
    """Notes when the median decode speed of the last third of a benchmark's tasks differs from the first
    third by more than 20%, either way. Compared within one benchmark, so HumanEval+ and MBPP+ prompts are
    not mixed. The cause is not named: on P1's Mac logs this ratio ran from 0.5 to 1.3 within one benchmark,
    so a change is not by itself a sign of heat."""
    out = []
    for ds in datasets:
        dec = [m["eval_count"] / (m["eval_duration_ns"] / 1e9) for m in mets
               if m.get("dataset") == ds and m.get("eval_count") and m.get("eval_duration_ns")]
        if len(dec) >= 30:
            k = len(dec) // 3
            f0, f1 = st.median(dec[:k]), st.median(dec[-k:])
            if f0 > 0 and abs(f1 / f0 - 1) > DRIFT_NOTE:
                out.append(f"{ds}: median decode speed went from {f0:.1f} tokens/s in the first third of tasks to "
                           f"{f1:.1f} in the last third; energy per task can change with it")
    return out


def block_problems(bdir, block, kind, scope="rails", interval_s=None):
    """Checks run at the end of a block, before it is marked complete."""
    b = dict(block, dir=bdir)
    return _problems(_load(b, kind, scope), kind, interval_s)


def _energy(d, kind, idle_w, rule, interval_s):
    """{task_id: marginal J}, {task_id: total J}, {task_id: covered s}, max counter gap."""
    mets = d["mets"]
    if kind == "power":
        power = d["power"]
        if rule == "count":
            marg = E.per_task_count(power, mets, idle_w, interval_s)
            tot = E.per_task_count(power, mets, 0.0, interval_s)
            cov_s = {tid: interval_s * len(ii) for tid, ii in E.assign(power, mets)[0].items()}
        else:
            marg = E.per_task_dt(power, mets, idle_w)
            tot = E.per_task_total_dt(power, mets)
            g = E.gaps(power)
            cov_s = {tid: sum(g[i] for i in ii) for tid, ii in E.assign(power, mets)[0].items()}
        return marg, tot, cov_s, 0.0
    res = E.per_task_counter(d["counter"], mets, idle_w)
    marg = {k: v[0] for k, v in res.items()}
    tot = {k: v[1] for k, v in res.items()}
    cov_s = {tid: sum(m["wall_s"] for m in mets if m["task_id"] == tid) for tid in res}
    gap = max((v[2] for v in res.values()), default=0.0)
    return marg, tot, cov_s, gap


def _load_energy(d, kind, idle_w):
    """Marginal energy of the untimed warm load, [end of idle window, first task]."""
    b = d["block"]
    if not b.get("t_idle") or not b.get("t_start"):
        return None
    a, z = b["t_idle"][1], b["t_start"]
    if kind == "power":
        power = d["power"]
        if not power:
            return None
        g = E.gaps(power)
        return sum(max(0.0, power[i][1] - idle_w) * g[i] for i in range(len(power)) if a < power[i][0] <= z)
    j, _ = d["counter"].window(a, z)
    return j - idle_w * (z - a) if math.isfinite(j) else None


def _temps(d):
    """Temperature near the first and the last task, if the log has it."""
    tt, b = d.get("temps") or [], d["block"]
    if not tt or not b.get("t_start") or not b.get("t_end"):
        return None
    inside = [x for t, x in tt if b["t_start"] <= t <= b["t_end"]]
    if len(inside) < 10:
        return None
    k = max(5, len(inside) // 20)
    return {"start": round(st.fmean(inside[:k]), 1), "end": round(st.fmean(inside[-k:]), 1)}


def _iqr_ratio(xs):
    if len(xs) < 8:
        return None
    q = st.quantiles(xs, n=4)
    m = st.median(xs)
    return (q[2] - q[0]) / m if m > 0 else None


def bootstrap_ratio(per_task, f, ref, n=BOOT_N, seed=BOOT_SEED):
    """95% interval of J/solve(f) / J/solve(ref), resampling tasks with replacement (paired)."""
    keys = sorted(set(per_task[f]) & set(per_task[ref]))
    if len(keys) < 10:
        return None
    ef = [per_task[f][k]["j"] for k in keys]
    sf = [1 if per_task[f][k]["solved"] else 0 for k in keys]
    er = [per_task[ref][k]["j"] for k in keys]
    sr = [1 if per_task[ref][k]["solved"] else 0 for k in keys]
    rng = random.Random(seed)
    idx_all = range(len(keys))
    out = []
    for _ in range(n):
        idx = rng.choices(idx_all, k=len(keys))
        a, b = sum(sf[i] for i in idx), sum(sr[i] for i in idx)
        if a == 0 or b == 0:
            continue
        r = (sum(er[i] for i in idx) / b)
        if r > 0:
            out.append((sum(ef[i] for i in idx) / a) / r)
    if len(out) < 0.9 * n:
        return None
    out.sort()
    return [out[int(0.025 * len(out))], out[min(len(out) - 1, int(0.975 * len(out)))]]


# ----------------------------------------------------------------- the whole run

def analyze(run_dir, reference=None, budgets=S.DEFAULT_BUDGETS_GB, rule=None, scope="rails",
            idle_mode=None, interval_s=None, sensitivity=True):
    """rule: 'dt' (gap-weighted, the default) or 'count' (P1's August rule, one nominal interval per sample).
    idle_mode: 'pooled' (median over all idle windows, as P1) or 'block' (each block's own idle).
    Both default to what the run recorded in session.json."""
    session = read_json(os.path.join(run_dir, "session.json"), {})
    an = session.get("analysis") or {}
    rule = rule or an.get("rule") or "dt"
    idle_mode = idle_mode or an.get("idle") or "pooled"
    kind = session.get("sampler", {}).get("kind", "power")
    if interval_s is None:
        interval_s = (session.get("sampler", {}).get("interval_ms") or 1000) / 1000.0
    order_list = session.get("models_order") or []
    sess_files = session.get("files") or {}
    notes = []

    blocks = []
    invalid_numbers = set()
    # Brackets in a run name are literal, even when another run would match the pattern.
    for bj in sorted(glob.glob(os.path.join(glob.escape(os.fspath(run_dir)), "blocks", "*", "block.json"))):
        b = read_json(bj)
        if not b or b.get("complete") is not True:
            continue
        b["dir"] = os.path.dirname(bj)
        b.setdefault("pass", 1)
        if order_list and b["tag"] not in order_list:
            notes.append(f"{b['tag']}: measured in this folder earlier but not named in this run; left out")
            continue
        want = (sess_files.get(b["tag"]) or {}).get("digest")
        if want and b.get("digest") and b["digest"] != want:
            notes.append(f"{b['tag']} pass {b['pass']}: measured from an older copy of the file (digest changed); "
                         "left out until it is measured again")
            continue
        if type(b["pass"]) is not int or b["pass"] < 1:
            invalid_numbers.add(b["tag"])
            continue
        blocks.append(b)
    if not blocks:
        raise SystemExit(f"no complete blocks in {run_dir}")
    order = {t: i for i, t in enumerate(order_list)}
    blocks.sort(key=lambda b: (order.get(b["tag"], 1e9), b["tag"], b["pass"]))
    loaded = [_load(b, kind, scope) for b in blocks]

    _check_passes(loaded, session)
    for d in loaded:
        if not d["problems"]:
            d["timing_warnings"] = []
            d["problems"] = _problems(d, kind, interval_s, source=session.get("sampler", {}).get("source"),
                                      warnings=d["timing_warnings"])
    usable = [d for d in loaded if not d["problems"]]

    if not usable:
        reason = "no file has usable energy data"
        if not any(math.isfinite(d["idle_w"]) for d in loaded):
            reason += ". The idle baseline cannot be measured. Check the idle windows and run `joulepick doctor`"
        raise SystemExit(reason + ":\n" + "\n".join(
            f"  {d['block']['tag']} pass {d['block']['pass']}: {'; '.join(d['problems'])}" for d in loaded))

    # ---- idle baseline
    if kind == "power":
        pool = [w for d in usable for w in d["idle"]]
        pooled = st.median(pool) if pool else float("nan")
    else:
        fin = [d["idle_w"] for d in usable if math.isfinite(d["idle_w"])]
        pooled = st.median(fin) if fin else float("nan")
    if not math.isfinite(pooled):
        raise SystemExit("no idle samples in any file's idle window, so the idle baseline cannot be measured. "
                         "The energy log is probably empty or unreadable: check `joulepick doctor`.")
    finite = [d["idle_w"] for d in usable if math.isfinite(d["idle_w"])]
    if len(finite) >= 2 and pooled > 0 and (max(finite) - min(finite)) / pooled > IDLE_SPREAD_NOTE:
        notes.append(f"idle power varied from {min(finite):.2f} to {max(finite):.2f} W across files")

    # ---- per block energy, grouped by file
    by_tag = {}
    for d in loaded:
        b = d["block"]
        idle_w = pooled if idle_mode == "pooled" else d["idle_w"]
        if idle_mode == "block" and not math.isfinite(idle_w):
            d["problems"].append("no idle baseline of its own (--idle block)")
        d["idle_used"] = idle_w
        if not d["problems"]:
            d["marg"], d["tot"], d["cov_s"], d["gap"] = _energy(d, kind, idle_w, rule, interval_s)
            if any(not math.isfinite(v) for v in d["marg"].values()):
                d["problems"].append("some task energies are not finite")
        by_tag.setdefault(b["tag"], []).append(d)

    per_task, files, ds_rows, excluded, excl_size = {}, {}, [], {}, {}
    ram = session.get("ram_bytes")

    def exclude(tag, reasons, block=None):
        excluded[tag] = list(reasons)
        lg = (block or {}).get("listed_gb")
        excl_size[tag] = lg if lg is not None else (sess_files.get(tag) or {}).get("listed_gb")

    for tag, ds_ in by_tag.items():
        first = next((d for d in ds_ if d["block"]["pass"] == 1), None)
        warn, info = [], []
        if first is None:
            exclude(tag, ["pass 1 is not complete"], ds_[0]["block"])
            continue
        b, mets = first["block"], first["mets"]
        good = [d for d in ds_ if not d["problems"]]
        bad = [d for d in ds_ if d["problems"]]
        if first["problems"]:
            exclude(tag, first["problems"], b)
            continue
        planned = session.get("repeats") or max(d["block"]["pass"] for d in ds_)
        passes_complete = not bad and tag not in invalid_numbers and len(good) == planned
        if not passes_complete:
            warn.append(f"incomplete measurement: {len(good)} of {planned} planned passes usable")
        for d in bad:
            info.append(f"pass {d['block']['pass']} left out: {'; '.join(d['problems'])}")
        if kind == "counter" and b.get("size_vram") is not None and b.get("size_loaded") \
                and b["size_vram"] < b["size_loaded"]:
            share = 100.0 * (1 - b["size_vram"] / b["size_loaded"])
            exclude(tag, [f"{share:.0f}% of the model ran on the CPU, which the GPU meter does not see; "
                          "its energy is not comparable"], b)
            continue
        if kind == "counter" and (b.get("size_vram") is None or not b.get("size_loaded")):
            warn.append("could not confirm that the model was fully on the GPU (Ollama did not report it)")
        for d in good:
            warn += [f"pass {d['block']['pass']}: {x}" for x in d["timing_warnings"]]
            warn += [f"pass {d['block']['pass']}: {x}" for x in _stalls(d, kind, interval_s)]

        grade_warnings = []
        verd = block_verdicts(b["dir"], b["slug"], b["datasets"], warnings=grade_warnings)
        unexpected = verd.keys() - {(m["dataset"], m["task_id"]) for m in mets}
        if unexpected:
            grade_warnings.append(f"{len(unexpected)} verdicts outside measured tasks")
        warn.extend(grade_warnings)
        # ---- warnings (withhold a label)
        missing = [m["task_id"] for m in mets if (m["dataset"], m["task_id"]) not in verd]
        if missing:
            warn.append(f"{len(missing)} tasks not scored")
        errs = sum(1 for v in verd.values() if not _complete_verdict(v))
        if errs:
            warn.append(f"{errs} failed, incomplete or inconsistent scoring records")
        solves_doubtful = bool(missing or errs or grade_warnings)
        for d in good:
            rel = [(m["task_id"], (m.get("load_duration_ns") or 0) / 1e9) for m in d["mets"]
                   if (m.get("load_duration_ns") or 0) / 1e9 > RELOAD_S]
            if rel:
                warn.append(f"pass {d['block']['pass']}: the model was reloaded inside {len(rel)} timed task(s), "
                            f"first {rel[0][0]} ({rel[0][1]:.1f} s)")
            retr = sum(1 for m in d["mets"] if m.get("retried"))
            if retr:
                warn.append(f"pass {d['block']['pass']}: {retr} request(s) failed once and were retried; "
                            "the failed attempt's energy is not counted")
            if kind == "counter" and d["gap"] > MAX_GAP_S:
                warn.append(f"pass {d['block']['pass']}: energy counter gap of {d['gap']:.2f} s inside a task window")
            if d["block"].get("other_models_loaded"):
                warn.append(f"pass {d['block']['pass']}: other models were loaded at the same time: "
                            + ", ".join(d["block"]["other_models_loaded"]))

        # ---- per task energy: mean over the usable passes
        rows = {}
        keys = [(m["dataset"], m["task_id"]) for m in mets]
        for m in mets:
            k, tid = (m["dataset"], m["task_id"]), m["task_id"]
            v = verd.get(k, {})
            js = [d["marg"][tid] for d in good if tid in d["marg"]]
            jt = [d["tot"][tid] for d in good if tid in d["tot"]]
            cs = [d["cov_s"].get(tid, 0.0) for d in good]
            rows[k] = {"j": st.fmean(js) if js else float("nan"), "j_total": st.fmean(jt) if jt else float("nan"),
                       "solved": bool(v.get("pass")), "base": v.get("base_status") == "pass", "scored": bool(v),
                       "cov_s": st.fmean(cs) if cs else 0.0, "m": m}
        if any(not math.isfinite(r["j"]) for r in rows.values()):
            exclude(tag, ["some task energies are missing"], b)
            continue
        per_task[tag] = rows
        solves = sum(1 for r in rows.values() if r["solved"])

        # ---- notes (context only)
        if kind == "counter":
            neg = sum(1 for r in rows.values() if r["j"] < 0)
            if neg:
                info.append(f"{neg} tasks measured below idle energy")
        if solves < MIN_SOLVES:
            info.append(f"J/solve rests on only {solves} solved tasks")
        trunc = sum(1 for m in mets if m.get("done_reason") == "length")
        if mets and trunc / len(mets) > TRUNC_NOTE:
            info.append(f"{100 * trunc / len(mets):.0f}% of answers stopped at the token cap, which then decides solves")
        info += decode_drift(mets, b["datasets"])
        temps = _temps(first)
        if ram and kind == "power" and b.get("size_bytes") and b["size_bytes"] > RAM_SHARE_NOTE * ram:
            info.append(f"the file is {100 * b['size_bytes'] / ram:.0f}% of RAM; memory pressure and swap energy "
                        "are not in the measured rails")
        if kind == "power":
            for d in ds_:
                r_ = _iqr_ratio(d.get("idle") or [])
                if r_ is not None and r_ > NOISY_IDLE_IQR:
                    info.append(f"pass {d['block']['pass']}: noisy idle window (IQR {100 * r_:.0f}% of the median); "
                                "was something else running?")
        pass_jps = []
        for d in good:
            e = sum(d["marg"].get(tid, 0.0) for _, tid in keys)
            pass_jps.append(e / solves if solves else float("inf"))
        if len(good) > 1:
            ans1 = block_answers(b["dir"], b["slug"], b["datasets"])
            for d in good:
                if d is first:
                    continue
                db = d["block"]
                ansk = block_answers(db["dir"], db["slug"], db["datasets"])
                diff = sum(1 for k in keys if ansk.get(k) != ans1.get(k))
                if diff:
                    info.append(f"pass {db['pass']}: {diff} answers differ from pass 1 (solves come from pass 1)")
        size_b, quant = tag_size_quant(tag, (sess_files.get(tag) or {}).get("details"))
        le = [x for x in (_load_energy(d, kind, d["idle_used"]) for d in good) if x is not None]
        files[tag] = {"slug": b["slug"], "size_bytes": b.get("size_bytes"), "listed_gb": b.get("listed_gb"),
                      "idle_w": first["idle_used"], "block_idle_w": first["idle_w"], "warnings": warn, "notes": info,
                      "load_s": b.get("load_s"), "load_j_marginal": round(st.fmean(le), 2) if le else None,
                      "size_b": size_b, "quant": quant, "digest": b.get("digest"), "passes": len(good),
                      "pass_j_per_solve": [round(x, 3) if math.isfinite(x) else None for x in pass_jps],
                      "pass_spread": ((max(pass_jps) - min(pass_jps)) / st.fmean(pass_jps)
                                      if len(pass_jps) > 1 and all(math.isfinite(x) for x in pass_jps)
                                      and st.fmean(pass_jps) > 0 else None),
                      "solves_doubtful": solves_doubtful, "passes_complete": passes_complete,
                      "temp_c": temps, "size_vram": b.get("size_vram"), "size_loaded": b.get("size_loaded")}
        for ds in b["datasets"]:
            row = dataset_row(tag, b["slug"], ds, rows, size_b, quant, b)
            row["complete"] = passes_complete and not solves_doubtful
            ds_rows.append(row)

    for tag in [t for t in order_list if t not in files and t not in excluded]:
        exclude(tag, ["not measured yet (no complete block)" if tag not in by_tag else "not analysed"])
    if not files:
        raise SystemExit("no file has usable energy data:\n" + "\n".join(f"  {t}: {'; '.join(r)}"
                                                                       for t, r in excluded.items()))

    # A task never attempted by the other file is not a paired failure.
    panel = next(iter(per_task.values())).keys()
    if any(rows.keys() != panel for rows in per_task.values()):
        raise SystemExit("cannot compare files that did not measure the same tasks. "
                         "Check pass 1 dataset and task IDs in the original logs.")

    summary = S.summarize({f: {k: {"j": v["j"], "solved": v["solved"]} for k, v in r.items()}
                           for f, r in per_task.items()})
    sizes = {f: files[f]["listed_gb"] for f in files}
    want_ref = reference or session.get("reference") or next(iter(files))
    if want_ref in summary:
        reference = want_ref
    elif want_ref in excluded or want_ref in order:
        reference = next(t for t in (order_list or list(files)) if t in summary)
        notes.append(f"reference {want_ref} is excluded or not measured yet; ratios use {reference}")
    else:
        raise SystemExit(f"reference {want_ref!r} is not among the measured files {list(summary)}")
    rat = S.ratios(summary, reference)
    ci = {f: (None if f == reference else bootstrap_ratio(per_task, f, reference)) for f in summary}
    fr = S.frontier(summary)
    pk = S.picks(summary, sizes, budgets)
    # all-pairs Holm, as P1 labels a lead "significant" only when it survives correction over every pair
    tags = list(summary)
    pairs = []
    for i in range(len(tags)):
        for j in range(i + 1, len(tags)):
            a, c = summary[tags[i]]["solved_set"], summary[tags[j]]["solved_set"]
            pairs.append(((tags[i], tags[j]), S.mcnemar_p(len(a - c), len(c - a))))
    hp = S.holm(pairs)
    hget = lambda x, y: hp.get((x, y), hp.get((y, x)))  # noqa: E731
    # The adjustment depends on every measured pair, even outside the listed budget.
    doubtful = [t for t in tags if files[t]["solves_doubtful"]]
    if doubtful and any(r["runner_up"] for r in pk):
        notes.append("Holm comparisons withheld. All files in the analysis contribute, "
                     "including files above the budget with doubtful grades.")
    for r in pk:
        if r["runner_up"]:
            r["p_holm_all_pairs"] = None if doubtful else hget(r["pick"], r["runner_up"])
            sig = r["p_holm_all_pairs"] is not None and r["p_holm_all_pairs"] < 0.05 and r["pick_only"] > r["runner_only"]
            r["label"] = "significant lead" if sig else "lead unresolved"
        else:
            r["p_holm_all_pairs"], r["label"] = None, ("only file that fits" if r["pick"] else "no file fits")
        r["pick_on_frontier"] = r["pick"] in fr if r["pick"] else None
        r["energy_note"] = (S.energy_note(r, summary, sizes, hget)
                            if not doubtful and r["label"] == "lead unresolved" else None)
        fits = lambda size: size is not None and size <= r["budget_gb"] + 1e-9  # noqa: E731
        why = [f for f in (r["pick"], r["runner_up"]) if f and files[f]["warnings"]]
        why += [t for t, z in excl_size.items() if fits(z)]                   # a left-out file might be the pick
        why += [f for f in doubtful if f not in why and (r["runner_up"] or fits(sizes[f]))]
        why += [f for f in summary if fits(sizes[f]) and not files[f]["passes_complete"] and f not in why]
        r["not_valid_because"] = why
        if why:
            r["label"] = "not valid: see flags"
            r["energy_note"] = None
        elif r["pick"] and not summary[r["pick"]]["solves"]:
            # Preserve the descriptive order while marking an unusable first place.
            r["label"] = "withheld (zero solves)"

    res = {"scoring_mode": "legacy-first-pass", "run_dir": run_dir, "session": session, "kind": kind, "rule": rule, "scope": scope,
           "idle_mode": idle_mode, "idle_pooled_w": pooled, "files": files, "excluded": excluded,
           "summary": summary, "per_task": per_task, "dataset_rows": ds_rows, "reference": reference,
           "ratios": rat, "ratio_ci95": ci, "frontier": fr, "picks": pk, "notes": notes, "budgets": list(budgets),
           "idle_sensitivity": None}
    # ---- does any pick depend on the idle rule?
    if sensitivity:
        other = "block" if idle_mode == "pooled" else "pooled"
        try:
            alt = analyze(run_dir, reference=reference, budgets=budgets, rule=rule, scope=scope,
                          idle_mode=other, interval_s=interval_s, sensitivity=False)
            ch = [{"budget_gb": a["budget_gb"], idle_mode: a["pick"], other: z["pick"]}
                  for a, z in zip(pk, alt["picks"]) if a["pick"] != z["pick"]]
            both = [f for f in rat if f in alt["ratios"] and math.isfinite(rat[f]) and math.isfinite(alt["ratios"][f])
                    and rat[f] > 0]
            move = max((abs(alt["ratios"][f] / rat[f] - 1) for f in both), default=None)
            res["idle_sensitivity"] = {
                "other_rule": other, "changed": ch, "max_ratio_change": move,
                "frontier_changed": sorted(set(fr) ^ set(alt["frontier"])),
                "exclusions_differ": sorted(set(res["excluded"]) ^ set(alt["excluded"]))}
        except SystemExit as e:
            res["idle_sensitivity"] = {"other_rule": other, "error": str(e)}
    res["flags"] = flags_text(res)
    return res


def flags_text(res):
    """All findings as plain lines, most serious first."""
    out = [f"{t}: EXCLUDED, {'; '.join(r)}" for t, r in res["excluded"].items()]
    out += [f"{t}: {w}" for t, f in res["files"].items() for w in f["warnings"]]
    out += list(res["notes"])
    out += [f"{t}: {n}" for t, f in res["files"].items() for n in f["notes"]]
    return out


def slope_per_100_tasks(xs, ys):
    """P1's aggregate.py: least-squares slope of decode rate against task index, per 100 tasks."""
    n = len(xs)
    if n < 10:
        return None
    mx, my = st.fmean(xs), st.fmean(ys)
    den = sum((x - mx) ** 2 for x in xs)
    return None if den == 0 else 100.0 * sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den


def dataset_row(tag, sl, ds, rows, size_b, quant, block):
    """One row of per_file_summary.csv, with P1's columns and P1's aggregate.py definitions
    (energy and solves from joulepick's own rule and serial scoring)."""
    mets = [v["m"] for (d, _), v in rows.items() if d == ds]
    vals = [v for (d, _), v in rows.items() if d == ds]
    r = {"config": f"{sl}.{ds}", "complete": bool(block.get("complete")), "dataset": ds,
         "n_tasks": len(mets), "size_b": size_b, "quant": quant}
    dec = [t["eval_count"] / (t["eval_duration_ns"] / 1e9) for t in mets
           if t.get("eval_count") and t.get("eval_duration_ns")]
    pre = [t["prompt_eval_count"] / (t["prompt_eval_duration_ns"] / 1e9) for t in mets
           if t.get("prompt_eval_count") and t.get("prompt_eval_duration_ns")]
    if dec:
        r["decode_tps_mean"] = round(st.fmean(dec), 2)
        r["decode_tps_median"] = round(st.median(dec), 2)
        r["decode_tps_p10"] = round(sorted(dec)[max(0, int(0.1 * len(dec)) - 1)], 2)
        idx = [i for i, t in enumerate(mets) if t.get("eval_count") and t.get("eval_duration_ns")]
        s = slope_per_100_tasks(idx, dec)
        r["decode_slope_per100"] = round(s, 2) if s is not None else None
        if len(dec) >= 40:
            k = max(5, len(dec) // 10)
            r["decode_cold_first10pct"] = round(st.fmean(dec[:k]), 2)
            r["decode_warm_last10pct"] = round(st.fmean(dec[-k:]), 2)
    if pre:
        r["prefill_tps_median"] = round(st.median(pre), 1)
    r["wall_s_total"] = round(sum(t.get("wall_s") or 0 for t in mets), 1)
    r["out_tokens_total"] = sum(t.get("eval_count") or 0 for t in mets)
    r["truncated_frac"] = round(sum(1 for t in mets if t.get("done_reason") == "length") / len(mets), 3) if mets else None
    em = sum(v["j"] for v in vals)
    et = sum(v["j_total"] for v in vals)
    cov = sum(v["cov_s"] for v in vals)
    r["energy_j_marginal"] = round(em, 1)
    r["energy_j_total"] = round(et, 1)
    r["energy_coverage_s"] = int(round(cov))
    r["power_w_mean_active"] = round(et / cov, 2) if cov else None
    r["mj_per_token_marginal"] = round(1000 * em / r["out_tokens_total"], 2) if r["out_tokens_total"] else None
    n = sum(1 for v in vals if v.get("scored", True))
    base = sum(1 for v in vals if v["base"])
    plus = sum(1 for v in vals if v["solved"])
    r["n_scored"] = n
    r["pass1_base"] = round(base / n, 4) if n else None
    r["pass1_plus"] = round(plus / n, 4) if n else None
    r["j_per_solve_marginal"] = round(em / plus, 1) if plus else None
    return r
