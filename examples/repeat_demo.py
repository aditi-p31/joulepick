"""Run a tiny repeat comparison using only the standard library and inert fixture data."""
import argparse
import json
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from joulepick import repeats as R, tasks as T  # noqa: E402


def write(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def lines(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def make_fixture(root):
    """Create two tasks × two files × two passes. The second task changes the leader."""
    root.mkdir()
    ds = "humaneval"
    tasks = [(ds, "HumanEval/0"), (ds, "HumanEval/1")]
    answers = {"A": [("correct-0", "correct-1"), ("correct-0", "wrong-1")],
               "B": [("correct-0", "wrong-1"), ("correct-0", "correct-1")]}
    files = {tag: {"size_bytes": 10**9, "listed_gb": 1.0, "digest": "mock-" + tag} for tag in answers}
    key = {"evalplus": T.P1_EVALPLUS_VERSION, "dataset_hashes": {ds: T.P1_DATASET_HASH[ds]},
           "tasks": R.digest(json.dumps(tasks).encode())[:16]}
    session = {"sampler": {"source": "mock", "kind": "power", "scope": "simulated", "interval_ms": 1000},
               "settings": {"suite": "full", "datasets": [ds], "limit": 2, "n_tasks": 2},
               "models_order": list(answers), "repeats": 2, "files": files,
               "analysis": {"rule": "dt", "idle": "pooled"}, "warnings": [],
               "evalplus_version": key["evalplus"], "dataset_hashes": key["dataset_hashes"],
               "selftest": {"key": key, "ok": True, "known_unpassable": [], "of": 2, "passed": 2},
               "machine": "fixture", "python": "fixture", "platform": "fixture",
               "tool_version": "fixture", "ollama_version": "fixture",
               "ollama_host": "http://127.0.0.1:11434"}
    write(root / "session.json", session)
    scores = {}
    for tag, passes in answers.items():
        watts = 51 if tag == "A" else 41
        for number, pair in enumerate(passes, 1):
            path = root / "blocks" / (tag if number == 1 else tag + "@2")
            path.mkdir(parents=True)
            block = {**files[tag], "tag": tag, "slug": tag, "pass": number, "complete": True,
                     "datasets": [ds], "n_tasks": 2, "measurement_id": R.measurement_id(session),
                     "t_idle": [0, 0.9], "other_models_loaded": []}
            write(path / "block.json", block)
            lines(path / "power.jsonl", [{"t": i + 0.5, "w": w} for i, w in enumerate([1, watts, watts, 1])])
            lines(path / f"{tag}.{ds}.metrics.jsonl",
                  [{"dataset": ds, "task_id": tid, "ts": 2 + i, "wall_s": 1, "load_duration_ns": 0}
                   for i, (_, tid) in enumerate(tasks)])
            lines(path / f"{tag}.{ds}.samples.jsonl",
                  [{"task_id": tid, "solution": raw} for (_, tid), raw in zip(tasks, pair)])
            for (_, tid), raw in zip(tasks, pair):
                success = raw in {"correct-0", "correct-1"}
                status = "pass" if success else "fail"
                scores[tid, raw] = {"task_id": tid, "dataset": ds, "solution_sha256": R.digest(raw.encode()),
                                    "pass": success, "base_status": status, "plus_status": status}
    run = R.read_run(root)
    write(root / "verdicts.json", {**R._header(run), "method": "fixture", "scores": list(scores.values())})


def demo(root):
    make_fixture(root)
    print(json.dumps(R.report(root, root / "verdicts.json", [1.0]), indent=2, allow_nan=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="keep a copy of the fixture in a new directory")
    args = parser.parse_args()
    if args.out:
        demo(args.out)
    else:
        with tempfile.TemporaryDirectory() as tmp:
            demo(Path(tmp) / "run")
