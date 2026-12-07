"""Per-task marginal energy from power logs.

Ported from the paper's (P1's) energy code; with P1's raw logs it reproduces all 13,008 published
per-task energies (joulepick p1-check --logs). Pure Python, no numpy.

Two kinds of log:
  power samples   [(epoch_s, watts)]      Apple Silicon (macmon); each sample is counted once, in the
                                          first task window that holds it
  energy counter  [(epoch_s, joules)]     NVIDIA (NVML total-energy counter); a window's energy is the
                                          counter difference, linearly interpolated at the window edges

Marginal energy subtracts the idle baseline: per sample max(0, P - idle) for power samples (P1's rule),
or E_window - idle_W * window_s for a counter.
"""
import bisect
import json
import re
import statistics
from datetime import datetime

RAILS = ("cpu_power", "gpu_power", "ram_power")      # P1's scope: CPU, GPU and memory rails


def read_jsonl(path):
    out = []
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:      # torn last line from an interrupted writer
                    pass
    return out


# ----------------------------------------------------------------- Apple Silicon (macmon)

SCOPE_KEYS = {"rails": RAILS, "gpu_mem": ("gpu_power", "ram_power", "gpu_ram_power"), "gpu": ("gpu_power",),
              "system": ("sys_power",)}


def macmon_power(sample, scope="rails"):
    """Power of one macmon sample in watts for a scope. A sample without the scope's fields raises KeyError,
    so a macmon that renamed them leaves an unreadable log instead of one that reads zero watts."""
    if scope not in SCOPE_KEYS:
        raise ValueError(f"unknown scope {scope!r}")
    return sum(float(sample[k] or 0.0) for k in SCOPE_KEYS[scope])


_FRACTION = re.compile(r"(\.\d{6})\d+")


def macmon_ts(sample):
    """Epoch seconds from macmon's ISO timestamp. Python 3.9 and 3.10 reject a 'Z' suffix and more than six
    fraction digits, so both are normalised first."""
    ts = sample["timestamp"]
    if ts.endswith("Z"):
        ts = ts[:-1] + "+00:00"
    return datetime.fromisoformat(_FRACTION.sub(r"\1", ts)).timestamp()


def load_macmon(paths, scope="rails"):
    """[(epoch_s, watts)] sorted by time, from macmon `pipe` JSON lines."""
    rows = []
    for p in paths:
        for s in read_jsonl(p):
            try:
                rows.append((macmon_ts(s), macmon_power(s, scope)))
            except (KeyError, ValueError, TypeError):
                continue
    rows.sort(key=lambda r: r[0])
    return rows


def idle_median(watts):
    watts = list(watts)
    if not watts:
        raise ValueError("no idle samples")
    return statistics.median(watts)


def windows(metrics):
    """Task windows [ts - wall_s, ts] in log order, as P1's generate.py records them."""
    return [(t["task_id"], t["ts"] - t["wall_s"], t["ts"]) for t in metrics if t.get("ts") and t.get("wall_s")]


def assign(power, metrics):
    """Each sample goes to the first task window that holds it (P1's rule).
    Returns {task_id: [sample indices]} and {task_id: window seconds}."""
    ts = [r[0] for r in power]
    used = bytearray(len(power))
    idx, wins = {}, {}
    for t in metrics:
        tid = t["task_id"]
        idx.setdefault(tid, [])
        if t.get("ts") and t.get("wall_s"):
            lo = bisect.bisect_left(ts, t["ts"] - t["wall_s"])
            hi = bisect.bisect_right(ts, t["ts"])
            for i in range(lo, hi):
                if not used[i]:
                    used[i] = 1
                    idx[tid].append(i)
            wins[tid] = wins.get(tid, 0.0) + t["wall_s"]
    return idx, wins


