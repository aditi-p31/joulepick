"""Offline, whole-device-window estimates. Independent of the paper's task accounting and model selection."""
from bisect import bisect_left, bisect_right
from decimal import Decimal
import json
import math
import sys

from . import energy as E


class Invalid(ValueError):
    """An input problem safe to show without copying private log contents."""


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise Invalid("duplicate key")
    return obj


def _rows(path, role, parse):
    with open(path, encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line, object_pairs_hook=_unique)
                if not isinstance(row, dict):
                    raise ValueError
                yield parse(row)
            except (KeyError, TypeError, ValueError, OverflowError, OSError, RecursionError):
                raise Invalid(f"invalid {role} on line {number}") from None


def _time(t):
    if type(t) not in (int, float) or not math.isfinite(t):
        raise ValueError
    return float(t)


def _window(row):
    name = row["task_id"]
    if not isinstance(name, str) or not name.strip() or not name.isprintable():
        raise ValueError
    if "ts" in row or "wall_s" in row:
        if "start_s" in row or "end_s" in row:
            raise ValueError
        stop = _time(row["ts"])
        # Subtract in decimal so adjacent 0.1 s tasks ending at 0.2 and 0.3
        # stay adjacent. A genuine overlap, however short, is still reported.
        duration = _time(row["wall_s"])
        start = _time(float(Decimal(str(stop)) - Decimal(str(duration))))
    else:
        start, stop = _time(row["start_s"]), _time(row["end_s"])
    if not start < stop or not math.isfinite(stop - start):
        raise ValueError
    return start, stop, name


def _sample(row, meter):
    if meter == "macmon":
        # Do not let the reader's local time zone change the chosen window.
        return E.macmon_ts(row, require_offset=True), E.macmon_power(row), tuple(row[key] for key in E.RAILS)
    if meter == "counter":
        if type(row["e_mj"]) is not int:
            raise ValueError
        return _time(row["t"]), E.reading(row["e_mj"]), ()
    return _time(row["t"]), E.reading(row["w"]), ()


class _Log:
    """Joules in consecutive intervals. The first sample anchors time, with no extrapolation."""
    def __init__(self, path, meter, max_gap_ms):
        self.max_gap_ms = max_gap_ms
        self.counter = meter == "counter"
        self.points = [] if meter == "point" else None
        self.t, self.j = [], []
        self.zero = set(E.RAILS) if meter == "macmon" else set()
        for t, value, rails in _rows(path, "meter reading", lambda r: _sample(r, meter)):
            if self.t:
                gap = t - self.t[-1]
                if not (0 < gap < math.inf):
                    raise Invalid("meter timestamps must strictly increase")
                # Subtract the integer mJ origin before converting to float.
                if self.counter:
                    delta = (value - last) / 1000
                elif self.points is not None:
                    delta = (last / 2 + value / 2) * gap
                else:
                    delta = value * gap
                if delta < 0 or not math.isfinite(delta):
                    raise Invalid("decreasing counter or invalid energy interval")
                self.j.append(delta)
                self.zero.difference_update(k for k, w in zip(E.RAILS, rails) if w > 0)
            if self.points is not None:
                self.points.append(value)
            self.t.append(t)
            last = value
        if not self.j:
            raise Invalid("at least two meter readings are required")
        if meter == "macmon" and not any(self.j):
            raise Invalid("macmon reports zero power throughout, check the meter before measuring")

    def estimate(self, start, stop):
        """Prorate boundary intervals and expose how much the split depends on interpolation."""
        left, right = bisect_right(self.t, start) - 1, bisect_left(self.t, stop)
        if left < 0 or right >= len(self.t):
            return {"reason": "outside_log", "energy_j": None}
        largest = max(self.t[i + 1] - self.t[i] for i in range(left, right))
        # Subtracting two epoch seconds can incur an ulp of roundoff.
        tol = max(math.ulp(start), math.ulp(stop), math.ulp(largest))
        if largest > self.max_gap_ms / 1000 + tol:
            return {"reason": "sampling_gap", "energy_j": None, "largest_gap_ms": largest * 1000}
        whole, partial, weighted = [], [], []
        for i in range(left, right):
            a, b, j = self.t[i], self.t[i + 1], self.j[i]
            if start <= a and b <= stop:
                whole.append(j)
            else:
                partial.append(j)
                lo, hi = max(a, start), min(b, stop)
                if self.points is None:
                    weighted.append(j * ((hi - lo) / (b - a)))
                else:
                    # For a straight line, the average on the clipped portion is
                    # the average of its interpolated endpoints. Avoid adding
                    # epoch timestamps or extrapolating outside this segment.
                    left_w, right_w = self.points[i], self.points[i + 1]
                    fraction = ((lo - a) / (b - a) + (hi - a) / (b - a)) / 2
                    mean_w = (1 - fraction) * left_w + fraction * right_w
                    weighted.append(mean_w * (hi - lo))
        estimate = math.fsum(whole + weighted)
        if self.counter and estimate == 0:
            return {"reason": "counter_unchanged", "energy_j": None}
        # Point readings alone give no total for a crossing interval.
        bounds = None if self.points is not None else [math.fsum(whole), math.fsum(whole + partial)]
        return {"energy_j": estimate, "whole_intervals": len(whole), "partial_intervals": len(partial),
                "largest_gap_ms": largest * 1000,
                "boundary_range_j": bounds}


