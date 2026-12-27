"""Shared helpers for the dependency-free test suite."""
import datetime as dt
import gzip
import importlib
import json
import os
import socket
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEMO_SNAPSHOT = ROOT / "docs" / "demo" / "snapshot.json"
DEMO_HISTORY = ROOT / "docs" / "demo" / "history.json"
PINS_FILE = Path(__file__).resolve().parent / "pins.env"
SNAP_ID = "2026-06-20/060000.json.gz"


def load_pins():
    pins = {}
    for raw in PINS_FILE.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or "=" not in line:
            continue
        key, val = line.split("=", 1)
        pins[key.strip()] = val.strip()
    return pins


def load_demo_snapshot():
    return json.loads(DEMO_SNAPSHOT.read_text(encoding="utf-8"))


def load_demo_history():
    return json.loads(DEMO_HISTORY.read_text(encoding="utf-8"))


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def write_snapshot(archive_dir, snap, snap_id=SNAP_ID):
    path = Path(archive_dir) / snap_id
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as fh:
        json.dump(snap, fh, ensure_ascii=False, separators=(",", ":"))
    return path


def read_snapshot(path):
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        return json.load(fh)


def http_json(url, timeout=10):
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.load(resp)


def wait_until(predicate, timeout=30, interval=0.2, message="condition"):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            last = predicate()
            if last:
                return last
        except Exception as exc:  # still starting up
            last = exc
        time.sleep(interval)
    raise AssertionError(f"timed out waiting for {message}: {last}")


def import_service(**env):
    """Reload service.py after applying environment overrides."""
    os.environ["CONFIG_FILE"] = env.pop("CONFIG_FILE", "/nonexistent-optimizer-plan-view.yaml")
    os.environ.setdefault("TZ", "Europe/Berlin")
    for key, value in env.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = str(value)
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    import service
    return importlib.reload(service)


class FakeEvcc:
    """Tiny evcc stand-in that serves demo /api/state and /api/history/energy."""

    def __init__(self, plan=None, history=None, fail_state=False):
        self.plan = plan if plan is not None else load_demo_snapshot()["optimizerPlan"]
        self.history = history if history is not None else load_demo_history()
        self.fail_state = fail_state
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        handler = self._handler()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", self.port), handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def _handler(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_GET(self):
                parsed = urllib.parse.urlparse(self.path)
                if parsed.path == "/api/state":
                    if fake.fail_state:
                        self.send_error(500, "evcc unavailable")
                        return
                    self._send({"result": {"evopt": fake.plan}})
                    return
                if parsed.path == "/api/history/energy":
                    query = urllib.parse.parse_qs(parsed.query)
                    start = query.get("from", [None])[0]
                    end = query.get("to", [None])[0]
                    self._send({"result": fake._history_window(start, end)})
                    return
                self.send_error(404)

            def _send(self, obj):
                body = json.dumps(obj).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        return Handler

    def _history_window(self, start, end):
        if not start or not end:
            return self.history
        t0 = dt.datetime.fromisoformat(start.replace("Z", "+00:00"))
        t1 = dt.datetime.fromisoformat(end.replace("Z", "+00:00"))
        out = []
        for series in self.history:
            data = []
            for slot in series.get("data") or []:
                slot_start = dt.datetime.fromisoformat(slot["start"].replace("Z", "+00:00"))
                if t0 <= slot_start < t1:
                    data.append(slot)
            item = dict(series)
            item["data"] = data
            out.append(item)
        return out

    def start(self):
        self.thread.start()
        wait_until(lambda: self._up(), timeout=5, message="fake evcc")
        return self

    def _up(self):
        try:
            urllib.request.urlopen(self.url + "/api/state", timeout=1).read()
            return True
        except urllib.error.HTTPError:
            return True
        except Exception:
            return False

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()


def temp_archive():
    return tempfile.TemporaryDirectory(prefix="optimizer-archive-")
