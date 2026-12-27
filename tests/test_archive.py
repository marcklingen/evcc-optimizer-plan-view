"""Archive behaviour using the synthetic demo plan."""
import datetime as dt
import os
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

from support import FakeEvcc, SNAP_ID, import_service, load_demo_snapshot, read_snapshot, temp_archive, write_snapshot

TZ = ZoneInfo("Europe/Berlin")


class ArchiveTests(unittest.TestCase):
    def test_snapshot_path_and_optimizer_plan(self):
        snap = load_demo_snapshot()
        with temp_archive() as archive, FakeEvcc(plan=snap["optimizerPlan"]) as evcc:
            service = import_service(ARCHIVE_DIR=archive, EVCC_URL=evcc.url, TZ="Europe/Berlin")
            path = service.archive_once()
            self.assertIsNotNone(path)
            rel = os.path.relpath(path, archive)
            day, name = rel.split("/", 1)
            dt.date.fromisoformat(day)
            self.assertRegex(name, r"^\d{6}\.json\.gz$")
            saved = read_snapshot(path)
            self.assertEqual(saved["optimizerPlan"]["updated"], snap["optimizerPlan"]["updated"])
            self.assertTrue(saved["optimizerPlan"]["req"])
            self.assertTrue(saved["optimizerPlan"]["res"])
            self.assertNotIn("errors", saved)

    def test_failed_evcc_read_still_writes_snapshot(self):
        with temp_archive() as archive:
            service = import_service(
                ARCHIVE_DIR=archive,
                EVCC_URL="http://127.0.0.1:1",
                TZ="Europe/Berlin",
            )
            path = service.archive_once()
            self.assertIsNotNone(path)
            saved = read_snapshot(path)
            self.assertTrue(saved.get("errors"))
            self.assertIsNone(saved.get("optimizerPlan"))

    def test_retention_deletes_only_old_day_folders(self):
        with temp_archive() as archive:
            archive_path = Path(archive)
            old = archive_path / "2020-01-01"
            keep = archive_path / "2026-06-20"
            other = archive_path / "notes"
            old.mkdir()
            keep.mkdir()
            other.mkdir()
            (old / "010000.json.gz").write_bytes(b"old")
            (keep / "060000.json.gz").write_bytes(b"keep")
            (other / "readme.txt").write_text("not a day folder", encoding="utf-8")
            service = import_service(ARCHIVE_DIR=archive, RETENTION_DAYS=30, TZ="Europe/Berlin")
            removed = service.prune(dt.datetime(2026, 6, 20, 12, 0, tzinfo=TZ))
            self.assertEqual(removed, 1)
            self.assertFalse(old.exists())
            self.assertTrue(keep.exists())
            self.assertTrue((keep / "060000.json.gz").exists())
            self.assertTrue(other.exists())

    def test_restart_does_not_save_second_snapshot_in_same_interval(self):
        snap = load_demo_snapshot()
        with temp_archive() as archive, FakeEvcc(plan=snap["optimizerPlan"]) as evcc:
            service = import_service(
                ARCHIVE_DIR=archive,
                EVCC_URL=evcc.url,
                TZ="Europe/Berlin",
                ARCHIVE_INTERVAL_MINUTES=15,
            )
            service.archive_missing_interval_on_start()
            first = service.list_snapshots()
            self.assertEqual(len(first), 1)
            service.archive_missing_interval_on_start()
            second = service.list_snapshots()
            self.assertEqual(len(second), 1)
            self.assertEqual(first[0]["id"], second[0]["id"])

    def test_existing_interval_snapshot_is_kept_on_start(self):
        snap = load_demo_snapshot()
        with temp_archive() as archive, FakeEvcc(plan=snap["optimizerPlan"]) as evcc:
            service = import_service(ARCHIVE_DIR=archive, EVCC_URL=evcc.url, TZ="Europe/Berlin")
            now = dt.datetime.now(TZ)
            start = service.current_interval_start(now)
            day = start.strftime("%Y-%m-%d")
            name = start.strftime("%H%M%S") + ".json.gz"
            write_snapshot(
                archive,
                {"capturedAt": start.isoformat(timespec="seconds"), "optimizerPlan": snap["optimizerPlan"]},
                f"{day}/{name}",
            )
            service.archive_missing_interval_on_start()
            snaps = service.list_snapshots()
            self.assertEqual(len(snaps), 1)
            self.assertEqual(snaps[0]["id"], f"{day}/{name}")


if __name__ == "__main__":
    unittest.main()
