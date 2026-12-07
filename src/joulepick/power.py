"""Energy sources. Each sampler writes one JSON line per reading to a file while it runs.

  macmon   Apple Silicon. Runs `macmon pipe -i <ms>` (IOReport power estimates, no sudo) and stores its
           lines unchanged; the analysis reads the CPU, GPU and memory rails, as P1 did.
  nvml     NVIDIA. Reads each GPU board's total-energy counter (Volta or newer) through nvidia-ml-py
           and sums them: {"t": epoch s, "e_mj": counter, "p_mw": power, "temp_c": hottest GPU}.
           All GPUs are read, so a model Ollama places on any GPU is counted; the CPU is not.
  mock     A simulated power reading for tests: {"t", "w"}, idle watts, plus busy watts while a mock
           request is in flight.
  mockctr  A simulated energy counter for tests, in the NVML format.
"""
import json
import os
import platform
import shutil
import subprocess
import threading
import time


class SamplerError(RuntimeError):
    pass


class _Thread(threading.Thread):
    """Calls read() every interval and appends JSON lines; keeps going after a failed read."""

    def __init__(self, read, path, interval_s):
        super().__init__(daemon=True)
        self.read, self.interval = read, interval_s
        self.fh = open(path, "a")
        self.stop_ev = threading.Event()
        self.n = self.errors = 0

    def run(self):
        nxt = time.monotonic()
        while not self.stop_ev.is_set():
            t0 = time.time()
            try:
                s = self.read()
            except Exception:                  # noqa: BLE001  a gap shows up in the coverage check
                self.errors += 1
            else:
                s["t"] = round((t0 + time.time()) / 2, 4)
                self.fh.write(json.dumps(s) + "\n")
                self.n += 1
                if self.n % 50 == 0:
                    self.fh.flush()
            nxt += self.interval
            delay = nxt - time.monotonic()
            if delay < -1.0:                    # fell behind (suspend, overload): resynchronise
                nxt, delay = time.monotonic(), 0.0
            self.stop_ev.wait(max(0.0, delay))
        self.fh.flush()

    def stop(self):
        self.stop_ev.set()
        self.join(timeout=10)
        self.fh.close()

    def healthy(self):
        """Still running, and most reads succeeded."""
        return self.is_alive() and self.errors <= max(5, 0.05 * (self.n + self.errors))


class MacmonSampler:
    kind = "power"
    name = "macmon"

    def __init__(self, interval_ms=200, binary=None):
        self.interval_ms = int(interval_ms)
        self.binary = binary or shutil.which("macmon")
        self.proc = self.fh = None

    def check(self):
        if platform.system() != "Darwin" or platform.machine() != "arm64":
            raise SamplerError("macmon needs macOS on Apple Silicon")
        if not self.binary or not os.path.exists(self.binary):
            raise SamplerError("macmon not found: install it (brew install macmon) or pass --macmon PATH")
        return True

    def describe(self):
        v = ""
        try:
            v = subprocess.run([self.binary, "--version"], capture_output=True, text=True, timeout=10).stdout.strip()
        except Exception:                      # noqa: BLE001
            pass
        return {"source": "macmon", "binary": self.binary, "version": v, "interval_ms": self.interval_ms,
                "scope": "CPU + GPU + memory rails (IOReport estimates)"}

    def start(self, path):
        self.fh = open(path, "a")
        self.proc = subprocess.Popen([self.binary, "pipe", "-i", str(self.interval_ms)], stdout=self.fh,
                                     stderr=subprocess.DEVNULL)

    def healthy(self):
        return self.proc is not None and self.proc.poll() is None

    def stop(self):
        if self.proc:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        if self.fh:
            self.fh.close()
        self.proc = self.fh = None


