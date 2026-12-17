"""Home Assistant REST publishing regressions; no live HA instance is required."""
import importlib.machinery
import importlib.util
import io
import json
from pathlib import Path
import sys
import threading
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader("api_test_config", str(ROOT / "src/config.py.example"))
config_spec = importlib.util.spec_from_loader(loader.name, loader)
config = importlib.util.module_from_spec(config_spec)
loader.exec_module(config)
spec = importlib.util.spec_from_file_location("api_test_monitor", ROOT / "src/rpi-cpu2mqtt.py")
monitor = importlib.util.module_from_spec(spec)
with patch.dict(sys.modules, {"config": config, "update": types.ModuleType("update")}):
    spec.loader.exec_module(monitor)


class APIPublishingTests(unittest.TestCase):
    def setUp(self):
        self.hostname = patch.object(monitor, "hostname", "test-host")
        self.hostname.start()
        self.addCleanup(self.hostname.stop)

    def test_companion_config_reuses_controls_without_an_mqtt_client(self):
        from unittest.mock import Mock
        server = Mock()
        flags = {key: True for key in ("restart_button", "shutdown_button", "suspend_button", "hibernate_button", "display_control", "session_control", "update", "sleep_state", "git_update")}
        flags["custom_scripts"] = [["/not/executed", "mdi:script", "backup"]]
        with patch.object(monitor, "companion_server", server), patch.multiple(config, **flags), patch.object(monitor, "on_message") as message:
            monitor.configure_companion()
            features, handlers = server.configure.call_args.args
            self.assertEqual(set(handlers), {"restart", "shutdown", "suspend", "hibernate", "display_on", "display_off", "lock_sessions", "logout_remote_sessions", "logout_all_sessions", "lock_session", "logout_session", "install", "backup"})
            self.assertIn("custom_script_backup", features["buttons"])
            handlers["restart"]("restart")
            self.assertIsNone(message.call_args.args[0])
            self.assertEqual(message.call_args.args[2].payload, b"restart")
        with patch.object(monitor, "companion_server", server), patch.multiple(config, **{k: False for k in flags if k != "custom_scripts"}), patch.object(config, "custom_scripts", []):
            monitor.configure_companion()
            self.assertEqual(server.configure.call_args.args[1], {})

    def test_companion_sleep_wake_and_rfid_do_not_connect_to_mqtt(self):
        server = Mock()
        with patch.object(monitor, "companion_server", server), patch.object(monitor, "start_service_client") as mqtt:
            monitor.on_system_sleep()
            server.wait_ack.assert_called_once()
            self.assertTrue(monitor.system_sleeping.is_set())
            monitor.on_system_wake()
            self.assertFalse(monitor.system_sleeping.is_set())
            monitor.publish_rfid_scan(None, ["Door", "mfrc522", 0, None], "AABB")
            server.emit.assert_called_with("tag", {"tag_id": "AABB"})
            mqtt.assert_not_called()

    def test_companion_update_failure_releases_lock_and_clears_progress(self):
        server = Mock()
        finished = threading.Event()
        def fail(*args, **kwargs):
            raise SystemExit(1)  # pip failure in the existing updater
        def record(payload):
            if payload.get("in_progress") is False:
                finished.set()
        server.set_update.side_effect = record
        with patch.object(monitor, "companion_server", server), patch.object(config, "update", True), patch.object(monitor.update, "check_git_version_remote", return_value="2", create=True), patch.object(monitor.update, "do_update", side_effect=fail, create=True), patch.object(monitor.os, "_exit") as exit:
            monitor.on_message(None, None, types.SimpleNamespace(payload=b"install"))
            self.assertTrue(finished.wait(3))
            for _ in range(100):
                if not monitor.install_lock.locked():
                    break
                threading.Event().wait(.01)
            self.assertFalse(monitor.install_lock.locked())
            self.assertFalse(server.set_update.call_args.args[0]["in_progress"])
            exit.assert_not_called()

    def test_verified_ssd_override_handles_a_misreporting_bridge(self):
        from unittest.mock import mock_open
        with patch.object(config, "ssd_devices", ["sde"], create=True), patch.object(monitor.glob, "glob", return_value=["/sys/block/sdb", "/sys/block/sde"]), patch("builtins.open", mock_open(read_data="1")):
            self.assertEqual(monitor._list_ssd_devices(), [("/dev/sde", "sde")])
        with patch.object(config, "ssd_devices", ["../unsafe"], create=True):
            with self.assertRaises(ValueError):
                monitor._list_ssd_devices()

    def test_zero_false_and_empty_scalar_are_published(self):
        with patch.object(monitor, "send_sensor_data_to_home_assistant", return_value=True) as send:
            self.assertTrue(monitor.publish_to_hass_api({
                "cpu_load": 0, "display_state": False, "custom_text": "",
            }))
        self.assertEqual([c.args[:2] for c in send.call_args_list], [
            ("sensor.test_host_cpu_load", 0),
            ("sensor.test_host_display_state", False),
            ("sensor.test_host_custom_text", ""),
        ])
        sessions = [c.kwargs["session"] for c in send.call_args_list]
        self.assertTrue(all(s is sessions[0] for s in sessions))

    def test_nested_values_and_session_counts_keep_existing_entity_ids(self):
        values = {
            "drive_temps": {"sda": 0},
            "ssd_health": {"sda": {"wear": 0}},
            "used_space_paths": {"backup": 0},
            "disk_details": {"disk_free": 0},
            "iperf3": {"lan": 0},
            "user_sessions": [],
        }
        with patch.object(monitor, "send_sensor_data_to_home_assistant", return_value=True) as send:
            self.assertTrue(monitor.publish_to_hass_api(values))
        self.assertEqual({c.args[0]: c.args[1] for c in send.call_args_list}, {
            "sensor.test_host_sda_temp": 0,
            "sensor.test_host_sda_ssd_wear": 0,
            "sensor.test_host_used_space_backup": 0,
            "sensor.test_host_disk_free": 0,
            "sensor.test_host_iperf3_lan": 0,
            "sensor.test_host_user_sessions": 0,
        })

    def test_missing_readings_reach_sender(self):
        with patch.object(monitor, "send_sensor_data_to_home_assistant", return_value=True) as send:
            monitor.publish_to_hass_api({
                "cpu_load": None, "user_sessions": None,
                "disk_details": {"disk_free": None}, "iperf3": {"lan": None},
            })
        self.assertEqual(len(send.call_args_list), 4)
        self.assertTrue(all(c.args[1] is None for c in send.call_args_list))

    def test_failure_does_not_prevent_remaining_readings(self):
        with patch.object(monitor, "send_sensor_data_to_home_assistant",
                          side_effect=[False, True]) as send:
            self.assertFalse(monitor.publish_to_hass_api({"cpu_load": 0, "cpu_temp": 40}))
        self.assertEqual(send.call_count, 2)

    def test_api_metadata_uses_state_attributes(self):
        with patch.object(monitor, "build_device_info", return_value={}):
            attributes = monitor.config_json("cpu_temp", hass_api=True)
            mqtt = json.loads(monitor.config_json("cpu_temp"))
        self.assertEqual(attributes["friendly_name"], mqtt["name"])
        self.assertEqual(attributes["unit_of_measurement"], "°C")
        for key in ("name", "unique_id", "value_template", "state_topic", "device"):
            self.assertNotIn(key, attributes)
        self.assertIn("unique_id", mqtt)
        self.assertIn("device", mqtt)


