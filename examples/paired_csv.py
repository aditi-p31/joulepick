"""Describe one pair of configs from an existing per_task_energy.csv. No scoring or inference."""
import csv
import hashlib
import io
import json
import math
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from joulepick import energy, report, select  # noqa: E402

METER_SCOPES = {"macmon": energy.SCOPE_KEYS, "nvml": ("gpu_board",),
                "mock": ("simulated",), "mockctr": ("simulated",)}


class InvalidPair(ValueError):
    pass


def unique_fields(pairs):
    record = dict(pairs)
    if len(record) != len(pairs):
        raise InvalidPair("Duplicate field in result JSON.")
    return record


def verified_inputs(csv_path, receipt_path):
    """Read the five files written by report.write_fresh and retain the two inputs we check."""
    if csv_path.name != "per_task_energy.csv":
        raise InvalidPair("Use the original per_task_energy.csv inside the fresh export.")
    folder = csv_path.parent
    if not receipt_path.is_file():
        raise InvalidPair("Expected one fresh export receipt.")
    with receipt_path.open("rb") as stream:
        raw = stream.read(4097)
    if len(raw) > 4096:
        raise InvalidPair("Expected one fresh export receipt.")
    receipt = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields)
    names = ("per_task_energy.csv", "per_file_summary.csv", "picks.csv", "report.md", "result.json")
    for name in (*names, "SHA256SUMS"):
        entry = folder / name
        if entry.is_symlink() or not entry.is_file():
            raise InvalidPair("Expected all five regular files and SHA256SUMS from the fresh export.")
    with (folder / "SHA256SUMS").open("rb") as stream:
        manifest = stream.read(1025)
    expected_receipt = {"status": "exported", "sha256sums_sha256": hashlib.sha256(manifest).hexdigest()}
    if len(manifest) > 1024 or receipt != expected_receipt:
        raise InvalidPair("The export manifest does not match the trusted receipt.")

    # Reconstruct the writer's exact manifest, never opening paths supplied by the manifest.
    # Parse only the CSV and JSON bytes that were checked, even if files are later replaced.
    expected = bytearray()
    inputs = {}
    for name in names:
        digest = hashlib.sha256()
        if name in ("per_task_energy.csv", "result.json"):
            inputs[name] = (folder / name).read_bytes()
            digest.update(inputs[name])
        else:
            with (folder / name).open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
        expected.extend(f"{digest.hexdigest()}  {name}\n".encode("ascii"))
    if manifest != expected:
        raise InvalidPair("Export contents do not match the trusted manifest.")
    return inputs["per_task_energy.csv"], inputs["result.json"]


