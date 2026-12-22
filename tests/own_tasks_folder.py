"""A run folder of `joulepick own-tasks` written directly, for tests that need chosen readings and answers.

The energy log has the format of the simulated meter: one reading of the average power every 20 ms. Nothing
waits, and no server runs. `own-tasks --rescore` turns such a folder into a report through the real code.
"""
import hashlib
import json
from pathlib import Path

from joulepick import __version__, analyze as A, owntasks as O, select as S
from joulepick.ownchecks import Check

STEP, TASK_S, IDLE_W = 0.02, 0.2, 3.0


def make(root, tasks, models, check=("contains", None)):
    """models: {name: {"answers": [...], "gb": 1.0, "busy_w": 6.0 or one per task, "idle": watts of 100 idle readings,
    "task_s": seconds per task, "gap_s": seconds between two tasks}}. With "task_s" the readings keep their own clock, and
    each gives the average power since the reading before it, so a short task can end between two readings.
    check: (match, command). Returns (tasks file, run folder)."""
    root = Path(root)
    tasks_file, out = root / "tasks.jsonl", root / "run"
    blob = "".join(json.dumps(t) + "\n" for t in tasks).encode()
    tasks_file.write_bytes(blob)
    sha = hashlib.sha256(blob).hexdigest()
    record = Check(check[1], check[0], 60.0, tasks, sha).record
    files, now = {}, 1_800_000_000.0
    for name, m in models.items():
        size = int(m.get("gb", 1.0) * 1e9)
        files[name] = {"size_bytes": size, "listed_gb": S.listed_gb(size), "digest": "d-" + name, "details": {}}
        slug = A.slug(name)
        bdir = out / "blocks" / slug
        bdir.mkdir(parents=True)
        idle = m.get("idle") or [IDLE_W] * 100
        power, t = [], now
        for w in idle:
            t += STEP
            power.append((t, w))
        t_idle = [now, t + STEP / 4]
        start = t + STEP / 2
        metrics, samples = [], []
        if "task_s" in m:
            windows, a = [], start
            for seconds in m["task_s"]:
                windows.append((a, a + seconds))
                a += seconds + m.get("gap_s", 0)
            watts = m.get("busy_w", 6.0)
            while t < windows[-1][1] + STEP:
                t += STEP
                power.append((t, IDLE_W + watts * sum(max(0, min(t, z) - max(t - STEP, y)) for y, z in windows) / STEP))
        for i, task in enumerate(tasks):
            busy = m.get("busy_w", 6.0)
            busy = busy[i] if isinstance(busy, list) else busy
            for _ in range(0 if "task_s" in m else round(TASK_S / STEP)):
                t += STEP
                power.append((t, IDLE_W + busy))
            wall, end = TASK_S, t + STEP / 2
            if "task_s" in m:
                wall, end = m["task_s"][i], windows[i][1]
            metrics.append({"task_id": task["id"], "dataset": O.DATASET, "wall_s": wall, "ts": end,
                            "eval_count": 5, "prompt_eval_count": 5, "done_reason": "stop"})
            samples.append({"task_id": task["id"], "solution": m["answers"][i]})
        (bdir / "power.jsonl").write_text("".join(json.dumps({"w": w, "t": round(x, 4)}) + "\n" for x, w in power))
        (bdir / f"{slug}.own-tasks.metrics.jsonl").write_text("".join(json.dumps(x) + "\n" for x in metrics))
        (bdir / f"{slug}.own-tasks.samples.jsonl").write_text("".join(json.dumps(x) + "\n" for x in samples))
        (bdir / "block.json").write_text(json.dumps({
            "tag": name, "slug": slug, "pass": 1, "complete": True, "datasets": [O.DATASET], "n_tasks": len(tasks),
            "size_bytes": size, "listed_gb": S.listed_gb(size), "digest": "d-" + name, "t_idle": t_idle,
            "t_start": start, "t_end": t + STEP}))
        now = t + 10
    session = {
        "tool": "joulepick", "tool_version": __version__, "python": "3", "platform": "p", "machine": "m",
        "ram_bytes": None, "ollama_host": "h", "ollama_version": "mock", "evalplus_version": None, "warnings": [],
        "files": files, "models_order": list(models), "reference": next(iter(models)), "repeats": 1,
        "sampler": {"source": "mock", "kind": "power", "interval_ms": 20, "scope": "simulated", "idle_w": IDLE_W},
        "settings": {"suite": O.DATASET, "datasets": [O.DATASET], "limit": 0, "n_tasks": len(tasks), "api": "ollama",
                     "base_url": None, "max_tokens": 768, "num_ctx": 2048, "seed": 42, "idle_s": 1.0, "cooldown_s": 0.5},
        "dataset_hashes": {O.DATASET: sha}, "analysis": {"rule": "dt", "idle": "pooled"}, "started_at": "then",
        "own_tasks": {"schema": O.SCHEMA, "schema_version": O.SCHEMA_VERSION, "statement": O.NOT_A_BENCHMARK,
                      "simulated": True, "tasks_file": "tasks.jsonl", "tasks_sha256": sha, "n_tasks": len(tasks),
                      "reference_answers_checked": 0, "check": record, "earlier_checks": []}}
    (out / "session.json").write_text(json.dumps(session))
    return tasks_file, out
