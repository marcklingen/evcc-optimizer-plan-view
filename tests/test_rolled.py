"""Debugger rolled forecast: last minute plan strictly before each interval."""
import datetime as dt
import json
import unittest
from zoneinfo import ZoneInfo

from support import FakeEvcc, http_json, load_demo_snapshot, start_service, stop_service, temp_archive, write_snapshot
from test_minute_archive import write_minute

TZ = ZoneInfo("Europe/Berlin")


def shift_plan_to(plan, start):
    shifted = json.loads(json.dumps(plan))
    stamps = shifted["details"]["timestamp"]
    first = dt.datetime.fromisoformat(stamps[0])
    delta = start - first
    shifted["details"]["timestamp"] = [
        (dt.datetime.fromisoformat(stamp) + delta).isoformat() for stamp in stamps
    ]
    shifted["updated"] = start.isoformat()
    return shifted


class RolledForecastTests(unittest.TestCase):
    def test_uses_last_minute_plan_strictly_before_interval_and_not_the_core_archive(self):
        snap = load_demo_snapshot()
        day = dt.datetime.now(TZ).replace(hour=6, minute=0, second=0, microsecond=0)
        plan = shift_plan_to(snap["optimizerPlan"], day)
        with temp_archive() as archive, FakeEvcc(plan=plan) as evcc:
            write_snapshot(
                archive,
                {"capturedAt": day.isoformat(timespec="seconds"), "optimizerPlan": plan},
                f"{day.date().isoformat()}/060000.json.gz",
            )
            write_minute(
                archive,
                day.date().isoformat(),
                "055000.json.gz",
                day.replace(hour=5, minute=50).isoformat(timespec="seconds"),
                plan=plan,
            )
            write_minute(
                archive,
                day.date().isoformat(),
                "060000.json.gz",
                day.isoformat(timespec="seconds"),
                plan=plan,
            )
            write_minute(
                archive,
                day.date().isoformat(),
                "061000.json.gz",
                day.replace(minute=10).isoformat(timespec="seconds"),
                plan=plan,
            )
            proc, base = start_service(archive, evcc.url)
            try:
                rolled = http_json(base + "/api/minute/rolled?day=" + day.date().isoformat())
                by_start = {bucket["start"]: bucket for bucket in rolled["buckets"]}
                solar = {
                    bucket["start"]: value
                    for bucket, value in zip(rolled["buckets"], rolled["planned"]["solar"])
                }
                before = day.replace(hour=5, minute=45).isoformat()
                at_six = day.isoformat()
                at_quarter = day.replace(minute=15).isoformat()
                self.assertIsNone(by_start[before]["sourceId"])
                self.assertIsNone(solar[before])
                self.assertEqual(by_start[at_six]["sourceId"], f"minute/{day.date().isoformat()}/055000.json.gz")
                self.assertEqual(solar[at_six], 88.3)
                self.assertEqual(by_start[at_quarter]["sourceId"], f"minute/{day.date().isoformat()}/061000.json.gz")
                self.assertGreater(rolled["missingPlanIntervals"], 0)
                self.assertIn(
                    "Intervals with no minute plan saved before they started have no planned slice.",
                    rolled["notes"],
                )
            finally:
                stop_service(proc)


if __name__ == "__main__":
    unittest.main()
