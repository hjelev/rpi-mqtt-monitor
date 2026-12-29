"""The service must survive bad messages and failing sensors, and must exit when a
worker thread is gone. Run with: python -m unittest discover tests"""

import importlib.util
import io
import os
import sys
import threading
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import Mock, patch

import paho.mqtt.client as paho

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
config = types.ModuleType("config")
with open(os.path.join(ROOT, "src", "config.py.example")) as f:
    exec(f.read(), config.__dict__)
with patch.dict(sys.modules, {"config": config, "update": types.ModuleType("update")}):
    spec = importlib.util.spec_from_file_location(
        "rpi_cpu2mqtt_reliability", os.path.join(ROOT, "src", "rpi-cpu2mqtt.py"))
    monitor = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(monitor)


class ReliabilityTestCase(unittest.TestCase):
    def setUp(self):
        # never reach a real system command, whatever a test sends
        self.run_command = self.replace(monitor.subprocess, "run", Mock())
        self.replace(monitor.os, "system", Mock())
        self.replace(monitor, "hostname", "host")
        self.stderr = io.StringIO()
        for redirect in (redirect_stderr(self.stderr), redirect_stdout(io.StringIO())):
            redirect.__enter__()
            self.addCleanup(redirect.__exit__, None, None, None)

    def replace(self, target, name, value, **kwargs):
        patcher = patch.object(target, name, value, **kwargs)
        patcher.start()
        self.addCleanup(patcher.stop)
        return value


class CommandMessageTests(ReliabilityTestCase):
    def receive(self, payload):
        # through paho, which re-raises callback exceptions in its network thread
        client = paho.Client()
        client.on_message = monitor.on_message
        message = paho.MQTTMessage(topic=b"homeassistant/update/host/command")
        message.payload = payload
        client._handle_on_message(message)

    def test_payload_that_is_not_utf8_is_ignored(self):
        self.receive(b"\xff")
        self.run_command.assert_not_called()

    def test_failing_command_is_logged(self):
        self.run_command.side_effect = FileNotFoundError("sudo")
        self.receive(b"restart")
        self.run_command.assert_called_once()
        self.assertIn("FileNotFoundError", self.stderr.getvalue())

    def test_valid_command_still_runs(self):
        self.run_command.return_value = Mock(returncode=0)
        self.receive(b"restart")
        self.assertEqual(self.run_command.call_args[0][0], ["sudo", "systemctl", "reboot", "-i"])


class SensorThreadTests(ReliabilityTestCase):
    def setUp(self):
        super().setUp()
        self.stop = self.replace(monitor, "stop_event", threading.Event())
        self.replace(config, "service_sleep_time", 0)

    def cycles(self, service, results):
        """Run gather_and_send_info() with these run_cycle() results, then stop."""
        results = list(results)

        def run_cycle():
            result = results.pop(0)
            if not results:
                self.stop.set()
            if result:
                raise result
        self.replace(monitor, "args", types.SimpleNamespace(service=service), create=True)
        self.replace(monitor, "run_cycle", run_cycle)
        monitor.gather_and_send_info()
        return results

    def test_service_continues_after_a_failed_cycle(self):
        self.assertEqual(self.cycles(True, [ValueError("boom"), None]), [])
        self.assertIn("boom", self.stderr.getvalue())

    def test_one_shot_run_still_fails(self):
        with self.assertRaises(ValueError):
            self.cycles(False, [ValueError("boom")])

    def test_update_thread_continues_after_a_failed_check(self):
        self.replace(config, "update_check_interval", 0)
        check = self.replace(monitor, "check_git_update", Mock(side_effect=[ValueError("boom"), "ok"]))
        publish = self.replace(monitor, "publish_update_status_to_mqtt",
                               Mock(side_effect=lambda *args: self.stop.set()))
        monitor.update_status()
        self.assertEqual(check.call_count, 2)
        publish.assert_called_once_with("ok", None)


class BadEntryTests(ReliabilityTestCase):
    def test_bad_external_sensor_does_not_stop_the_others(self):
        sensors = [[5, "ds18b20", "a", 20.0], ["Attic", "ds18b20", "b", 21.5]]
        self.replace(config, "ext_sensors", sensors)
        real = paho.Client()  # not connected; checks topics like the real one
        real.publish = Mock(wraps=real.publish)
        real._out_messages.clear()
        with patch.object(config, "qos", 0):
            monitor._publish_to_mqtt(Mock(publish=real.publish, _out_messages=[]),
                                     {"ext_sensors": sensors, "data_sent": 5})
        published = {c[0][0]: c[0][1] for c in real.publish.call_args_list}
        base = "rpi-MQTT-monitor/host/"
        self.assertEqual(published[base + "ds18b20_status_Attic"], 21.5)
        self.assertEqual(published[base + "status"], "1")
        self.assertEqual(published[base + "data_sent"], 5)
        self.assertIn("external sensor 5", self.stderr.getvalue())

    def test_disk_entry_without_path_is_skipped(self):
        self.replace(config, "used_space_paths",
                     [{"name": "Broken"}, "text", {"name": "Data", "path": "/"}, {"path": "/"}],
                     create=True)
        self.assertEqual(monitor.extra_disks(), [("data", "/", "Data"), ("disk", "/", "/")])
        self.assertEqual(set(monitor.collect_disk_details()),
                         {"disk_free", "disk_total", "disk_free_data", "disk_total_data",
                          "disk_free_disk", "disk_total_disk"})


class WatchdogTests(ReliabilityTestCase):
    def setUp(self):
        super().setUp()
        self.stop = self.replace(monitor, "stop_event", threading.Event())
        self.alive = Mock(is_alive=Mock(return_value=True))
        self.dead = Mock(is_alive=Mock(return_value=False))

    def wait(self, threads, ticks):
        """Run wait_for_threads(); KeyboardInterrupt ends it after some seconds."""
        self.replace(monitor.time, "sleep", Mock(side_effect=[None] * ticks + [KeyboardInterrupt]))
        monitor.wait_for_threads(threads)

    def test_exits_with_an_error_when_a_thread_died(self):
        with self.assertRaises(SystemExit) as error:
            self.wait([self.alive, self.dead], 1)
        self.assertEqual(error.exception.code, 1)

    def test_keeps_waiting_while_threads_run(self):
        with self.assertRaises(KeyboardInterrupt):
            self.wait([self.alive, self.alive], 3)

    def test_planned_stop_after_an_update_is_not_an_error(self):
        self.stop.set()
        with self.assertRaises(KeyboardInterrupt):
            self.wait([self.dead], 3)


if __name__ == "__main__":
    unittest.main()
