"""Minimal Ollama HTTP client. The chat request is P1's generate.py request, unchanged:
the same instruction, greedy decoding (temperature 0, seed 42), 768 output tokens, 2048 context."""
import http.client
import ipaddress
import json
import os
import re
import socket
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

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


class WrongReply(OllamaError):
    """A different responder cannot be repaired by retrying the same task."""


def ollama_address(text):
    """The address to ask, read from --host or OLLAMA_HOST as Ollama reads OLLAMA_HOST (envconfig/config.go, Host and
    ConnectableHost, read on 2026-12-22): quotes and spaces around it go. Without a scheme the port is 11434 unless
    one is given, with http:// it is 80 and with https:// 443. A port that is none becomes that default. No host is
    127.0.0.1, and 0.0.0.0 and :: (every address of the machine, for a server) become this computer."""
    text = text.strip().strip("\"'").strip()
    scheme, given, rest = text.partition("://")
    if not given:
        scheme, rest = ("https", "ollama.com:443") if text == "ollama.com" else ("http", text)
    default = {"http": 80, "https": 443}.get(scheme, 11434) if given else 11434
    hostport, slash, path = rest.partition("/")
    m = re.fullmatch(r"(\[[^\[\]]*\]|[^:\[\]]*):([^:\[\]]*)", hostport)
    host, port = (m.group(1), m.group(2)) if m else (hostport, None if given else str(default))
    if port is not None and not (re.fullmatch(r"[0-9]{1,5}", port) and int(port) <= 65535):
        port = str(default)
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
        host = ("127.0.0.1" if ip.version == 4 else "::1") if ip.is_unspecified else str(ip)
        host = f"[{host}]" if ip.version == 6 else host
    except ValueError:
        host = host or "127.0.0.1"
    return f"{scheme.lower()}://{host}{'' if port is None else ':' + port}{slash}{path}".rstrip("/")


def on_this_computer(url):
    """Whether the host of a URL is localhost or a loopback address. No name is looked up."""
    try:
        name = urlsplit(url).hostname or ""
        return name == "localhost" or ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def local_address(text, name, example):
    """The address without a slash at its end, or ValueError: the meter reads this computer, so the model server must
    run on it. name: what the user set, for the message."""
    try:
        u = urlsplit(text)
        good = u.port != 0 and u.scheme == "http" and on_this_computer(text) and not ("@" in u.netloc or u.query or u.fragment)
    except ValueError:
        good = False
    if not good:
        raise ValueError(f"{name} must be an http address on this computer, for example {example}. "
                         "The meter reads this computer only")
    return text.rstrip("/")


# A request to this computer never goes through a proxy (http_proxy and the like, or the system settings of a Mac).
DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))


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
    request_timeout = 600              # seconds to wait for a load or an answer
    timeout_hint = ""                  # said after such a wait ran out

    def __init__(self, host=None):
        self.host_from = "--host" if host else "OLLAMA_HOST"
        self.host = ollama_address(host or os.environ.get("OLLAMA_HOST") or "")

    def check_local(self):
        """ValueError when the server is not on this computer."""
        local_address(self.host, self.host_from, "http://127.0.0.1:11434")

    def api(self, path, payload=None, timeout=None):
        req = urllib.request.Request(
            self.host + path,
            data=json.dumps(payload).encode() if payload is not None else None,
            headers={"Content-Type": "application/json"},
        )
        try:
            send = DIRECT.open if on_this_computer(self.host) else urllib.request.urlopen
            with send(req, timeout=self.request_timeout if timeout is None else timeout) as r:
                return json.loads(r.read() or b"{}")
        except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as e:
            # URLError (refused, HTTP error), socket timeout (an OSError), a dropped connection
            # (HTTPException) and a bad JSON body (ValueError) all mean the same thing to the caller
            late = timeout is None and isinstance(getattr(e, "reason", e), socket.timeout)
            raise OllamaError(f"{self.host}{path}: {type(e).__name__}: {e}{self.timeout_hint if late else ''}") from e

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
