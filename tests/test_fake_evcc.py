"""HTTP integration against a small fake evcc that serves the demo responses."""
import unittest

from support import FakeEvcc, SNAP_ID, http_json, load_demo_snapshot, start_service, stop_service, temp_archive, wait_until, write_snapshot


class FakeEvccIntegration(unittest.TestCase):
    def test_startup_snapshot_list_and_compare(self):
        snap = load_demo_snapshot()
        with temp_archive() as archive, FakeEvcc(plan=snap["optimizerPlan"]) as evcc:
            proc, base = start_service(
                archive, evcc.url, extra_env={"ARCHIVE_INTERVAL_MINUTES": "15"}
            )
            try:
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
                stop_service(proc)


if __name__ == "__main__":
    unittest.main()
