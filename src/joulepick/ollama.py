"""Minimal Ollama HTTP client. The chat request is P1's generate.py request, unchanged:
the same instruction, greedy decoding (temperature 0, seed 42), 768 output tokens, 2048 context."""
import http.client
import json
import os
import time
import urllib.error
import urllib.request

INSTRUCTION = (
    "Please provide a self-contained Python script that solves the following "
    "problem in a markdown code block:"
)
DEFAULTS = {"max_tokens": 768, "num_ctx": 2048, "seed": 42}


def normalize(tag):
    """Ollama names a tag without a version 'latest'."""
    return tag if ":" in tag else tag + ":latest"


class OllamaError(RuntimeError):
    pass


def chat_complete(row, model):
    """Old metrics lack some fields. Never treat contradictory evidence as missing."""
    if (row.get("error") is not None or ("done" in row and row["done"] is not True)
            or ("role" in row and row["role"] != "assistant")
            or ("model" in row and (not isinstance(row["model"], str)
                                   or normalize(row["model"]) != normalize(model)))
            or row.get("done_reason") not in (None, "stop", "length")):
        raise OllamaError("inconsistent Ollama chat response")
    # Under a fixed generation budget, hitting the token cap is a measured outcome.
    return all(k in row for k in ("done", "role", "model")) and row.get("done_reason") is not None


class Ollama:
    def __init__(self, host=None):
        self.host = (host or os.environ.get("OLLAMA_HOST") or "http://127.0.0.1:11434").rstrip("/")
        if not self.host.startswith("http"):
            self.host = "http://" + self.host

    def api(self, path, payload=None, timeout=600):
        req = urllib.request.Request(
            self.host + path,
            data=json.dumps(payload).encode() if payload is not None else None,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read() or b"{}")
        except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as e:
            # URLError (refused, HTTP error), socket timeout (an OSError), a dropped connection
            # (HTTPException) and a bad JSON body (ValueError) all mean the same thing to the caller
            raise OllamaError(f"{self.host}{path}: {type(e).__name__}: {e}") from e

    def version(self):
        return self.api("/api/version", timeout=10).get("version")

    def tags(self):
        """{name: {"size": bytes, "digest": str, "details": {...}}} for the models stored locally."""
        out = {}
        for m in self.api("/api/tags", timeout=30).get("models", []):
            out[normalize(m["name"])] = {"size": int(m.get("size") or 0), "digest": m.get("digest"),
                                         "details": m.get("details") or {}}
        return out

    def ps(self):
        """{name: {"size": bytes in memory, "size_vram": bytes on the GPU}} for the loaded models."""
        return {normalize(m["name"]): {"size": int(m.get("size") or 0), "size_vram": int(m.get("size_vram") or 0)}
                for m in self.api("/api/ps", timeout=30).get("models", [])}

    def running(self):
        return list(self.ps())

    def load(self, model, num_ctx=None, keep_alive="30m"):
        """Load a model without generating; returns the seconds it took.
        The load must use the chat's num_ctx: Ollama reloads a model whose options differ, and that reload
        would then fall inside the first task's timed window."""
        t0 = time.monotonic()
        body = {"model": model, "prompt": "", "keep_alive": keep_alive, "stream": False}
        if num_ctx:
            body["options"] = {"num_ctx": num_ctx}
        self.api("/api/generate", body)
        return time.monotonic() - t0

    def unload(self, model):
        self.api("/api/generate", {"model": model, "keep_alive": 0, "stream": False}, timeout=120)

    def unload_all(self):
        for m in self.running():
            self.unload(m)

    def pull(self, model):
        return self.api("/api/pull", {"model": model, "stream": False}, timeout=24 * 3600)

    def chat(self, model, prompt, max_tokens=768, num_ctx=2048, seed=42):
        """One P1 request. Returns (response dict, wall seconds)."""
        t0 = time.monotonic()
        resp = self.api("/api/chat", {
            "model": model,
            "messages": [{"role": "user", "content": f"{INSTRUCTION}\n```python\n{prompt}\n```\n"}],
            "stream": False,
            "options": {"temperature": 0.0, "seed": seed, "num_predict": max_tokens, "num_ctx": num_ctx},
            "keep_alive": "30m",
        })
        wall = time.monotonic() - t0
        message = resp.get("message") if isinstance(resp, dict) else None
        if (not isinstance(message, dict) or not isinstance(message.get("content"), str)
                or message.get("error") is not None or message.get("tool_calls")
                or not chat_complete(dict(resp, role=message.get("role")), model)):
            raise OllamaError("missing or invalid Ollama chat response")
        return resp, wall


def metrics_row(task_id, dataset, resp, wall):
    """P1 telemetry with the dataset and the checked chat completion fields."""
    return {
        "task_id": task_id, "dataset": dataset, "wall_s": round(wall, 3), "ts": time.time(),
        "prompt_eval_count": resp.get("prompt_eval_count"),
        "prompt_eval_duration_ns": resp.get("prompt_eval_duration"),
        "eval_count": resp.get("eval_count"),
        "eval_duration_ns": resp.get("eval_duration"),
        "load_duration_ns": resp.get("load_duration"),
        "total_duration_ns": resp.get("total_duration"),
        "model": resp["model"], "role": resp["message"]["role"],
        "done": resp["done"], "done_reason": resp["done_reason"],
    }
