"""`joulepick own-tasks --api openai`: a local server with the OpenAI chat completions interface.

Written from the interface. It ran with one real server, llama-server of llama.cpp build b10434, on 2026-12-22,
and otherwise against a stand-in. LM Studio, vLLM and other servers were not run. The class has the methods
runner.run_block calls on ollama.Ollama. It reads no file size, no digest and no loaded size from the server and
does not ask it to unload a model. Some servers have their own requests for this. They are not used here.
"""
import math
import time
import urllib.error

from .ollama import Ollama, OllamaError, WrongReply, local_address


def base_url(text):
    """The checked address. The meter reads this computer, so the server must run on it."""
    return local_address(text, "--base-url", "http://127.0.0.1:8080/v1")


def no_list(client, e, name):
    """What happened when a server was asked for its models and no list came: only a failed connection is "not
    reachable". e: the OllamaError."""
    cause, code = e.__cause__, getattr(e.__cause__, "code", None)
    if isinstance(cause, urllib.error.HTTPError):
        said = f"{name} at {client.host} answered HTTP {code}"
    elif isinstance(cause, OSError):
        return f"{name} is not reachable at {client.host}" + (": start it with `ollama serve`" if name == "Ollama" else "")
    else:
        said = f"{name} at {client.host} answered, but not with a list of models"
    if name != "Ollama" and code in (None, 404) and not client.host.endswith("/v1"):
        said += ". The address may lack /v1 at its end"
    return said


def named_sizes(models):
    """["name=1.9", "name"] -> {name: 1.9 or None}. The size is what the user calls the listed size, in GB."""
    out = {}
    for text in models:
        name, eq, gb = text.rpartition("=")
        try:
            size = float(gb) if eq else None
        except ValueError:
            name, size = text, None                    # an "=" that belongs to the name
        if not eq:
            name = text
        if not name or (size is not None and not (math.isfinite(size) and size > 0)):
            raise ValueError(f"{text!r}: write a model as NAME or NAME=GB with a size above 0")
        if name in out:
            raise ValueError(f"the model {name} is named twice")
        out[name] = size
    return out


class OpenAIClient(Ollama):
    def __init__(self, url):
        self.host = base_url(url)
        self.fingerprints = []             # every system_fingerprint the replies carried, once each. None: a reply had none

    def api(self, path, payload=None, timeout=None):
        try:
            return super().api(path, payload, timeout)
        except OllamaError as e:
            if getattr(e.__cause__, "code", None) in (401, 403):
                raise OllamaError(f"{e}. JoulePick sends no API key, so start the server without one") from e.__cause__
            raise

    def version(self):
        return None

    def tags(self):
        r = self.api("/models", timeout=30)
        try:
            return {m["id"]: {"size": None, "digest": None, "details": {}} for m in r["data"]}
        except (KeyError, TypeError) as e:
            raise OllamaError(f"{self.host}/models: no list of models in the reply") from e

    def ps(self):
        return {}

    def load(self, model, num_ctx=None, keep_alive=None):
        """One request for one token, so that a server that loads on demand has the model in memory."""
        t0 = time.monotonic()
        self._ask(model, "Hi", 1, 42)                  # one token can end before any text, so the text is not looked at
        return time.monotonic() - t0

    def unload(self, model):
        pass

    def unload_all(self):
        pass

    def _ask(self, model, prompt, max_tokens, seed):
        """One request. Returns (text or None, finish reason, reply, wall seconds)."""
        t0 = time.monotonic()
        r = self.api("/chat/completions", {"model": model, "messages": [{"role": "user", "content": prompt}],
                                           "stream": False, "temperature": 0.0, "seed": seed, "max_tokens": max_tokens})
        wall = time.monotonic() - t0
        said = r.get("system_fingerprint") if isinstance(r, dict) else None
        said = said[:200] if isinstance(said, str) and said.strip() else None
        if said not in self.fingerprints:
            self.fingerprints.append(said)
        try:
            message, why = r["choices"][0]["message"], r["choices"][0]["finish_reason"]
            text, tools = message.get("content"), message.get("tool_calls")
        except (KeyError, IndexError, TypeError, AttributeError) as e:
            raise OllamaError("missing or invalid chat reply") from e
        if not isinstance(text, (str, type(None))) or why not in ("stop", "length") or tools:
            raise OllamaError(f"the reply has no finished text (finish_reason {why!r})")
        # Check the warm-up as well as every task. A proxy can route a listed name to a fallback.
        reported = r.get("model")
        if not isinstance(reported, str) or not reported.strip():
            raise WrongReply(f"the server did not identify the model that answered {model!r}")
        if reported != model:
            raise WrongReply(f"requested model {model!r} but the server reported {reported!r}. "
                             "Check the model name and any fallback or alias on the server")
        if message.get("role") != "assistant" or message.get("function_call") or len(r["choices"]) != 1:
            raise WrongReply("expected one assistant reply without a function call")
        return text, why, r, wall

    def chat(self, model, prompt, max_tokens=768, num_ctx=None, seed=42):
        """One request, returned with the field names of an Ollama reply. A reply that the token limit ended before
        any text (a model that reasons first) is an empty answer that was cut off."""
        text, why, r, wall = self._ask(model, prompt, max_tokens, seed)
        if text is None and why == "length":
            text = ""
        if text is None:
            raise OllamaError(f"the reply has no text (finish_reason {why!r})")
        usage = r.get("usage")
        counts = [usage.get(k) if isinstance(usage, dict) else None for k in ("completion_tokens", "prompt_tokens")]
        out, inp = (c if type(c) is int and c >= 0 else None for c in counts)
        return {"model": r["model"], "message": {"role": "assistant", "content": text}, "done": True, "done_reason": why,
                "eval_count": out, "prompt_eval_count": inp}, wall
