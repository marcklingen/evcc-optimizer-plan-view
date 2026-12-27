"""HTTP integration against a small fake evcc that serves the demo responses."""
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

from support import ROOT, FakeEvcc, SNAP_ID, free_port, http_json, load_demo_snapshot, temp_archive, wait_until, write_snapshot


class FakeEvccIntegration(unittest.TestCase):
    def test_startup_snapshot_list_and_compare(self):
        snap = load_demo_snapshot()
        port = free_port()
        with temp_archive() as archive, FakeEvcc(plan=snap["optimizerPlan"]) as evcc:
            env = os.environ.copy()
            env.update({
                "CONFIG_FILE": "/nonexistent-optimizer-plan-view.yaml",
                "ARCHIVE_DIR": archive,
                "EVCC_URL": evcc.url,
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
            try:
                base = f"http://127.0.0.1:{port}"
                wait_until(lambda: http_json(base + "/api/status"), timeout=10, message="service status")
                snapshots = wait_until(
                    lambda: http_json(base + "/api/snapshots").get("snapshots"),
                    timeout=10,
                    message="startup snapshot",
                )
                self.assertEqual(len(snapshots), 1)
                item = snapshots[0]
                self.assertRegex(item["id"], r"^\d{4}-\d{2}-\d{2}/\d{6}\.json\.gz$")
                self.assertTrue(item["hasPlan"])
                self.assertEqual(item["planUpdated"], snap["optimizerPlan"]["updated"])

                listed = http_json(base + "/api/snapshots")
                self.assertEqual(listed["snapshots"][0]["id"], item["id"])

                compared = http_json(base + "/api/compare?id=" + item["id"])
                self.assertNotIn("error", compared)
                self.assertTrue(compared["buckets"])
                self.assertIn("solar", compared["actual"])
                self.assertIn("home", compared["actual"])
                self.assertIn("gridImport", compared["actual"])

                # A snapshot copied from the demo archive can also be compared.
                write_snapshot(archive, snap, SNAP_ID)
                demo_compare = http_json(base + "/api/compare?id=" + SNAP_ID)
                self.assertEqual(demo_compare["actual"]["solar"][0], 84.0)
                self.assertEqual(demo_compare["actual"]["home"][0], 118.0)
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