def check_result(data, pair, metadata, only):
    """Cross-check available report aggregates. They cannot establish row identity."""
    session = data["session"]
    meter = session["sampler"]
    kind = "power" if meter["source"] in ("macmon", "mock") else "counter"
    # The writer keeps the analysis default "rails" even for counters.
    # Actual measurement scope comes from the source and the CSV.
    scope = data["scope"]
    if not isinstance(scope, str) or (scope != "rails" and scope not in METER_SCOPES.get(meter["source"], ())):
        raise InvalidPair("Unexpected report scope for this meter.")
    if (meter["kind"] != kind or data["kind"] != kind
            or metadata != (meter["source"], report.scope_of(data), data["rule"], data["idle_mode"])):
        raise InvalidPair("CSV and report meter settings differ.")
    for name, tasks in pair.items():
        info, totals = data["files"][name], data["summary"][name]
        if (info["solves_doubtful"] is not False or info["warnings"] != []
                or info.get("passes_complete", True) is not True
                or type(info["passes"]) is not int or info["passes"] < 1
                or type(session["repeats"]) is not int or info["passes"] != session["repeats"]):
            raise InvalidPair("Check scoring, warnings and completed passes in the original run.")
        planned = session["settings"]["n_tasks"]
        if (type(planned) is not int or planned != len(tasks)
                or type(totals["n"]) is not int or totals["n"] != len(tasks)
                or type(totals["solves"]) is not int or totals["solves"] != sum(r["solved"] for r in tasks.values())
                or type(totals["energy_j"]) not in (int, float)
                or not math.isclose(totals["energy_j"], math.fsum(r["j"] for r in tasks.values()),
                                    rel_tol=1e-12, abs_tol=len(tasks) * 0.5001e-6)):
            # The per-task export rounds each energy to six decimal places.
            raise InvalidPair("CSV and report task, solve or energy totals differ.")
        for ds in {ds for ds, _ in tasks}:
            selected = [r for r in data["dataset_rows"] if r["dataset"] == ds
                        and r["config"] == info["slug"] + "." + ds]
            grades = [row["solved"] for (dataset, _), row in tasks.items() if dataset == ds]
            n = len(grades)
            if (len(selected) != 1 or selected[0]["complete"] is not True
                    or type(selected[0]["pass1_plus"]) not in (int, float)
                    or selected[0]["pass1_plus"] != round(sum(grades) / n, 4)
                    or any(type(selected[0][k]) is not int or selected[0][k] != n
                           for k in ("n_tasks", "n_scored"))):
                raise InvalidPair("Expected one complete, fully graded report row per dataset and config.")


    # The same two files can recur under several budgets. The report orders
    # them by rank, which can differ from the user's A/B order.
    picks = data.get("picks", [])
    if not isinstance(picks, list):
        raise InvalidPair("Expected a list of budget comparisons.")
    checked = False
    for row in picks:
        pick, runner = row["pick"], row["runner_up"]
        if {pick, runner} != pair.keys():
            continue
        for name, key in ((pick, "pick_only"), (runner, "runner_only")):
            if type(row.get(key)) is not int or row[key] != only[name]:
                raise InvalidPair("Check exclusive solve counts for this pair in the report.")
        checked = True
    return checked