class APIRequestTests(unittest.TestCase):
    def test_http_success_payload_auth_and_trailing_slash(self):
        records = []
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers["Content-Length"])
                records.append((self.path, self.headers["Authorization"],
                                json.loads(self.rfile.read(length))))
                self.send_response(201)
                self.end_headers()
                self.wfile.write(b"{}")
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with patch.object(config, "hass_host", "http://127.0.0.1:%d/" % server.server_port), \
                    patch.object(config, "hass_token", "test-token"):
                self.assertTrue(monitor.send_sensor_data_to_home_assistant(
                    "sensor.test_api", None, {"friendly_name": "API test"}))
            self.assertEqual(records, [(
                "/api/states/sensor.test_api", "Bearer test-token",
                {"state": "unavailable", "attributes": {"friendly_name": "API test"}},
            )])
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_http_errors_are_reported_without_response_bodies(self):
        for status, message in ((401, "unauthorized"), (403, "forbidden"),
                                (302, "HTTP 302"), (500, "HTTP 500")):
            with self.subTest(status=status):
                client = Mock()
                client.post.return_value.status_code = status
                client.post.return_value.text = "private-response-body"
                output = io.StringIO()
                with redirect_stdout(output):
                    self.assertFalse(monitor.send_sensor_data_to_home_assistant(
                        "sensor.test_api", 0, {}, session=client))
                self.assertIn(message, output.getvalue())
                self.assertNotIn("private-response-body", output.getvalue())
                self.assertFalse(client.post.call_args.kwargs["allow_redirects"])
                self.assertEqual(client.post.call_args.kwargs["timeout"], 10)

    def test_timeout_is_reported_without_exception_details(self):
        client = Mock()
        client.post.side_effect = monitor.requests.Timeout("private-token-in-url")
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertFalse(monitor.send_sensor_data_to_home_assistant(
                "sensor.test_api", False, {}, session=client))
        self.assertIn("Timeout", output.getvalue())
        self.assertNotIn("private-token-in-url", output.getvalue())