def _merge(windows):
    """Build the union and identify every overlapping window, including nested requests."""
    union, conflicts = [], set()
    for a, b, name in sorted(windows):
        if not union or a > union[-1][1]:
            union.append((a, b))
            furthest = name
        else:
            start, end = union[-1]
            if a < end:  # adjacent phases can share an edge
                conflicts.update((furthest, name))
            if b > end:
                union[-1] = start, b
                furthest = name
    return union, conflicts


def audit(samples, windows, meter, max_gap_ms, min_whole_intervals=0):
    """Compare windows on one clock, one meter and one device. Never split concurrent requests."""
    if meter not in ("macmon", "power", "counter", "point") or not 0 < max_gap_ms < math.inf:
        raise Invalid("choose a meter and a positive finite maximum gap in ms")
    if type(min_whole_intervals) is not int or min_whole_intervals < 0:
        raise Invalid("--min-whole-intervals must be a nonnegative integer")
    log = _Log(samples, meter, max_gap_ms)
    spans = list(_rows(windows, "window", _window))
    if not spans or len({name for a, b, name in spans}) != len(spans):
        raise Invalid("supply at least one window and use unique task IDs")
    union, conflicts = _merge(spans)
    results = []
    for a, b, name in spans:
        value = {"reason": "overlap", "energy_j": None} if name in conflicts else log.estimate(a, b)
        if value["energy_j"] is not None and value["whole_intervals"] < min_whole_intervals:
            value.update(energy_j=None, reason="insufficient_intervals")
        results.append({"task_id": name, **value})
    totals = [log.estimate(a, b)["energy_j"] for a, b in union]
    policy = {"min_whole_intervals": min_whole_intervals} if min_whole_intervals else {}
    return {"meter": meter, "max_gap_ms": max_gap_ms, **policy, "readings": len(log.t),
            "scope": {"macmon": "CPU + GPU + memory rails", "power": "supplied mean power",
                      "point": "supplied power samples", "counter": "supplied cumulative counter"}[meter],
            "method": ("Gross joules including idle. Assumes linear power changes between sampled points."
                       if meter == "point" else "Gross joules including idle. Assumes uniform power inside each meter interval."),
            "zero_throughout": sorted(log.zero), "windows": len(spans),
            "with_estimate": sum(v["energy_j"] is not None for v in results),
            "union_j": None if None in totals else math.fsum(totals), "results": results}


def _display(value):
    """Remove binary roundoff noise in the CLI without rounding a small reading to zero."""
    if isinstance(value, float):
        return float(format(value, ".12g"))
    if isinstance(value, list):
        return [_display(item) for item in value]
    if isinstance(value, dict):
        return {k: _display(v) for k, v in value.items()}
    return value


def command(args):
    try:
        report = audit(args.samples, args.windows, args.meter, args.max_gap_ms, args.min_whole_intervals or 0)
        print(json.dumps(_display(report), indent=2, allow_nan=False))
    except Invalid as exc:
        print(f"windows: {exc}", file=sys.stderr)
        return 2
    except (OSError, ValueError, ArithmeticError):
        print("windows: unreadable inputs or invalid numerical values", file=sys.stderr)
        return 2
    return int(report["with_estimate"] != report["windows"])