class NvmlSampler:
    kind = "counter"
    name = "nvml"

    def __init__(self, interval_ms=100):
        self.interval_s = interval_ms / 1000.0
        self.th = None

    def _nvml(self):
        """(pynvml, [device handles]) for every GPU; NVML errors become SamplerError."""
        try:
            import pynvml
        except ImportError as e:
            raise SamplerError("nvidia-ml-py not installed: pip install 'joulepick[nvidia]'") from e
        try:
            pynvml.nvmlInit()
            hs = [pynvml.nvmlDeviceGetHandleByIndex(i) for i in range(pynvml.nvmlDeviceGetCount())]
        except Exception as e:                 # noqa: BLE001  NVMLError: no driver, no GPU, no permission
            raise SamplerError(f"NVML is not usable: {e}") from e
        if not hs:
            raise SamplerError("NVML found no GPU")
        return pynvml, hs

    def check(self):
        n, hs = self._nvml()
        try:
            for h in hs:
                n.nvmlDeviceGetTotalEnergyConsumption(h)
        except Exception as e:                 # noqa: BLE001
            raise SamplerError("a GPU has no NVML energy counter (needs Volta or newer)") from e
        return True

    def describe(self):
        n, hs = self._nvml()
        txt = lambda x: x.decode() if isinstance(x, bytes) else str(x)  # noqa: E731
        return {"source": "nvml", "gpus": [txt(n.nvmlDeviceGetName(h)) for h in hs],
                "driver": txt(n.nvmlSystemGetDriverVersion()), "interval_ms": int(self.interval_s * 1000),
                "scope": "GPU board(s), NVML total-energy counter; the CPU is not included"}

    def start(self, path):
        n, hs = self._nvml()

        def read():
            row = {"e_mj": sum(int(n.nvmlDeviceGetTotalEnergyConsumption(h)) for h in hs),
                   "p_mw": sum(int(n.nvmlDeviceGetPowerUsage(h)) for h in hs)}
            try:
                row["temp_c"] = max(int(n.nvmlDeviceGetTemperature(h, 0)) for h in hs)   # 0 = NVML_TEMPERATURE_GPU
            except Exception:                  # noqa: BLE001
                pass
            return row
        self.th = _Thread(read, path, self.interval_s)
        self.th.start()

    def healthy(self):
        return self.th is not None and self.th.healthy()

    def stop(self):
        if self.th:
            self.th.stop()
        self.th = None


class Busy:
    """Shared in-flight counter the mock server raises while it answers a request."""

    def __init__(self):
        self.lock = threading.Lock()
        self.n = 0
        self.watts = 0.0

    def set(self, delta, watts=0.0):
        with self.lock:
            self.n += delta
            self.watts = watts if self.n > 0 else 0.0

    def power(self):
        with self.lock:
            return self.watts if self.n > 0 else 0.0


class MockSampler:
    """Simulated power samples: idle_w, plus the busy watts the mock server reports."""
    kind = "power"
    name = "mock"

    def __init__(self, busy, idle_w=3.0, interval_ms=20):
        self.busy, self.idle_w, self.interval_s = busy, idle_w, interval_ms / 1000.0
        self.th = None

    def check(self):
        return True

    def describe(self):
        return {"source": "mock", "idle_w": self.idle_w, "interval_ms": int(self.interval_s * 1000),
                "scope": "simulated"}

    def start(self, path):
        self.th = _Thread(lambda: {"w": self.idle_w + self.busy.power()}, path, self.interval_s)
        self.th.start()

    def healthy(self):
        return self.th is not None and self.th.healthy()

    def stop(self):
        if self.th:
            self.th.stop()
        self.th = None


class MockCounterSampler(MockSampler):
    """Simulated energy counter in the NVML format, integrating the same simulated power."""
    kind = "counter"
    name = "mockctr"

    def start(self, path):
        state = {"e": 5_000_000.0, "t": time.monotonic()}

        def read():
            now = time.monotonic()
            state["e"] += (self.idle_w + self.busy.power()) * (now - state["t"]) * 1000.0
            state["t"] = now
            return {"e_mj": int(state["e"]), "p_mw": int((self.idle_w + self.busy.power()) * 1000)}
        self.th = _Thread(read, path, self.interval_s)
        self.th.start()


def auto(interval_ms=None, macmon=None):
    """The real sampler for this machine, built with the user's options, or raise."""
    if platform.system() == "Darwin" and platform.machine() == "arm64":
        return MacmonSampler(interval_ms or 200, macmon)
    if platform.system() == "Linux":
        return NvmlSampler(interval_ms or 100)
    raise SamplerError(f"no energy source for {platform.system()} {platform.machine()}; "
                       "joulepick supports Apple Silicon (macmon) and Linux with an NVIDIA GPU (NVML)")


def build(energy="auto", interval_ms=None, macmon=None):
    """Sampler for --energy auto|macmon|nvml, with --interval-ms and --macmon applied in every case."""
    if energy == "macmon":
        return MacmonSampler(interval_ms or 200, macmon)
    if energy == "nvml":
        return NvmlSampler(interval_ms or 100)
    return auto(interval_ms, macmon)
