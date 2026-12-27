"""HTTP access to the minute archive."""
import json
import os
import tempfile
import unittest
import urllib.error
import urllib.parse
import urllib.request

import datetime as dt
from zoneinfo import ZoneInfo

from support import FakeEvcc, http_json, load_demo_snapshot, start_service, stop_service, temp_archive, wait_until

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
    def test_list_and_read_minute_snapshots(self):
        snap = load_demo_snapshot()
        with temp_archive() as archive, FakeEvcc(plan=snap["optimizerPlan"]) as evcc:
            captured = dt.datetime.now(ZoneInfo("Europe/Berlin")).replace(microsecond=0) - dt.timedelta(minutes=8)
            day = captured.date().isoformat()
            name = captured.strftime("%H%M%S") + ".json.gz"
            captured_at = captured.isoformat(timespec="seconds")
            write_minute(archive, day, name, captured_at, plan=snap["optimizerPlan"])
            proc, base = start_service(archive, evcc.url)
            try:
                listed = wait_until(
                    lambda: http_json(base + "/api/minute/snapshots"),
                    timeout=10,
                    message="minute list",
                )
                ids = [item["id"] for item in listed["snapshots"]]
                sid = f"minute/{day}/{name}"
                self.assertIn(sid, ids)
                self.assertTrue(listed["archiveDir"].endswith("/minute"))
                item = next(i for i in listed["snapshots"] if i["id"] == sid)
                self.assertEqual(item["day"], day)
                self.assertEqual(item["file"], name)
                self.assertEqual(item["capturedAt"], captured_at)

                core = http_json(base + "/api/snapshots")
                self.assertTrue(all("minute" not in s["id"] for s in core["snapshots"]))

                for read_id in (sid, f"{day}/{name}"):
                    code, body = get(base + "/api/minute/snapshot?id=" + urllib.parse.quote(read_id, safe=""))
                    self.assertEqual(code, 200, read_id)
                    self.assertEqual(body["capturedAt"], captured_at)
                    self.assertIn("optimizerPlan", body)

                for bad in (
                    f"../{day}/{name}",
                    f"minute/../../{day}/110000.json.gz",
                    "/etc/passwd",
                    f"minute/{day}/../../config.yaml",
                    "",
                ):
                    code, body = get(base + "/api/minute/snapshot?id=" + urllib.parse.quote(bad, safe=""))
                    self.assertEqual(code, 400, bad)
                    self.assertEqual(body.get("error"), "invalid snapshot id")

                missing = f"minute/{day}/000000.json.gz"
                if missing == sid:
                    missing = f"minute/{day}/000001.json.gz"
                code, body = get(base + "/api/minute/snapshot?id=" + urllib.parse.quote(missing, safe=""))
                self.assertEqual(code, 404)
                self.assertEqual(body.get("error"), "snapshot not found")
            finally:
                stop_service(proc)

    def test_disabled_minute_list_is_empty(self):
        snap = load_demo_snapshot()
        with temp_archive() as archive, FakeEvcc(plan=snap["optimizerPlan"]) as evcc:
            write_minute(archive, "2026-12-27", "110200.json.gz", "2026-12-27T11:02:00+01:00")
            cfg = tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False)
            cfg.write("minute_archive_enabled: false\n")
            cfg.close()
            proc = None
            try:
                proc, base = start_service(archive, evcc.url, config=cfg.name)
                listed = http_json(base + "/api/minute/snapshots")
                self.assertEqual(listed["snapshots"], [])
                code, body = get(base + "/api/minute/snapshot?id=" + urllib.parse.quote("minute/2026-12-26/000000.json.gz", safe=""))
                self.assertEqual(code, 404)
            finally:
                if proc:
                    stop_service(proc)
                os.unlink(cfg.name)


if __name__ == "__main__":
    unittest.main()