def compare(path, a, b, expected, result=None, csv_only=False, locations=False, receipt=None):
    if sum(map(bool, (result, csv_only, receipt))) > 1:
        raise InvalidPair("Choose only one report option.")
    if locations and not (result or receipt):
        raise InvalidPair("Private line numbers require --result PATH or --receipt PATH.")
    if a == b or expected < 1:
        raise InvalidPair("Use two different config names and a positive task count.")
    pair, settings = {a: {}, b: {}}, set()
    if receipt:
        csv_bytes, result_bytes = verified_inputs(path, receipt)
        source = io.BytesIO(csv_bytes)
    else:
        source = path.open("rb")
    with io.TextIOWrapper(source, encoding="utf-8-sig", newline="") as stream:
        rows = csv.reader(stream, strict=True)
        header = next(rows, [])
        cols = report.PER_TASK_COLS
        if header not in (cols, cols + report.PER_TASK_EXTRA):
            raise InvalidPair("Expected the five study columns or the nine JoulePick columns in order.")
        for row in rows:
            if len(row) != len(header) or any(not s or s.strip() != s or not s.isprintable() for s in row):
                raise InvalidPair("Check row length, blank fields and whitespace.")
            name, ds, tid, raw, solved, *meta = row
            if name not in pair:
                continue
            if meta and (meta[1] not in METER_SCOPES.get(meta[0], ())
                         or meta[2] not in ("dt", "count") or meta[3] not in ("pooled", "block")):
                raise InvalidPair("Unexpected meter, scope, energy rule or idle rule.")
            settings.add(tuple(meta))
            if len(settings) > 1:
                raise InvalidPair("Use one meter source, scope, integration rule and idle rule.")
            # Counter deltas may fall below the idle estimate. The power sampler clips at zero.
            counter = meta and meta[0] in ("nvml", "mockctr")
            number = r"-?[0-9]+(?:\.[0-9]+)?" if counter else r"[0-9]+(?:\.[0-9]+)?"
            if (solved not in ("0", "1") or not re.fullmatch(number, raw)
                    or not math.isfinite(float(raw))):
                raise InvalidPair("Expected a decimal energy valid for this meter and a grade of 0 or 1.")
            tasks = pair[name]
            if (ds, tid) in tasks or len(tasks) >= expected:
                raise InvalidPair("Duplicate task or more rows than expected for a config.")
            tasks[ds, tid] = {"j": float(raw), "solved": solved == "1", "line": rows.line_num}
    if len(pair[a]) != expected or pair[a].keys() != pair[b].keys():
        raise InvalidPair("Check config names, task count and matching dataset/task IDs.")

    metadata = settings.pop()
    if metadata and not (result or receipt or csv_only):
        raise InvalidPair("Supply --receipt PATH or --result PATH or explicitly select --csv-only.")
    summary = select.summarize(pair)
    left, right = summary[a]["solved_set"], summary[b]["solved_set"]
    only = {a: len(left - right), b: len(right - left)}
    checked = False
    if result or receipt:
        if result:
            result_bytes = result.read_bytes()
        data = json.loads(result_bytes.decode("utf-8"), object_pairs_hook=unique_fields)
        checked = check_result(data, pair, metadata, only)

    def display(value):
        return float(f"{value:.8g}")

    def stats(name):
        s = summary[name]
        if not 0 < s["energy_j"] < math.inf:
            raise InvalidPair("Each config needs a finite, positive energy total.")
        return {"solved": s["solves"], "joules_per_solve": display(s["jps"]) if s["solves"] else None}

    output = {
        "scope": "descriptive_only", "tasks": expected, "a": stats(a), "b": stats(b),
        "score_coverage": "report_counts_match" if result or receipt else "unknown_csv_only",
        "paired_counts_checked": checked,
        "only_a_solved": only[a], "only_b_solved": only[b],
        "b_over_a_joules_per_solve": display(summary[b]["jps"] / summary[a]["jps"]) if left and right else None,
        "meter_fields_present": bool(metadata),
        "mock_meter_reported": metadata[0] in ("mock", "mockctr") if metadata else None,
    }
    if receipt:
        output["receipt_checked"] = True
    if metadata and metadata[0] in ("nvml", "mockctr"):
        output["below_idle_tasks"] = {key: sum(task["j"] < 0 for task in pair[name].values())
                                      for key, name in (("a", a), ("b", b))}
    if locations:
        def lines(keys):
            return sorted([pair[a][k]["line"], pair[b][k]["line"]] for k in keys)

        output["private_csv_lines"] = {"only_a_solved": lines(left - right), "only_b_solved": lines(right - left)}
    return output


if __name__ == "__main__":
    usage = ("Usage: paired_csv.py CSV CONFIG_A CONFIG_B EXPECTED_TASKS "
             "[--receipt PATH [--locations] | --result PATH [--locations] | --csv-only]")
    if sys.argv[1:] in (["--help"], ["-h"]):
        print(__doc__)
        print(usage)
        sys.exit(0)
    options = sys.argv[5:]
    locations = len(options) == 3 and options[-1] == "--locations"
    if locations:
        options = options[:-1]
    has_result = len(options) == 2 and options[0] == "--result"
    has_receipt = len(options) == 2 and options[0] == "--receipt"
    if len(sys.argv) < 5 or (options and options != ["--csv-only"] and not (has_result or has_receipt)):
        print(usage, file=sys.stderr)
        sys.exit(2)
    try:
        result = compare(Path(sys.argv[1]), sys.argv[2], sys.argv[3], int(sys.argv[4]),
                         result=Path(options[1]) if has_result else None, csv_only=options == ["--csv-only"],
                         locations=locations, receipt=Path(options[1]) if has_receipt else None)
        print(json.dumps(result, allow_nan=False))
    except (OSError, csv.Error, ValueError, ArithmeticError, KeyError, AttributeError, TypeError, RecursionError) as exc:
        print(str(exc) if isinstance(exc, InvalidPair) else "Check the CSV, task count and report.", file=sys.stderr)
        sys.exit(2)
