"""Archive behaviour using the synthetic demo plan."""
import datetime as dt
import os
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

from support import (
    FakeEvcc,
    http_json,
    load_demo_snapshot,
    read_snapshot,
    start_service,
    stop_service,
    temp_archive,
    wait_until,
    write_snapshot,
)

TZ = ZoneInfo("Europe/Berlin")


def current_interval_start(now, minutes=15):
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    elapsed = (now - midnight).total_seconds()
    secs = minutes * 60
    k = int(elapsed // secs)
    return midnight + dt.timedelta(seconds=k * secs)


class ArchiveTests(unittest.TestCase):
    def test_snapshot_path_and_optimizer_plan(self):
        snap = load_demo_snapshot()
        with temp_archive() as archive, FakeEvcc(plan=snap["optimizerPlan"]) as evcc:
            proc, base = start_service(archive, evcc.url)
            try:
                snapshots = wait_until(
                    lambda: http_json(base + "/api/snapshots").get("snapshots"),
                    timeout=10,
                    message="startup snapshot",
                )
                self.assertEqual(len(snapshots), 1)
                rel = snapshots[0]["id"]
                day, name = rel.split("/", 1)
                dt.date.fromisoformat(day)
                self.assertRegex(name, r"^\d{6}\.json\.gz$")
                saved = read_snapshot(Path(archive) / rel)
                self.assertEqual(saved["optimizerPlan"]["updated"], snap["optimizerPlan"]["updated"])
                self.assertTrue(saved["optimizerPlan"]["req"])
                self.assertTrue(saved["optimizerPlan"]["res"])
                self.assertNotIn("errors", saved)
            finally:
                stop_service(proc)

    def test_failed_evcc_read_still_writes_snapshot(self):
        with temp_archive() as archive:
            proc, base = start_service(archive, "http://127.0.0.1:1")
            try:
                snapshots = wait_until(
                    lambda: http_json(base + "/api/snapshots").get("snapshots"),
                    timeout=10,
                    message="error snapshot",
                )
                self.assertEqual(len(snapshots), 1)
                saved = read_snapshot(Path(archive) / snapshots[0]["id"])
                self.assertTrue(saved.get("errors"))
                self.assertIsNone(saved.get("optimizerPlan"))
            finally:
                stop_service(proc)

    def test_retention_deletes_only_old_day_folders(self):
        with temp_archive() as archive, FakeEvcc() as evcc:
            archive_path = Path(archive)
            today = dt.datetime.now(TZ).date()
            old = archive_path / (today - dt.timedelta(days=40)).isoformat()
            keep = archive_path / today.isoformat()
            other = archive_path / "notes"
            old.mkdir()
            keep.mkdir()
            other.mkdir()
            (old / "010000.json.gz").write_bytes(b"old")
            (keep / "060000.json.gz").write_bytes(b"keep")
            (other / "readme.txt").write_text("not a day folder", encoding="utf-8")
            proc, _base = start_service(archive, evcc.url, extra_env={"RETENTION_DAYS": "30"})
            try:
                wait_until(lambda: not old.exists(), timeout=10, message="old day pruned")
                self.assertFalse(old.exists())
                self.assertTrue(keep.exists())
                self.assertTrue((keep / "060000.json.gz").exists())
                self.assertTrue(other.exists())
            finally:
                stop_service(proc)

    def test_restart_does_not_save_second_snapshot_in_same_interval(self):
        snap = load_demo_snapshot()
        with temp_archive() as archive, FakeEvcc(plan=snap["optimizerPlan"]) as evcc:
            proc, base = start_service(
                archive, evcc.url, extra_env={"ARCHIVE_INTERVAL_MINUTES": "15"}
            )
            try:
                first = wait_until(
                    lambda: http_json(base + "/api/snapshots").get("snapshots"),
                    timeout=10,
                    message="first startup snapshot",
                )
                self.assertEqual(len(first), 1)
            finally:
                stop_service(proc)
            proc, base = start_service(
                archive, evcc.url, extra_env={"ARCHIVE_INTERVAL_MINUTES": "15"}
            )
            try:
                second = wait_until(
                    lambda: http_json(base + "/api/snapshots").get("snapshots"),
                    timeout=10,
                    message="snapshots after restart",
                )
                self.assertEqual(len(second), 1)
                self.assertEqual(first[0]["id"], second[0]["id"])
            finally:
                stop_service(proc)

    def test_existing_interval_snapshot_is_kept_on_start(self):
        snap = load_demo_snapshot()
        with temp_archive() as archive, FakeEvcc(plan=snap["optimizerPlan"]) as evcc:
            now = dt.datetime.now(TZ)
            start = current_interval_start(now)
            day = start.strftime("%Y-%m-%d")
            name = start.strftime("%H%M%S") + ".json.gz"
            write_snapshot(
                archive,
                {"capturedAt": start.isoformat(timespec="seconds"), "optimizerPlan": snap["optimizerPlan"]},
                f"{day}/{name}",
            )
            proc, base = start_service(archive, evcc.url)
            try:
                snaps = wait_until(
                    lambda: http_json(base + "/api/snapshots").get("snapshots"),
                    timeout=10,
                    message="existing snapshot listed",
                )
                self.assertEqual(len(snaps), 1)
                self.assertEqual(snaps[0]["id"], f"{day}/{name}")
            finally:
                stop_service(proc)


if __name__ == "__main__":
    unittest.main()
