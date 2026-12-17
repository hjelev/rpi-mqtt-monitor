"""Protocol validation tests run inside the official Home Assistant image."""
import copy
import sys
import unittest

sys.path.insert(0, "/work")
from custom_components.rpi_mqtt_monitor.protocol import validate_snapshot


def snapshot(value=0, attributes=None):
    return {"version": 1, "readings": [{"key": "cpu_load", "value": value,
                                       "attributes": attributes or {}}]}


class ProtocolTests(unittest.TestCase):
    def test_zero_false_and_missing_values(self):
        for value in (0, False, None, ""):
            with self.subTest(value=value):
                self.assertEqual(validate_snapshot(snapshot(value))["cpu_load"]["value"], value)

    def test_numeric_strings_are_normalized(self):
        result = validate_snapshot(snapshot("12.5", {"state_class": "measurement"}))
        self.assertEqual(result["cpu_load"]["value"], 12.5)

    def test_invalid_payloads_and_values(self):
        invalid = [
            None, [], {"version": True, "readings": []},
            {"version": 2, "readings": []}, {"version": 1, "readings": {}},
            snapshot(float("nan")), snapshot(float("inf")), snapshot(10 ** 1000),
            snapshot("x" * 256), snapshot([]), snapshot({}),
            snapshot(1, {"device_class": "invented"}),
            snapshot(1, {"state_class": "invented"}),
            snapshot(1, {"device_class": "temperature", "unit_of_measurement": "%"}),
            snapshot("bad", {"state_class": "measurement"}),
            snapshot(False, {"state_class": "measurement"}),
            snapshot("now", {"device_class": "timestamp"}),
            snapshot("2026-12-17", {"device_class": "date", "state_class": "measurement"}),
            snapshot("2026-12-17T12:00:00", {"device_class": "timestamp"}),
            snapshot("not-a-date", {"device_class": "date"}),
            snapshot(1, {"details": float("nan")}),
        ]
        for payload in invalid:
            with self.subTest(payload=repr(payload)[:100]):
                with self.assertRaises(ValueError):
                    validate_snapshot(payload)

    def test_duplicate_invalid_and_missing_keys(self):
        for key in ("../other", "", "x" * 129, None):
            payload = snapshot()
            payload["readings"][0]["key"] = key
            with self.assertRaises(ValueError):
                validate_snapshot(payload)
        payload = snapshot()
        payload["readings"].append(copy.deepcopy(payload["readings"][0]))
        with self.assertRaises(ValueError):
            validate_snapshot(payload)
        payload = snapshot()
        del payload["readings"][0]["value"]
        with self.assertRaises(ValueError):
            validate_snapshot(payload)

    def test_identity_and_availability_cannot_be_overridden(self):
        result = validate_snapshot(snapshot(1, {
            "entity_id": "sensor.other", "unique_id": "other", "available": True,
            "device": {"identifiers": ["other"]}, "state": "spoofed",
            "friendly_name": "CPU Load", "extra": ["a", "b"],
        }))
        self.assertEqual(result["cpu_load"]["attributes"],
                         {"friendly_name": "CPU Load", "extra": ["a", "b"]})

    def test_dates_and_timezone_aware_timestamps(self):
        for value, device_class in (
            ("2026-12-17", "date"), ("2026-12-17T12:00:00+00:00", "timestamp")
        ):
            result = validate_snapshot(snapshot(value, {"device_class": device_class}))
            self.assertEqual(result["cpu_load"]["value"], value)


if __name__ == "__main__":
    unittest.main()
