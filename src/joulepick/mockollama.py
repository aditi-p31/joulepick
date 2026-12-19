"""A stand-in Ollama server for tests and `joulepick run --mock`.

It answers the endpoints joulepick uses. For each chat request it decides from a hash of (model, task)
whether this mock model "solves" the task: if so it returns the task's reference solution, otherwise a
function that returns None. While it answers, it raises the shared Busy counter so the mock power
sampler sees the model's busy watts. No model is loaded and nothing is downloaded.

Like Ollama, it "reloads" a model (a pause at busy power, reported as load_duration) when a chat asks
for a context length the model was not loaded with. Optional per-model keys for tests:
  vram       share of the model on the GPU, reported by /api/ps as size_vram (default 1.0)
  drop_first drop the connection on the first chat request, without an answer
  digest     the digest /api/tags reports
"""
import hashlib
import http.server
import json
import threading
import time

MOCK_MODELS = {
    # name: listed bytes, share of tasks solved, busy watts above idle, seconds per answer, decode tokens/s
    "mock-coder:small-q4_K_M": {"size": 986_000_000, "skill": 0.55, "busy_w": 6.0, "delay_s": 0.12, "tok_s": 400},
    "mock-coder:medium-q4_K_M": {"size": 1_929_912_626, "skill": 0.75, "busy_w": 8.0, "delay_s": 0.16, "tok_s": 300},
    "mock-coder:large-q2_K": {"size": 3_015_954_119, "skill": 0.74, "busy_w": 9.0, "delay_s": 0.30, "tok_s": 180},
}
RELOAD_S = 0.6          # simulated reload time when the chat's num_ctx differs from the loaded one


def solves(model, task_id, skill):
    h = int(hashlib.sha256(f"{model}|{task_id}".encode()).hexdigest()[:8], 16)
    return (h % 10_000) / 10_000 < skill


class MockOllama:
    def __init__(self, busy, reference, entry_points, models=None, port=0):
        """reference: {prompt: (task_id, reference solution)}; entry_points: {task_id: function name}."""
        self.busy, self.reference, self.entry = busy, reference, entry_points
        self.models = {k: dict(v) for k, v in (models or MOCK_MODELS).items()}
        self.loaded = {}                       # model -> num_ctx it was loaded with
        self.chats = {}                        # model -> chat requests seen
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def reply(self, obj):
                b = json.dumps(obj).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):
                if self.path == "/api/version":
                    return self.reply({"version": "mock"})
                if self.path == "/api/tags":
                    return self.reply({"models": [{"name": n, "size": m["size"], "digest": m.get("digest", "mock" + n),
                                                   "details": {}} for n, m in outer.models.items()]})
                if self.path == "/api/ps":
                    return self.reply({"models": [
                        {"name": n, "size": outer.models[n]["size"],
                         "size_vram": int(outer.models[n]["size"] * outer.models[n].get("vram", 1.0))}
                        for n in sorted(outer.loaded)]})
                self.send_error(404)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                model = body.get("model")
                if model not in outer.models:
                    self.send_error(404, "model not found")
                    return
                m = outer.models[model]
                ctx = (body.get("options") or {}).get("num_ctx") or 4096      # Ollama's default context
                if self.path == "/api/generate":
                    if body.get("keep_alive") == 0:
                        outer.loaded.pop(model, None)
                    else:
                        outer.loaded[model] = ctx
                    return self.reply({"done": True})
                if self.path == "/api/chat":
                    outer.chats[model] = outer.chats.get(model, 0) + 1
                    if m.get("drop_first") and outer.chats[model] == 1:
                        self.close_connection = True
                        self.connection.shutdown(2)    # no answer at all: the client sees a dropped connection
                        return
                    load_s = 0.0
                    if outer.loaded.get(model) != ctx:
                        outer.busy.set(+1, m["busy_w"])
                        time.sleep(RELOAD_S)
                        outer.busy.set(-1)
                        load_s = RELOAD_S
                        outer.loaded[model] = ctx
                    text = body["messages"][0]["content"]
                    prompt = text.split("```python\n", 1)[1].rsplit("\n```", 1)[0]
                    tid, ref = outer.reference.get(prompt, (None, None))
                    if tid and solves(model, tid, m["skill"]):
                        code = ref
                    else:
                        fn = outer.entry.get(tid, "f")
                        code = f"def {fn}(*args, **kwargs):\n    return None\n"
                    outer.busy.set(+1, m["busy_w"])
                    t0 = time.monotonic()
                    time.sleep(m["delay_s"])
                    outer.busy.set(-1)
                    dur = time.monotonic() - t0
                    n_tok = max(1, round(m.get("tok_s", 300) * 0.9 * dur))   # a steady simulated decode speed
                    return self.reply({"model": model,
                                       "message": {"role": "assistant", "content": f"```python\n{code}\n```"},
                                       "done": True, "done_reason": "stop", "eval_count": n_tok,
                                       "eval_duration": int(dur * 0.9e9), "prompt_eval_count": len(prompt) // 4,
                                       "prompt_eval_duration": int(dur * 0.1e9),
                                       "total_duration": int((dur + load_s) * 1e9), "load_duration": int(load_s * 1e9)})
                self.send_error(404)

        class Server(http.server.ThreadingHTTPServer):
            def handle_error(self, request, client_address):
                pass                           # a client that gave up (timeout tests) is not an error here

        self.httpd = Server(("127.0.0.1", port), H)
        self.port = self.httpd.server_address[1]
        self.th = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def host(self):
        return f"http://127.0.0.1:{self.port}"

    def start(self):
        self.th.start()
        return self

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()
