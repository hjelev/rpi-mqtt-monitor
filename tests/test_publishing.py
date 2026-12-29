"""What is sent to MQTT and the Home Assistant API for the different sensors.
Run with: python -m unittest discover tests"""

import importlib.util
import json
import os
import re
import sys
import types
import unittest
from unittest.mock import Mock, patch

import paho.mqtt.client as paho

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
config = types.ModuleType("config")
with open(os.path.join(ROOT, "src", "config.py.example")) as f:
    exec(f.read(), config.__dict__)
with patch.dict(sys.modules, {"config": config, "update": types.ModuleType("update")}):
    spec = importlib.util.spec_from_file_location(
        "rpi_cpu2mqtt_publishing", os.path.join(ROOT, "src", "rpi-cpu2mqtt.py"))
    monitor = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(monitor)

BASE = "rpi-MQTT-monitor/host/"
# topics Home Assistant's MQTT discovery accepts
DISCOVERY = re.compile(r"homeassistant/\w+/(?:[a-zA-Z0-9_-]+/)?[a-zA-Z0-9_-]+/config")


class PublishingTestCase(unittest.TestCase):
    def setUp(self):
        self.replace(monitor, "hostname", "host")
        self.replace(monitor, "build_device_info", Mock(return_value={}))
        self.replace(monitor.update, "check_git_version_remote", Mock(return_value="2.0"), create=True)
        self.replace(monitor, "get_release_notes", Mock(return_value=""))

    def replace(self, target, name, value, **kwargs):
        patcher = patch.object(target, name, value, **kwargs)
        patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def client(self):
        """A client that checks topics like the real one, but is not connected."""
        real = paho.Client()
        return Mock(publish=Mock(wraps=real.publish), _out_messages=[])

    def publish(self, values):
        client = self.client()
        monitor._publish_to_mqtt(client, values)
        return {c[0][0]: c[0][1] for c in client.publish.call_args_list}


class ExternalSensorNameTests(PublishingTestCase):
    def discovery(self, sensors):
        self.replace(config, "ext_sensors", sensors)
        sent = self.publish({"ext_sensors": sensors})
        found = {t: json.loads(p) for t, p in sent.items()
                 if t.endswith("/config") and "temperature" in p}
        for topic, data in found.items():
            self.assertRegex(topic, "^" + DISCOVERY.pattern + "$")
            self.assertIn(data["state_topic"], sent)
        return found

    def test_any_name_is_discovered(self):
        names = ["Living Room", "Room #1", "Кухня", "Мазе1", "a+b"]
        found = self.discovery([[n, "ds18b20", "x", 20.0] for n in names]
                               + [[n + " 2", "sht21", 0, ["20.0", "50.0"]] for n in names])
        self.assertEqual(len(found), 10)
        self.assertTrue(any(d["name"].startswith("Room #1 ") for d in found.values()))

    def test_plain_names_keep_their_topics(self):
        (topic, data), = self.discovery([["Attic-1", "ds18b20", "x", 20.0]]).items()
        self.assertEqual(topic, "homeassistant/sensor/rpi-MQTT-monitor/host_Attic-1_status/config")
        self.assertEqual(data["state_topic"], BASE + "ds18b20_status_Attic-1")


class ReadErrorTests(PublishingTestCase):
    def test_failed_reading_is_never_a_temperature(self):
        for use_availability in (False, True):
            with self.subTest(use_availability=use_availability):
                sensors = [["A", "ds18b20", "x", 21.0], ["B", "ds18b20", 0, -300], ["C", "sht21", 0, [-300, 0]]]
                self.replace(config, "ext_sensors", sensors)
                self.replace(config, "use_availability", use_availability)
                driver = Mock()
                driver.sensor_DS18B20.return_value = -300.0
                driver.get_available_sensors.return_value = []
                self.replace(monitor, "ds18b20", driver, create=True)
                self.replace(monitor, "SHT21", Mock(side_effect=OSError), create=True)
                values = {"ext_sensors": monitor.read_ext_sensors()}
                self.assertEqual([s[3] for s in sensors], [None, None, [None, None]])
                sent = self.publish(values)
                self.assertIsNone(sent[BASE + "ds18b20_status_A"])
                self.assertNotIn(-300, sent.values())

    def test_good_reading_is_kept(self):
        sensors = [["A", "ds18b20", "x", None]]
        self.replace(config, "ext_sensors", sensors)
        self.replace(monitor, "ds18b20", Mock(sensor_DS18B20=Mock(return_value=-5.5)), create=True)
        self.assertEqual(monitor.read_ext_sensors()[0][3], -5.5)