def per_task_count(power, metrics, idle_w, interval_s=1.0):
    """P1's count rule: each sample contributes max(0, P - idle) * interval. {task_id: marginal J}."""
    idx, _ = assign(power, metrics)
    return {tid: sum(max(0.0, power[i][1] - idle_w) * interval_s for i in ii) for tid, ii in idx.items()}


def gaps(power, cap=1.0):
    """Weight of each sample: time since the previous sample, capped (the first gets the median gap)."""
    w = [min(cap, power[i][0] - power[i - 1][0]) for i in range(1, len(power))]
    first = statistics.median(w) if w else 0.0
    return [first] + w


def per_task_dt(power, metrics, idle_w, cap=1.0):
    """Gap-weighted count rule: each sample weighs its real gap (capped), not a nominal interval.
    macmon asked for 200 ms delivers about 0.209 s, so a nominal interval would undercount by about 4%."""
    g = gaps(power, cap)
    idx, _ = assign(power, metrics)
    return {tid: sum(max(0.0, power[i][1] - idle_w) * g[i] for i in ii) for tid, ii in idx.items()}


def per_task_total_dt(power, metrics, cap=1.0):
    """Total (not idle-subtracted) energy per task with the gap-weighted rule."""
    g = gaps(power, cap)
    idx, _ = assign(power, metrics)
    return {tid: sum(power[i][1] * g[i] for i in ii) for tid, ii in idx.items()}


def coverage(power, metrics, cap=1.0):
    """Gap-weighted sampled time inside task windows over total window time (1.0 = fully covered)."""
    g = gaps(power, cap)
    idx, wins = assign(power, metrics)
    tot = sum(wins.values())
    return sum(g[i] for ii in idx.values() for i in ii) / tot if tot else float("nan")


# ----------------------------------------------------------------- energy counter (NVML)

class Counter:
    """Cumulative energy series [(epoch_s, joules)], reduced to change points (NVML updates the counter
    about every 20 to 100 ms, so repeated values are kept only at their first sample)."""

    def __init__(self, rows):
        rows = sorted(rows)
        keep = []
        for i, (t, e) in enumerate(rows):
            if i == 0 or i == len(rows) - 1 or e != rows[i - 1][1]:
                keep.append((t, e))
        self.raw_t = [r[0] for r in rows]
        self.t = [r[0] for r in keep]
        self.e = [r[1] for r in keep]

    def at(self, x):
        t, e = self.t, self.e
        if not t:
            return float("nan")
        if x <= t[0]:
            return e[0]
        if x >= t[-1]:
            return e[-1]
        i = bisect.bisect_right(t, x)
        t0, t1, e0, e1 = t[i - 1], t[i], e[i - 1], e[i]
        return e0 + (e1 - e0) * (x - t0) / (t1 - t0) if t1 > t0 else e1

    def window(self, a, b):
        """(joules over [a, b], largest raw sampling gap touching the window); nan if not bracketed."""
        rt = self.raw_t
        if len(rt) < 2 or a < rt[0] - 1e-3 or b > rt[-1] + 1e-3:
            return float("nan"), float("inf")
        i0 = max(bisect.bisect_right(rt, a) - 1, 0)
        i1 = min(bisect.bisect_left(rt, b), len(rt) - 1)
        gap = max((rt[i] - rt[i - 1] for i in range(i0 + 1, i1 + 1)), default=float("inf"))
        return self.at(b) - self.at(a), gap

    def mean_power(self, a, b):
        j, _ = self.window(a, b)
        return j / (b - a) if b > a else float("nan")

    def monotonic(self):
        return all(self.e[i] >= self.e[i - 1] for i in range(1, len(self.e)))


def per_task_counter(counter, metrics, idle_w):
    """{task_id: (marginal J, total J, max gap s)} from an energy counter."""
    out = {}
    for tid, a, b in windows(metrics):
        j, gap = counter.window(a, b)
        m, tot, g = out.get(tid, (0.0, 0.0, 0.0))
        out[tid] = (m + j - idle_w * (b - a), tot + j, max(g, gap))
    return out
