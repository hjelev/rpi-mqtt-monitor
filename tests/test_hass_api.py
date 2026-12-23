"""Home Assistant REST publishing regressions; no live HA instance is required."""
import importlib.machinery
import importlib.util
import io
import json
from pathlib import Path
import sys
import threading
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


class UpdateCommandTests(unittest.TestCase):
    def test_exit_code_reflects_update_result(self):
        for success, code in ((True, 0), (False, 1)):
            with self.subTest(success=success):
                updater = Mock()
                updater.check_git_version_remote.return_value = "2.0.0\n"
                updater.do_update.return_value = success
                with patch.object(monitor, "update", updater), \
                        patch.object(sys, "argv", ["rpi-mqtt-monitor", "--update"]), \
                        redirect_stdout(io.StringIO()), \
                        self.assertRaises(SystemExit) as error:
                    monitor.parse_arguments()
                self.assertEqual(error.exception.code, code)
                updater.do_update.assert_called_once()


if __name__ == "__main__":
    unittest.main()
