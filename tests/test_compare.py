"""Comparison of a saved demo plan with recorded demo history."""
import copy
import datetime as dt
import unittest

from support import SNAP_ID, import_service, load_demo_history, load_demo_snapshot, temp_archive, write_snapshot


def series_slot(history, group, title, start):
    for series in history:
        if series.get("group") == group and series.get("title") == title:
            for slot in series.get("data") or []:
                if slot.get("start") == start:
                    return slot
    raise AssertionError(f"missing {group}/{title} at {start}")


def bucket_index(compare, start):
    for i, bucket in enumerate(compare["buckets"]):
        if bucket["start"] == start:
            return i
    raise AssertionError(f"missing bucket {start}")


class CompareTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = load_demo_snapshot()
        self.history = load_demo_history()
        self.archive_cm = temp_archive()
        self.archive = self.archive_cm.__enter__()
        write_snapshot(self.archive, self.snapshot)
        self.service = import_service(ARCHIVE_DIR=self.archive, EVCC_URL="http://127.0.0.1:9", TZ="Europe/Berlin")
        self.service.fetch_history = lambda start, end: (self.history, "demo", None)

    def tearDown(self):
        self.archive_cm.__exit__(None, None, None)

    def compare(self):
        result = self.service.compare(SNAP_ID)
        self.assertNotIn("error", result)
        return result

    def test_actuals_cover_solar_battery_car_grid_and_home(self):
        result = self.compare()
        i = bucket_index(result, "2026-06-20T06:00:00+02:00")
        self.assertEqual(result["actual"]["solar"][i], 84.0)
        self.assertEqual(result["actual"]["home"][i], 118.0)
        self.assertEqual(result["actual"]["gridImport"][i], 34.0)

        battery = next(d for d in result["devices"] if d["type"] == "battery")
        vehicle = next(d for d in result["devices"] if d["type"] == "vehicle")
        charge_i = bucket_index(result, "2026-06-20T06:15:00+02:00")
        self.assertEqual(battery["actualChargeWh"][charge_i], 15.0)
        self.assertEqual(battery["actualDischargeWh"][charge_i], 0.0)

        car_i = bucket_index(result, "2026-06-20T12:45:00+02:00")
        self.assertEqual(vehicle["actualChargeWh"][car_i], 1505.0)

        grid_i = bucket_index(result, "2026-06-20T13:00:00+02:00")
        self.assertEqual(result["actual"]["gridImport"][grid_i], 628.0)
        home_i = bucket_index(result, "2026-06-20T12:00:00+02:00")
        self.assertEqual(result["actual"]["home"][home_i], 544.0)

    def test_two_cars_and_two_batteries_are_combined(self):
        result = self.compare()
        batteries = [d for d in result["devices"] if d["type"] == "battery"]
        vehicles = [d for d in result["devices"] if d["type"] == "vehicle"]
        self.assertEqual(len(batteries), 1)
        self.assertEqual(len(vehicles), 1)
        self.assertIn("battery", batteries[0]["title"])
        self.assertIn("Speicher", batteries[0]["title"])
        self.assertIn("Wallbox", vehicles[0]["title"])
        self.assertIn("Garage", vehicles[0]["title"])

        # 06:15: battery charged 0.015 kWh, Speicher 0. Last-series-wins would drop the first battery.
        i = bucket_index(result, "2026-06-20T06:15:00+02:00")
        self.assertEqual(batteries[0]["actualChargeWh"][i], 15.0)

        # 12:45: Wallbox 0.925 + Garage 0.580 kWh.
        j = bucket_index(result, "2026-06-20T12:45:00+02:00")
        wallbox = series_slot(self.history, "loadpoint", "Wallbox", "2026-06-20T12:45:00+02:00")
        garage = series_slot(self.history, "loadpoint", "Garage", "2026-06-20T12:45:00+02:00")
        self.assertEqual(vehicles[0]["actualChargeWh"][j], (wallbox["energy"] + garage["energy"]) * 1000.0)

    def test_battery_discharge_from_both_series_is_combined(self):
        history = copy.deepcopy(self.history)
        start = "2026-06-20T16:00:00+02:00"
        # The demo day ends at 15:15, so add one later slot with discharge on both batteries.
        for series in history:
            if series.get("group") != "battery":
                continue
            series["data"].append({
                "start": start,
                "end": "2026-06-20T16:15:00+02:00",
                "energy": 0.0,
                "returnEnergy": 0.2 if series["title"] == "battery" else 0.1,
                "socTemp": 40,
            })
        self.history = history
        self.service.fetch_history = lambda start, end: (self.history, "demo", None)
        result = self.compare()
        battery = next(d for d in result["devices"] if d["type"] == "battery")
        i = bucket_index(result, start)
        self.assertAlmostEqual(battery["actualDischargeWh"][i], 300.0)
        self.assertAlmostEqual(battery["actualChargeWh"][i], 0.0)

    def test_missing_history_slot_stays_empty(self):
        history = copy.deepcopy(self.history)
        missing = "2026-06-20T06:15:00+02:00"
        for series in history:
            if series.get("group") == "pv":
                series["data"] = [slot for slot in series["data"] if slot.get("start") != missing]
            if series.get("group") == "home":
                for slot in series["data"]:
                    if slot.get("start") == missing:
                        slot["energy"] = None
        self.history = history
        self.service.fetch_history = lambda start, end: (self.history, "demo", None)
        result = self.compare()
        i = bucket_index(result, missing)
        self.assertIsNone(result["actual"]["solar"][i])
        self.assertIsNone(result["actual"]["home"][i])
        self.assertNotEqual(result["actual"]["solar"][i], 0)
        self.assertEqual(result["actual"]["solar"][i - 1], 84.0)

    def test_first_partial_quarter_hour_is_scaled(self):
        snap = copy.deepcopy(self.snapshot)
        stamps = snap["optimizerPlan"]["details"]["timestamp"]
        shift = dt.timedelta(minutes=7)
        snap["optimizerPlan"]["details"]["timestamp"] = [
            (dt.datetime.fromisoformat(stamp) + shift).isoformat() for stamp in stamps
        ]
        write_snapshot(self.archive, snap)
        result = self.compare()
        first = result["buckets"][0]
        self.assertTrue(first["partial"])
        self.assertEqual(first["start"], "2026-06-20T06:00:00+02:00")
        self.assertEqual(first["planSeconds"], 8 * 60)
        expected = 84.0 * (8 * 60) / 900
        self.assertAlmostEqual(result["actual"]["solar"][0], expected)
        self.assertAlmostEqual(result["actual"]["home"][0], 118.0 * (8 * 60) / 900)
        self.assertAlmostEqual(result["actual"]["gridImport"][0], 34.0 * (8 * 60) / 900)


if __name__ == "__main__":
    unittest.main()
