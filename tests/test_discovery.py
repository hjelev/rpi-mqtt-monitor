"""MQTT discovery payloads and Home Assistant restart handling; no broker is required."""
import importlib.machinery
import importlib.util
import json
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader("discovery_test_config", str(ROOT / "src/config.py.example"))
config = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(config)
spec = importlib.util.spec_from_file_location("discovery_test_monitor", ROOT / "src/rpi-cpu2mqtt.py")
monitor = importlib.util.module_from_spec(spec)
with patch.dict(sys.modules, {"config": config, "update": types.ModuleType("update")}):
    spec.loader.exec_module(monitor)


class Base(unittest.TestCase):
    def setUp(self):
        self.replace(monitor, "hostname", "My-Pi")
        self.replace(monitor, "build_device_info", lambda: {"identifiers": ["My-Pi"]})
        # Never let a stray command reach the real system.
        self.run_command = self.replace(monitor.subprocess, "run", Mock())
        monitor.refresh_event.clear()
        monitor.update_refresh_event.clear()

    def replace(self, target, name, value):
        patcher = patch.object(target, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def payload(self, what_config, device="0"):
        return json.loads(monitor.config_json(what_config, device))


class DiscoveryPayloadTests(Base):
    def test_origin_and_entity_id(self):
        data = self.payload("cpu_temp")
        self.assertEqual(data["origin"]["name"], "rpi-mqtt-monitor")
        self.assertEqual(data["default_entity_id"], "sensor.my_pi_cpu_temperature")
        self.assertEqual(self.payload("status")["default_entity_id"], "binary_sensor.my_pi_status")
        self.assertEqual(self.payload("restart_button")["default_entity_id"], "button.my_pi_system_restart")

    def test_entity_id_does_not_depend_on_language(self):
        english = self.payload("sda_temp", "sda")
        self.replace(config, "language", "bg")
        translated = self.payload("sda_temp", "sda")
        self.assertNotEqual(translated["name"], english["name"])
        self.assertEqual(translated["default_entity_id"], english["default_entity_id"])

    def test_ina219_entity_domains(self):
        self.assertEqual(self.payload("ina219_charging_status", "UPS")["default_entity_id"],
                         "binary_sensor.my_pi_ups_charging")
        self.assertEqual(self.payload("ina219_voltage_status", "UPS")["default_entity_id"],
                         "sensor.my_pi_ups_voltage")

    def test_diagnostic_category(self):
        for key, device in (("uptime", "0"), ("local_ipv4", "0"), ("sda_ssd_wear", "sda")):
            self.assertEqual(self.payload(key, device)["entity_category"], "diagnostic")
        for key in ("cpu_load", "restart_button"):
            self.assertNotIn("entity_category", self.payload(key))

    def test_network_counters(self):
        for key in ("data_sent", "data_received"):
            data = self.payload(key)
            self.assertEqual((data["unit_of_measurement"], data["device_class"], data["state_class"]),
                             ("MiB", "data_size", "total_increasing"))
            self.assertEqual(data["expire_after"], config.expire_after_time)

    def test_git_update_has_no_state_class(self):
        self.assertNotIn("state_class", self.payload("git_update"))


class AvailabilityTests(Base):
    def test_no_offline_availability_outside_service_mode(self):
        self.assertNotIn("availability", self.payload("cpu_load"))
        self.replace(config, "retain", False)
        self.assertFalse(monitor.status_retain())

    def test_service_mode_uses_status_topic(self):
        self.replace(monitor, "service_mode", True)
        self.replace(config, "retain", False)
        self.assertTrue(monitor.status_retain())
        for key in ("cpu_load", "restart_button", "uptime"):
            data = self.payload(key)
            self.assertEqual(data["availability_mode"], "all")
            self.assertEqual(data["availability"], [{
                "topic": "rpi-MQTT-monitor/My-Pi/status",
                "payload_available": "1", "payload_not_available": "0"}])

    def test_combined_with_use_availability(self):
        self.replace(monitor, "service_mode", True)
        self.replace(config, "use_availability", True)
        data = self.payload("cpu_load")
        self.assertNotIn("availability_topic", data)
        self.assertEqual(data["availability"][1], {"topic": "rpi-MQTT-monitor/My-Pi/cpu_load_availability"})

    def test_status_and_sleep_state_stay_available(self):
        self.replace(monitor, "service_mode", True)
        for key in ("status", "sleep_state"):
            self.assertNotIn("availability", self.payload(key))


class HomeAssistantRestartTests(Base):
    def setUp(self):
        super().setUp()
        self.timer = self.replace(monitor.threading, "Timer", Mock())

    def receive(self, payload, retain=False, topic="homeassistant/status"):
        monitor.on_message(Mock(), None, types.SimpleNamespace(topic=topic, payload=payload, retain=retain))

    def test_online_schedules_republish(self):
        self.receive(b"online")
        delay, callback = self.timer.call_args.args
        self.assertTrue(1 <= delay <= 5)
        callback()
        self.assertTrue(monitor.refresh_event.is_set())
        self.assertTrue(monitor.update_refresh_event.is_set())

    def test_offline_and_retained_are_ignored(self):
        self.receive(b"offline")
        self.receive(b"online", retain=True)
        self.timer.assert_not_called()

    def test_status_topic_never_runs_commands(self):
        self.replace(config, "restart_button", True)
        self.receive(b"restart")
        self.run_command.assert_not_called()

    def test_subscribes_on_connect(self):
        client = Mock()
        self.replace(monitor.paho, "Client", Mock(return_value=client))
        for topic, expected in (("homeassistant/status", 2), ("", 1)):
            with self.subTest(topic=topic), patch.object(config, "hass_status_topic", topic):
                client.subscribe.reset_mock()
                monitor.start_service_client()
                client.on_connect(client, None, {}, 0)
                self.assertEqual(client.subscribe.call_count, expected)

    def test_update_thread_resends_last_result_without_checking_again(self):
        published = []
        check = self.replace(monitor, "check_git_update", Mock(return_value="{}"))

        def publish(*args):
            published.append(args)
            if len(published) == 1:
                monitor.update_refresh_event.set()
            else:
                monitor.stop_event.set()

        self.replace(monitor, "publish_update_status_to_mqtt", publish)
        self.replace(config, "apt_updates", False)
        self.addCleanup(monitor.stop_event.clear)
        monitor.update_status()
        self.assertEqual(published, [("{}", None)] * 2)
        check.assert_called_once()


if __name__ == "__main__":
    unittest.main()