class APIEntryPointTests(unittest.TestCase):
    def run_once(self, service, success):
        args = types.SimpleNamespace(display=False, hass_api=True, service=service)
        stop = Mock()
        stop.is_set.side_effect = [False, True]
        with patch.object(monitor, "args", args, create=True), \
                patch.object(monitor, "stop_event", stop), \
                patch.object(monitor, "collect_monitored_values", return_value={"cpu_load": 0}), \
                patch.object(monitor, "publish_to_hass_api", return_value=success) as publish, \
                patch.object(config, "hass_host", "http://ha.example:8123"), \
                patch.object(config, "hass_token", "test-token"), \
                patch.object(config, "random_delay", 0, create=True), \
                patch.object(config, "service_sleep_time", 0), \
                patch.object(config, "output_filename", ""):
            monitor.gather_and_send_info()
        publish.assert_called_once_with({"cpu_load": 0})

    def test_one_shot_failure_exits_nonzero(self):
        with self.assertRaises(SystemExit) as error:
            self.run_once(service=False, success=False)
        self.assertEqual(error.exception.code, 1)

    def test_one_shot_success_returns_normally(self):
        self.run_once(service=False, success=True)

    def test_service_continues_after_publish_failure(self):
        self.run_once(service=True, success=False)

class HwmonInputTests(unittest.TestCase):
    def test_stable_chip_selection_and_fault_availability(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "hwmon42"; root.mkdir()
            (root / "name").write_text("dnb20_ec")
            (root / "fan1_input").write_text("1947")
            entries = [{"chip": "dnb20_ec", "input": "fan1_input", "key": "cpu_fan_speed",
                        "name": "CPU fan speed", "unit": "rpm"}]
            with patch.object(config, "hwmon_sensors", entries), \
                    patch.object(monitor.glob, "glob", return_value=[str(root)]):
                readings = monitor.collect_hwmon_sensors()
                self.assertEqual(readings["cpu_fan_speed"]["value"], 1947)
                self.assertEqual(readings["cpu_fan_speed"]["attributes"]["unit_of_measurement"], "rpm")
                (root / "fan1_fault").write_text("1")
                self.assertIsNone(monitor.collect_hwmon_sensors()["cpu_fan_speed"]["value"])
                rows = list(monitor._hass_api_readings({"hwmon_sensors": readings}))
                self.assertTrue(rows[0][0].endswith("_cpu_fan_speed"))

    def test_missing_chip_and_invalid_input_never_read_arbitrary_paths(self):
        entries = [{"chip": "dnb20_ec", "input": "fan1_input", "key": "cpu_fan_speed"},
                   {"chip": "bad", "input": "../../etc/passwd", "key": "bad"}]
        with patch.object(config, "hwmon_sensors", entries), \
                patch.object(monitor.glob, "glob", return_value=[]):
            readings = monitor.collect_hwmon_sensors()
        self.assertEqual(list(readings), ["cpu_fan_speed"])
        self.assertIsNone(readings["cpu_fan_speed"]["value"])


class VoltageSourceTests(unittest.TestCase):
    def test_libsensors_vcore_without_sysfs_labels(self):
        result = Mock(stdout=json.dumps({"nct6795-isa-0a20": {
            "Adapter": "ISA adapter", "Vcore": {"in0_input": 0.928},
            "AVCC": {"in2_input": 3.42}}}))
        with patch.object(monitor.glob, "glob", return_value=[]), \
                patch.object(monitor.shutil, "which", return_value="/usr/bin/sensors"), \
                patch.object(monitor.subprocess, "run", return_value=result) as run:
            self.assertEqual(monitor._read_cpu_voltage_hwmon(), 0.928)
            self.assertEqual(run.call_args.args[0], ["sensors", "-j"])

    def test_unlabelled_rails_and_temperature_are_not_cpu_voltage(self):
        for features in ({"in0": {"in0_input": 1.2}},
                         {"CPU Temperature": {"temp1_input": 40}},
                         {"Vcore": {"in0_input": float("nan")}}):
            with patch.object(monitor.glob, "glob", return_value=[]), \
                    patch.object(monitor.shutil, "which", return_value="/usr/bin/sensors"), \
                    patch.object(monitor.subprocess, "run", return_value=Mock(
                        stdout=json.dumps({"chip": features}))):
                self.assertIsNone(monitor._read_cpu_voltage_hwmon())


class CompanionSenderTests(unittest.TestCase):
    def test_discovery_mode_caches_stable_reading_keys(self):
        server = Mock()
        server.update_snapshot.return_value = True
        with patch.object(monitor, "companion_server", server), \
                patch.object(monitor, "hostname", "old-name"):
            self.assertTrue(monitor.publish_to_hass_api({"cpu_load": 0, "user_sessions": []}))
        payload = server.update_snapshot.call_args.args[0]
        self.assertEqual([r["key"] for r in payload["readings"]], ["cpu_load", "user_sessions"])
        with patch.object(monitor, "companion_server", server), \
                patch.object(monitor, "hostname", "new-name"):
            monitor.publish_to_hass_api({"cpu_load": 0, "user_sessions": []})
        self.assertEqual(server.update_snapshot.call_args.args[0], payload)

    def test_companion_uses_no_ha_credentials_or_rest_posts(self):
        server = Mock()
        server.update_snapshot.return_value = False
        with patch.object(monitor, "companion_server", server), \
                patch.object(config, "hass_host", "your_hass_host"), \
                patch.object(config, "hass_token", "your_hass_token"), \
                patch.object(monitor.requests, "post") as post, \
                patch.object(monitor.requests, "Session") as session:
            self.assertFalse(monitor.publish_to_hass_api({"cpu_load": 0}))
        post.assert_not_called()
        session.assert_not_called()

    def test_companion_cli_enables_continuous_api_mode(self):
        with patch.object(sys, "argv", ["rpi-mqtt-monitor", "--hass_companion"]), \
                patch.object(config, "use_availability", False):
            args = monitor.parse_arguments()
            self.assertTrue(config.use_availability)
        self.assertTrue(args.hass_companion)
        self.assertTrue(args.hass_api)
        self.assertTrue(args.service)

    def test_external_sensor_readings_are_flattened(self):
        values = {"ext_sensors": [
            ("Room Temp", "ds18b20", "1", 0),
            ("Humidity", "sht21", "2", (20, 0)),
            ("Door Reader", "mfrc522", "3", None),
        ]}
        server = Mock()
        server.update_snapshot.return_value = True
        with patch.object(monitor, "companion_server", server):
            self.assertTrue(monitor.publish_to_hass_api(values))
        readings = server.update_snapshot.call_args.args[0]["readings"]
        self.assertEqual({r["key"]: r["value"] for r in readings}, {
            "ds18b20_status_room_temp": 0, "sht21_temp_status_humidity": 20,
            "sht21_hum_status_humidity": 0, "mfrc522_door_reader": None,
        })


if __name__ == "__main__":
    unittest.main()
