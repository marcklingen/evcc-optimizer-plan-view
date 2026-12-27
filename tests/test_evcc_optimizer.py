"""Integration against a seeded real evcc and the open-source optimizer."""
import datetime as dt
import gzip
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

from support import ROOT, free_port, http_json, load_pins, temp_archive, wait_until


def docker_bin():
    docker = shutil.which("docker")
    if docker and subprocess.run([docker, "info"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
        return [docker]
    if shutil.which("sudo") and subprocess.run(["sudo", "docker", "info"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
        return ["sudo", "docker"]
    return None


DOCKER = docker_bin()


@unittest.skipUnless(DOCKER, "Docker is required for the seeded evcc integration test")
class SeededEvccOptimizerIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pins = load_pins()
        cls.evcc_image = os.environ.get("EVCC_IMAGE", pins["EVCC_IMAGE"])
        cls.optimizer_image = os.environ.get("OPTIMIZER_IMAGE", pins["OPTIMIZER_IMAGE"])
        cls.prefix = "evcc-ci-" + uuid.uuid4().hex[:8]
        cls.db_dir = tempfile.TemporaryDirectory(prefix="evcc-demo-db-")
        # Host networking avoids broken container-to-container DNS/forwarding in
        # some Docker setups. The optimizer image listens on 7050, evcc on 7070.
        cls.evcc_port = 7070
        cls.optimizer_port = 7050
        cls.evcc_url = f"http://127.0.0.1:{cls.evcc_port}"
        cls.addClassCleanup(cls._cleanup)
        cls._run(["pull", cls.optimizer_image])
        cls._run(["pull", cls.evcc_image])
        cls._run([
            "run", "-d", "--name", cls.prefix + "-optimizer",
            "--network", "host",
            "-e", "TZ=Europe/Berlin",
            cls.optimizer_image,
        ])
        wait_until(lambda: cls._optimizer_up(), timeout=30, message="optimizer")
        cls._start_evcc()
        wait_until(lambda: cls._state(), timeout=90, message="seeded demo evcc")
        cls._stop_evcc()
        cls._settings_set("experimental", "true")
        cls._settings_set("optimizer", "true")
        cls._start_evcc()
        wait_until(lambda: (cls._state() or {}).get("optimizer") is True, timeout=60, message="optimizer enabled")
        try:
            wait_until(lambda: (cls._state() or {}).get("evopt"), timeout=90, message="optimizer plan")
        except AssertionError:
            cls._dump_logs()
            raise

    @classmethod
    def _cleanup(cls):
        for name in (cls.prefix + "-evcc", cls.prefix + "-optimizer"):
            cls._run(["rm", "-f", name], check=False)
        cls.db_dir.cleanup()

    @classmethod
    def tearDownClass(cls):
        cls._cleanup()

    @classmethod
    def _run(cls, args, check=True):
        return subprocess.run(DOCKER + args, check=check, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    @classmethod
    def _optimizer_up(cls):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{cls.optimizer_port}/", timeout=2).read()
            return True
        except Exception:
            return False

    @classmethod
    def _start_evcc(cls):
        cls._run(["rm", "-f", cls.prefix + "-evcc"], check=False)
        cls._run([
            "run", "-d", "--name", cls.prefix + "-evcc",
            "--network", "host",
            "-e", "TZ=Europe/Berlin",
            "-e", "OPTIMIZER_URI=http://127.0.0.1:7050",
            "-v", f"{cls.db_dir.name}:/db",
            cls.evcc_image,
            "--demo", "--database", "/db/evcc.db",
        ])

    @classmethod
    def _stop_evcc(cls):
        cls._run(["rm", "-f", cls.prefix + "-evcc"], check=False)

    @classmethod
    def _settings_set(cls, key, value):
        cls._run([
            "run", "--rm", "--entrypoint", "evcc",
            "-v", f"{cls.db_dir.name}:/db",
            cls.evcc_image,
            "settings", "set", "--database", "/db/evcc.db", key, value, "--force",
        ])

    @classmethod
    def _dump_logs(cls):
        for name in (cls.prefix + "-evcc", cls.prefix + "-optimizer"):
            logs = cls._run(["logs", name], check=False)
            print(f"----- {name} -----")
            print(logs.stdout)
            print(logs.stderr)

    @classmethod
    def _state(cls):
        try:
            data = http_json(cls.evcc_url + "/api/state", timeout=3)
        except Exception:
            return None
        return data.get("result", data) if isinstance(data, dict) else None

    def test_snapshot_contains_real_plan_and_history_has_recorded_series(self):
        db_file = Path(self.db_dir.name) / "evcc.db"
        self.assertTrue(db_file.is_file(), "demo mode did not write the requested file database")

        state = self._state()
        self.assertTrue(state.get("experimental"))
        self.assertTrue(state.get("optimizer"))
        plan = state.get("evopt")
        self.assertTrue(plan and plan.get("req") and plan.get("res"), "seeded evcc did not publish an optimizer plan")
        self.assertEqual(plan.get("hosted"), False)

        port = free_port()
        with temp_archive() as archive:
            env = os.environ.copy()
            env.update({
                "CONFIG_FILE": "/nonexistent-optimizer-plan-view.yaml",
                "ARCHIVE_DIR": archive,
                "EVCC_URL": self.evcc_url,
                "PORT": str(port),
                "BIND": "127.0.0.1",
                "TZ": "Europe/Berlin",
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
            try:
                base = f"http://127.0.0.1:{port}"
                snapshots = wait_until(
                    lambda: http_json(base + "/api/snapshots").get("snapshots"),
                    timeout=20,
                    message="startup snapshot from real evcc",
                )
                self.assertEqual(len(snapshots), 1)
                self.assertTrue(snapshots[0]["hasPlan"])
                snap_id = snapshots[0]["id"]
                with gzip.open(Path(archive) / snap_id, "rt", encoding="utf-8") as fh:
                    saved = json.load(fh)
                saved_plan = saved["optimizerPlan"]
                self.assertTrue(saved_plan.get("req") and saved_plan.get("res"))
                self.assertTrue(saved_plan["req"]["time_series"]["dt"])
                self.assertIn(saved_plan["res"].get("status"), ("Optimal", "Feasible"))
                self.assertEqual(saved_plan.get("hosted"), False)
                live = (self._state() or {}).get("evopt") or {}
                if live.get("updated") == saved_plan.get("updated"):
                    self.assertEqual(saved_plan["res"]["status"], live["res"]["status"])

                compared = http_json(base + "/api/compare?id=" + snap_id, timeout=20)
                self.assertNotIn("error", compared)
                self.assertIsNone(compared.get("historyError"))
                self.assertTrue(compared.get("buckets"))

                # The live plan window starts at the current slot, which may not
                # be recorded yet. Query a recent window that the demo seed filled.
                now = dt.datetime.now().astimezone()
                start = now - dt.timedelta(hours=2)
                query = urllib.parse.urlencode({
                    "aggregate": "15m",
                    "from": start.isoformat(timespec="seconds"),
                    "to": now.isoformat(timespec="seconds"),
                })
                history = http_json(self.evcc_url + "/api/history/energy?" + query, timeout=20)
                if isinstance(history, dict) and "result" in history:
                    history = history["result"]
                self.assertIsInstance(history, list)
                groups = {series.get("group") for series in history}
                for needed in ("pv", "battery", "loadpoint", "grid"):
                    self.assertIn(needed, groups)
                self.assertIn("home", groups)
                home = next(series for series in history if series.get("group") == "home")
                self.assertTrue(home.get("data"), "home history series is empty")
                self.assertTrue(any(slot.get("energy") is not None for slot in home["data"]))
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
                if proc.stdout:
                    proc.stdout.close()


if __name__ == "__main__":
    unittest.main()
