"""Minute archive: separate subfolder, rolling retention, opt-out."""
import datetime as dt
import gzip
import json
import os
import tempfile
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

from support import FakeEvcc, import_service, load_demo_snapshot, read_snapshot, temp_archive, write_snapshot

TZ = ZoneInfo("Europe/Berlin")


def write_minute(archive, day, name, captured):
    path = Path(archive) / "minute" / day / name
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as fh:
        json.dump({"capturedAt": captured, "optimizerPlan": {"updated": captured}}, fh)
    return path


class MinuteArchiveTests(unittest.TestCase):
    def test_defaults_are_on(self):
        with temp_archive() as archive:
            service = import_service(ARCHIVE_DIR=archive, TZ="Europe/Berlin")
            self.assertTrue(service.CFG["minute_archive_enabled"])
            self.assertEqual(service.CFG["minute_archive_interval_minutes"], 1)
            self.assertEqual(service.CFG["minute_archive_retention_hours"], 24)

    def test_writes_separate_subfolder_and_is_hidden_from_listing(self):
        snap = load_demo_snapshot()
        with temp_archive() as archive, FakeEvcc(plan=snap["optimizerPlan"]) as evcc:
            service = import_service(ARCHIVE_DIR=archive, EVCC_URL=evcc.url, TZ="Europe/Berlin")
            core = service.archive_once()
            first = service.minute_archive_once()
            second = service.minute_archive_once()
            self.assertIsNotNone(first)
            self.assertTrue(str(first).startswith(os.path.join(archive, "minute") + os.sep))
            saved = read_snapshot(first)
            self.assertEqual(saved["optimizerPlan"]["updated"], snap["optimizerPlan"]["updated"])
            # unchanged plan is still saved
            self.assertEqual(read_snapshot(second)["optimizerPlan"]["updated"], snap["optimizerPlan"]["updated"])
            listed = service.list_snapshots()
            self.assertEqual(len(listed), 1)
            self.assertEqual(listed[0]["id"], os.path.relpath(core, archive))
            self.assertTrue(all(not item["id"].startswith("minute/") for item in listed))

    def test_rolling_retention_deletes_only_old_minute_files(self):
        with temp_archive() as archive:
            core = Path(archive) / "2026-12-26"
            core.mkdir()
            core_file = core / "104500.json.gz"
            core_file.write_bytes(b"core")
            old = write_minute(archive, "2026-12-26", "100000.json.gz", "2026-12-26T10:00:00+01:00")
            edge = write_minute(archive, "2026-12-26", "120000.json.gz", "2026-12-26T12:00:00+01:00")
            recent = write_minute(archive, "2026-12-27", "110000.json.gz", "2026-12-27T11:00:00+01:00")
            service = import_service(ARCHIVE_DIR=archive, TZ="Europe/Berlin")
            removed = service.prune_minute(dt.datetime(2026, 12, 27, 12, 0, tzinfo=TZ))
            self.assertEqual(removed, 1)
            self.assertFalse(old.exists())
            self.assertTrue(edge.exists())
            self.assertTrue(recent.exists())
            self.assertTrue(core_file.exists())

    def test_core_prune_ignores_minute_subfolder(self):
        with temp_archive() as archive:
            old_core = Path(archive) / "2020-01-01"
            old_core.mkdir()
            (old_core / "010000.json.gz").write_bytes(b"old")
            minute = write_minute(archive, "2020-01-01", "010000.json.gz", "2020-01-01T01:00:00+01:00")
            service = import_service(ARCHIVE_DIR=archive, RETENTION_DAYS=30, TZ="Europe/Berlin")
            removed = service.prune(dt.datetime(2026, 12, 27, 12, 0, tzinfo=TZ))
            self.assertEqual(removed, 1)
            self.assertFalse(old_core.exists())
            self.assertTrue(minute.exists())

    def test_opt_out_does_not_write(self):
        snap = load_demo_snapshot()
        with temp_archive() as archive, FakeEvcc(plan=snap["optimizerPlan"]) as evcc:
            cfg = tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False)
            cfg.write("minute_archive_enabled: false\n")
            cfg.close()
            try:
                service = import_service(
                    ARCHIVE_DIR=archive,
                    EVCC_URL=evcc.url,
                    TZ="Europe/Berlin",
                    CONFIG_FILE=cfg.name,
                )
                self.assertFalse(service.CFG["minute_archive_enabled"])
                self.assertIsNone(service.minute_archive_once())
                self.assertFalse((Path(archive) / "minute").exists())
                core = service.archive_once()
                self.assertIsNotNone(core)
            finally:
                os.unlink(cfg.name)


if __name__ == "__main__":
    unittest.main()
