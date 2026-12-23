"""INA219 driver and publishing tests against a simulated chip; no I2C bus is used."""
import importlib.machinery
import importlib.util
import json
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ext_sensor_lib"))
import ina219  # noqa: E402

loader = importlib.machinery.SourceFileLoader("ina219_test_config", str(ROOT / "src/config.py.example"))
config = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(config)
spec = importlib.util.spec_from_file_location("ina219_test_monitor", ROOT / "src/rpi-cpu2mqtt.py")
monitor = importlib.util.module_from_spec(spec)
with patch.dict(sys.modules, {"config": config, "update": types.ModuleType("update")}):
    spec.loader.exec_module(monitor)


class FakeBus:
    """Register file of an INA219; only register-pointer writes are accepted."""
    def __init__(self, shunt_raw, bus_volts):
        self.registers = {1: shunt_raw & 0xFFFF, 2: int(round(bus_volts / 0.004)) << 3}
        self.pointer = None

    def write(self, data):
        assert len(data) == 1, "the driver must not write to the chip's registers"
        self.pointer = data[0]

    def read(self, _):
        return self.registers[self.pointer].to_bytes(2, "big")

    def close(self):
        pass


def read(shunt_raw, volts, **options):
    with patch("builtins.open", return_value=FakeBus(shunt_raw, volts)), \
            patch.object(ina219.fcntl, "ioctl"), patch.object(ina219.time, "sleep"):
        return ina219.read(**options)


class DriverTests(unittest.TestCase):
    def test_charging_pack(self):
        self.assertEqual(read(1000, 12.0, shunt_ohms=0.01, battery_cells=3), {
            "voltage": 12.0, "current": 1.0, "power": 12.0, "battery": 83.3, "charging": "ON"})

    def test_negative_current_and_inversion(self):
        self.assertEqual(read(-1000, 4.0, shunt_ohms=0.1),
                         {"voltage": 4.0, "current": -0.1, "power": -0.4})
        self.assertEqual(read(-1000, 4.0, shunt_ohms=0.1, invert_current=True)["current"], 0.1)


class PublishTests(unittest.TestCase):
    def publish(self, reading):
        item = ["UPS", "ina219", 0x41, reading, {"shunt_ohms": 0.01, "battery_cells": 3}]
        tag_reader = ["Door", "mfrc522", 0, "04A2B3C4"]
        client = Mock(_out_messages={})
        with patch.object(monitor, "hostname", "host"), \
                patch.object(monitor, "build_device_info", return_value={}), \
                patch.object(config, "ext_sensors", [tag_reader, item]), \
                patch.object(config, "use_availability", True), \
                patch.object(config, "discovery_messages", True):
            monitor._publish_to_mqtt(client, {"ext_sensors": [tag_reader, item]})
        return {c.args[0]: c.args[1] for c in client.publish.call_args_list}

    def check(self, reading, availability):
        sent = self.publish(reading)
        for field in ("voltage", "current", "power", "battery", "charging"):
            component = "binary_sensor" if field == "charging" else "sensor"
            data = json.loads(sent[f"{config.mqtt_discovery_prefix}/{component}/"
                                   f"{config.mqtt_topic_prefix}/host_UPS_{field}_status/config"])
            self.assertEqual(sent[data["state_topic"]], reading and reading[field])
            self.assertEqual(sent[data["availability_topic"]], availability)
        self.assertTrue(any(t.endswith("mfrc522_door") for t in sent))

    def test_readings_next_to_an_rfid_reader(self):
        self.check({"voltage": 12.0, "current": 1.0, "power": 12.0, "battery": 83.3,
                    "charging": "ON"}, "online")

    def test_read_error_marks_every_sensor_unavailable(self):
        self.check(None, "offline")

    def test_read_error_is_handled(self):
        item = ["UPS", "ina219", "0x41", {"voltage": 1}]
        with patch.object(monitor, "ext_sensors", [item], create=True), \
                patch.object(config, "ext_sensors", [item]), \
                patch.object(monitor, "ina219", Mock(read=Mock(side_effect=OSError("no device"))), create=True):
            monitor.read_ext_sensors()
        self.assertIsNone(item[3])


if __name__ == "__main__":
    unittest.main()
