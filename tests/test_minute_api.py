"""HTTP access to the minute archive."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from support import ROOT, FakeEvcc, free_port, http_json, load_demo_snapshot, temp_archive, wait_until

from test_minute_archive import write_minute


def get(url):
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as exc:
        body = exc.read()
        try:
            parsed = json.loads(body)
        except Exception:
            parsed = {"raw": body.decode("utf-8", "replace")}
        return exc.code, parsed


class MinuteApiTests(unittest.TestCase):
    def start(self, archive, evcc_url, config=None):
        port = free_port()
        env = os.environ.copy()
        env.update({
            "CONFIG_FILE": config or "/nonexistent-optimizer-plan-view.yaml",
            "ARCHIVE_DIR": archive,
            "EVCC_URL": evcc_url,
            "PORT": str(port),
            "BIND": "127.0.0.1",
            "TZ": "Europe/Berlin",
            "ARCHIVE_INTERVAL_MINUTES": "15",
            "PYTHONUNBUFFERED": "1",
        })
        proc = subprocess.Popen(
            [sys.executable, "-u", str(ROOT / "service.py")],
            cwd=str(ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        base = f"http://127.0.0.1:{port}"
        wait_until(lambda: http_json(base + "/api/status"), timeout=10, message="service status")
        return proc, base

    def stop(self, proc):
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        if proc.stdout:
            proc.stdout.close()

    def test_list_and_read_minute_snapshots(self):
        snap = load_demo_snapshot()
        with temp_archive() as archive, FakeEvcc(plan=snap["optimizerPlan"]) as evcc:
            write_minute(archive, "2026-12-27", "110200.json.gz", "2026-12-27T11:02:00+01:00")
            proc, base = self.start(archive, evcc.url)
            try:
                listed = wait_until(
                    lambda: http_json(base + "/api/minute/snapshots"),
                    timeout=10,
                    message="minute list",
                )
                ids = [item["id"] for item in listed["snapshots"]]
                self.assertIn("minute/2026-12-27/110200.json.gz", ids)
                self.assertTrue(listed["archiveDir"].endswith("/minute"))
                item = next(i for i in listed["snapshots"] if i["id"] == "minute/2026-12-27/110200.json.gz")
                self.assertEqual(item["day"], "2026-12-27")
                self.assertEqual(item["file"], "110200.json.gz")
                self.assertEqual(item["capturedAt"], "2026-12-27T11:02:00+01:00")

                core = http_json(base + "/api/snapshots")
                self.assertTrue(all("minute" not in s["id"] for s in core["snapshots"]))

                for sid in ("minute/2026-12-27/110200.json.gz", "2026-12-27/110200.json.gz"):
                    code, body = get(base + "/api/minute/snapshot?id=" + urllib.parse.quote(sid, safe=""))
                    self.assertEqual(code, 200, sid)
                    self.assertEqual(body["capturedAt"], "2026-12-27T11:02:00+01:00")
                    self.assertIn("optimizerPlan", body)

                for bad in (
                    "../2026-12-27/110200.json.gz",
                    "minute/../../2026-12-27/110000.json.gz",
                    "/etc/passwd",
                    "minute/2026-12-27/../../config.yaml",
                    "",
                ):
                    code, body = get(base + "/api/minute/snapshot?id=" + urllib.parse.quote(bad, safe=""))
                    self.assertEqual(code, 400, bad)
                    self.assertEqual(body.get("error"), "invalid snapshot id")

                code, body = get(base + "/api/minute/snapshot?id=" + urllib.parse.quote("minute/2026-12-27/000000.json.gz", safe=""))
                self.assertEqual(code, 404)
                self.assertEqual(body.get("error"), "snapshot not found")
            finally:
                self.stop(proc)

    def test_disabled_minute_list_is_empty(self):
        snap = load_demo_snapshot()
        with temp_archive() as archive, FakeEvcc(plan=snap["optimizerPlan"]) as evcc:
            write_minute(archive, "2026-12-27", "110200.json.gz", "2026-12-27T11:02:00+01:00")
            cfg = tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False)
            cfg.write("minute_archive_enabled: false\n")
            cfg.close()
            proc = None
            try:
                proc, base = self.start(archive, evcc.url, config=cfg.name)
                listed = http_json(base + "/api/minute/snapshots")
                self.assertEqual(listed["snapshots"], [])
                code, body = get(base + "/api/minute/snapshot?id=" + urllib.parse.quote("minute/2026-12-26/000000.json.gz", safe=""))
                self.assertEqual(code, 404)
            finally:
                if proc:
                    self.stop(proc)
                os.unlink(cfg.name)


if __name__ == "__main__":
    unittest.main()