class SlugTests(PublishingTestCase):
    def test_colliding_disks_are_all_monitored(self):
        self.replace(config, "used_space_paths", [
            {"name": "Диск", "path": "/"}, {"name": "Данни", "path": "/"}, {"name": "My Data", "path": "/"}],
            create=True)
        slugs = [slug for slug, _, _ in monitor.extra_disks()]
        self.assertEqual((slugs[0], slugs[2]), ("disk", "my_data"))
        self.assertEqual(len(set(slugs)), 3)
        names = [json.loads(monitor.config_json("used_space_" + s, s))["name"] for s in slugs]
        self.assertTrue(names[0].startswith("Диск ") and names[1].startswith("Данни ")
                        and names[2].startswith("My Data "), names)

    def test_colliding_iperf3_targets_have_their_own_label(self):
        self.replace(config, "iperf3_targets", [{"name": "Хол", "host": "a"}, {"name": "Офис", "host": "b"}],
                     create=True)
        slugs = monitor._unique_slugs(["Хол", "Офис"])
        self.assertEqual([monitor._iperf3_label(s) for s in slugs], ["Хол", "Офис"])

    def test_colliding_rfid_readers_have_their_own_topic(self):
        readers = [["Врата", "mfrc522", 0, None], ["Гараж", "mfrc522", "0.1", None]]
        self.replace(config, "ext_sensors", readers)
        topics = [monitor.rfid_topic(r) for r in readers]
        self.assertEqual(topics[0], BASE + "mfrc522_disk")
        self.assertNotEqual(topics[0], topics[1])


class AvailabilityTests(PublishingTestCase):
    def test_discovery_names_exactly_the_published_availability_topics(self):
        self.replace(config, "use_availability", True)
        for name in ("uptime", "uptime_seconds", "local_ipv4", "rpi_power_status", "ups_status",
                     "display_control", "user_sessions", "ssd_health", "drive_temps", "sleep_state"):
            self.replace(config, name, True, create=True)
        self.replace(config, "ext_sensors", [["UPS", "ina219", 0x41, None]])
        sent = self.publish({
            "cpu_load": 1, "uptime": None, "uptime_seconds": 5, "local_ipv4": None, "rpi_power_status": None,
            "ups_status": None, "display_state": None, "user_sessions": None, "data_sent": 1,
            "data_received": 1, "drive_temps": {"nvme": 40},
            "ssd_health": {"sda": {"health": None, "power_on_hours": 3}}, "ext_sensors": config.ext_sensors})
        used = {json.loads(p).get("availability_topic") for t, p in sent.items() if t.endswith("/config")}
        self.assertEqual(used - {None}, {t for t in sent if t.endswith("_availability")})
        self.assertEqual(sent[BASE + "display_state_availability"], "offline")


class StatusTests(PublishingTestCase):
    def test_not_reported_online_while_suspending(self):
        self.assertEqual(self.publish({})[BASE + "status"], "1")
        sleeping = self.replace(monitor, "system_sleeping", Mock())
        sleeping.is_set.return_value = True
        self.assertNotIn(BASE + "status", self.publish({}))

    def test_client_ids_differ(self):
        with patch.object(monitor.paho, "Client") as client:
            client.return_value.is_connected.return_value = True
            for _ in range(2):
                monitor.create_mqtt_client()
        self.assertEqual(len({c[1]["client_id"] for c in client.call_args_list}), 2)


class UpdateEntityTests(PublishingTestCase):
    def test_state_is_sent_for_each_entity_that_reads_it(self):
        for git_update, update, expected in ((True, True, True), (False, True, True),
                                             (True, False, True), (False, False, False)):
            with self.subTest(git_update=git_update, update=update), \
                    patch.object(config, "git_update", git_update), patch.object(config, "update", update):
                client = self.client()
                monitor._publish_update_status_to_mqtt(client, "{}", None)
                topics = [c[0][0] for c in client.publish.call_args_list]
                self.assertEqual(topics.count(BASE + "git_update"), int(expected))


