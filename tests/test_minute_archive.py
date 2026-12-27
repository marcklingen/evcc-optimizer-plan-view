"""Minute archive: separate subfolder, rolling retention, opt-out."""
import datetime as dt
import gzip
import json
import os
import tempfile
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
)

TZ = ZoneInfo("Europe/Berlin")


def write_minute(archive, day, name, captured, plan=None):
    path = Path(archive) / "minute" / day / name
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"capturedAt": captured, "optimizerPlan": plan if plan is not None else {"updated": captured}}
    with gzip.open(path, "wt", encoding="utf-8") as fh:
        json.dump(payload, fh)
    return path


class MinuteArchiveTests(unittest.TestCase):
    def test_defaults_are_on(self):
        with temp_archive() as archive, FakeEvcc() as evcc:
            proc, base = start_service(archive, evcc.url)
            try:
                status = http_json(base + "/api/status")
                minute = status["minuteArchive"]
                self.assertTrue(minute["enabled"])
                self.assertEqual(minute["intervalMinutes"], 1)
                self.assertEqual(minute["retentionHours"], 24)
            finally:
                stop_service(proc)

    def test_writes_separate_subfolder_and_is_hidden_from_listing(self):
        snap = load_demo_snapshot()
        with temp_archive() as archive, FakeEvcc(plan=snap["optimizerPlan"]) as evcc:
            proc, base = start_service(archive, evcc.url)
            try:
                core = wait_until(
                    lambda: http_json(base + "/api/snapshots").get("snapshots"),
                    timeout=10,
                    message="core snapshot",
                )
                minute = wait_until(
                    lambda: http_json(base + "/api/minute/snapshots").get("snapshots"),
                    timeout=10,
                    message="minute snapshot",
                )
                self.assertEqual(len(core), 1)
                self.assertGreaterEqual(len(minute), 1)
                first = Path(archive) / minute[0]["id"]
                self.assertTrue(str(first).startswith(os.path.join(archive, "minute") + os.sep))
                saved = read_snapshot(first)
                self.assertEqual(saved["optimizerPlan"]["updated"], snap["optimizerPlan"]["updated"])
                listed = http_json(base + "/api/snapshots")["snapshots"]
                self.assertEqual(len(listed), 1)
                self.assertEqual(listed[0]["id"], core[0]["id"])
                self.assertTrue(all(not item["id"].startswith("minute/") for item in listed))
            finally:
                stop_service(proc)

    def test_rolling_retention_deletes_only_old_minute_files(self):
        with temp_archive() as archive, FakeEvcc() as evcc:
            now = dt.datetime.now(TZ)
            old_at = now - dt.timedelta(hours=25)
            edge_at = now - dt.timedelta(hours=23, minutes=50)
            recent_at = now - dt.timedelta(hours=1)
            core = Path(archive) / now.date().isoformat()
            core.mkdir()
            core_file = core / "104500.json.gz"
            core_file.write_bytes(b"core")
            old = write_minute(archive, old_at.date().isoformat(), old_at.strftime("%H%M%S") + ".json.gz", old_at.isoformat(timespec="seconds"))
            edge = write_minute(archive, edge_at.date().isoformat(), edge_at.strftime("%H%M%S") + ".json.gz", edge_at.isoformat(timespec="seconds"))
            recent = write_minute(archive, recent_at.date().isoformat(), recent_at.strftime("%H%M%S") + ".json.gz", recent_at.isoformat(timespec="seconds"))
            proc, _base = start_service(archive, evcc.url)
            try:
                wait_until(lambda: not old.exists(), timeout=10, message="old minute snapshot pruned")
                self.assertFalse(old.exists())
                self.assertTrue(edge.exists())
                self.assertTrue(recent.exists())
                self.assertTrue(core_file.exists())
            finally:
                stop_service(proc)

    def test_core_prune_ignores_minute_subfolder(self):
        with temp_archive() as archive, FakeEvcc() as evcc:
            old_day = (dt.datetime.now(TZ).date() - dt.timedelta(days=40)).isoformat()
            old_core = Path(archive) / old_day
            old_core.mkdir()
            (old_core / "010000.json.gz").write_bytes(b"old")
            minute = write_minute(archive, old_day, "010000.json.gz", f"{old_day}T01:00:00+01:00")
            cfg = tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False)
            cfg.write("minute_archive_enabled: false\nretention_days: 30\n")
            cfg.close()
            proc = None
            try:
                proc, _base = start_service(archive, evcc.url, config=cfg.name)
                wait_until(lambda: not old_core.exists(), timeout=10, message="old core day pruned")
                self.assertFalse(old_core.exists())
                self.assertTrue(minute.exists())
            finally:
                if proc:
                    stop_service(proc)
                os.unlink(cfg.name)

    def test_opt_out_does_not_write(self):
        snap = load_demo_snapshot()
        with temp_archive() as archive, FakeEvcc(plan=snap["optimizerPlan"]) as evcc:
            cfg = tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False)
            cfg.write("minute_archive_enabled: false\n")
            cfg.close()
            proc = None
            try:
                proc, base = start_service(archive, evcc.url, config=cfg.name)
                status = http_json(base + "/api/status")
                self.assertFalse(status["minuteArchive"]["enabled"])
                core = wait_until(
                    lambda: http_json(base + "/api/snapshots").get("snapshots"),
                    timeout=10,
                    message="core snapshot with minute archive disabled",
                )
                self.assertEqual(len(core), 1)
                self.assertFalse((Path(archive) / "minute").exists())
            finally:
                if proc:
                    stop_service(proc)
                os.unlink(cfg.name)


if __name__ == "__main__":
    unittest.main()