class HassApiTests(PublishingTestCase):
    def test_each_external_reading_is_its_own_entity(self):
        self.replace(config, "ext_sensors", [])
        monitor.rfid_reader_ok["door"] = True
        self.addCleanup(monitor.rfid_reader_ok.clear)
        send = self.replace(monitor, "send_sensor_data_to_home_assistant", Mock(return_value=True))
        self.assertTrue(monitor.publish_to_hass_api({"ext_sensors": [
            ["Housing", "ds18b20", "0", 21.5], ["ext2", "sht21", 0, ["20.1", "50.0"]],
            ["UPS", "ina219", 0x41, {"voltage": 12.0, "current": 1.0, "power": 12.0, "battery": 80,
                                     "charging": "ON"}, {"battery_cells": 3}],
            ["Door", "mfrc522", 0, None]]}))
        sent = {c[0][0]: c[0][1:] for c in send.call_args_list}
        self.assertEqual({k: v[0] for k, v in sent.items()}, {
            "sensor.host_ds18b20_status_housing": 21.5,
            "sensor.host_sht21_temp_status_ext2": "20.1", "sensor.host_sht21_hum_status_ext2": "50.0",
            "sensor.host_ina219_voltage_status_ups": 12.0, "sensor.host_ina219_current_status_ups": 1.0,
            "sensor.host_ina219_power_status_ups": 12.0, "sensor.host_ina219_battery_status_ups": 80,
            "binary_sensor.host_ina219_charging_status_ups": "on"})
        self.assertEqual(sent["sensor.host_ds18b20_status_housing"][1]["unit_of_measurement"], "°C")

    def test_bad_sensor_does_not_stop_the_others(self):
        send = self.replace(monitor, "send_sensor_data_to_home_assistant", Mock(return_value=True))
        self.replace(monitor, "log_exception", Mock())
        self.assertFalse(monitor.publish_to_hass_api(
            {"ext_sensors": [["bad", "sht21", 0, None], ["ok", "ds18b20", "0", 20.0]]}))
        send.assert_called_once()


class NvidiaTests(unittest.TestCase):
    def test_unsupported_metric_does_not_hide_the_others(self):
        nvml = Mock()
        nvml.nvmlDeviceGetPowerUsage.side_effect = RuntimeError("Not Supported")
        nvml.nvmlDeviceGetUtilizationRates.return_value.gpu = 7
        nvml.nvmlDeviceGetMemoryInfo.return_value = Mock(used=1, total=4)
        nvml.nvmlDeviceGetClockInfo.return_value = 900
        nvml.nvmlDeviceGetTemperature.return_value = 55
        with patch.dict(sys.modules, {"pynvml": nvml}):
            self.assertEqual(monitor.get_nvidia_gpu_stats(),
                             {"util": 7, "mem": 25.0, "freq": 900, "power": None, "temp": 55})


class GroupedMessageTests(PublishingTestCase):
    def csv(self, values):
        client = self.client()
        with patch.object(monitor, "create_mqtt_client", return_value=client):
            monitor.bulk_publish_to_mqtt(values)
        return client.publish.call_args[0][1].split(", ")

    def test_newer_sensors_are_added_at_the_end(self):
        old = {"cpu_load": 1, "used_space_paths": {"data": 50}, "ext_sensors": [["a", "ds18b20", "0", 20.5]]}
        before = self.csv(old)
        self.assertEqual((len(before), before[-2:]), (26, ["50", "20.5"]))
        after = self.csv(dict(old, ups_bcharge=77, nvidia_gpu_temp=60, amd_gpu_util=None, display_state="ON",
                              user_sessions=[{}, {}], drive_temps={"nvme": 41.0},
                              ssd_health={"sda": {"wear": 3}}))
        self.assertEqual(after, before + ["77", "60", "", "ON", "2", "41.0", "3"])


if __name__ == "__main__":
    unittest.main()
