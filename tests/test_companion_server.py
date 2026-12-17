"""Real HTTP tests for device-local automatic pairing."""
import hashlib
import importlib.util
import json
from pathlib import Path
import secrets
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor

import requests

spec = importlib.util.spec_from_file_location(
    "companion_server_tests", Path(__file__).resolve().parents[1] / "src/companion_server.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
CompanionServer = module.CompanionServer
is_pairing_address = module.is_pairing_address


class CompanionServerTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.state_path = Path(self.directory.name) / "pairing.json"
        self.server = CompanionServer("Test Server", "127.0.0.1", self.state_path, port=0)
        self.server.start(advertise=False)
        self.url = "http://127.0.0.1:%d" % self.server.port
        self.key = secrets.token_urlsafe(32)

    def tearDown(self):
        self.server.close()
        self.directory.cleanup()

    def pair(self, key=None):
        return requests.post(self.url + "/pair",
                             json={"id": self.server.device_id, "key": key or self.key}, timeout=5)

    def readings(self, key=None):
        return requests.get(self.url + "/readings",
                            headers={"Authorization": "Bearer " + (key or self.key)}, timeout=5)

    def test_commands_require_pairing_configuration_and_idempotency(self):
        import threading
        called = []
        done = threading.Event()
        def execute(command):
            called.append(command)
            done.set()
        self.server.configure({"commands": ["restart", "lock_session"]},
                              {"restart": execute, "lock_session": execute})
        def command(value, **kwargs):
            return requests.post(self.url + "/command", json=value, timeout=5, **kwargs)
        payload = {"command": "restart", "request_id": "unique_request_123456"}
        self.assertEqual(command(payload).status_code, 401)
        self.pair()
        auth = {"Authorization": "Bearer " + self.key}
        self.assertEqual(command(payload, headers=auth).status_code, 202)
        self.assertTrue(done.wait(2))
        self.assertEqual(command(payload, headers=auth).status_code, 200)
        self.assertEqual(called, ["restart"])
        self.assertEqual(command({**payload, "command": "shutdown"}, headers=auth).status_code, 409)
        self.assertEqual(command({"command": "shutdown", "request_id": "another_request_123"}, headers=auth).status_code, 403)
        self.assertEqual(command({"command": "lock_session", "request_id": "session_request_123", "session_id": "1;reboot"}, headers=auth).status_code, 400)
        done.clear()
        self.assertEqual(command({"command": "lock_session", "request_id": "session_request_123", "session_id": "c42"}, headers=auth).status_code, 202)
        self.assertTrue(done.wait(2))
        self.assertEqual(called[-1], "lock_session:c42")

    def test_event_cursor_skips_history_and_acknowledges_sleep(self):
        self.pair()
        auth = {"Authorization": "Bearer " + self.key}
        self.server.emit("tag", {"tag_id": "old"})
        cursor = requests.get(self.url + "/events", headers=auth, timeout=5).json()
        self.assertEqual(cursor["events"], [])
        sequence = self.server.emit("tag", {"tag_id": "new"})
        result = requests.get(self.url + "/events", params={"boot": cursor["boot"], "after": cursor["cursor"]}, headers=auth, timeout=5).json()
        self.assertEqual([e["data"]["tag_id"] for e in result["events"]], ["new"])
        self.assertFalse(self.server.wait_ack(sequence, timeout=.01))
        self.server.emit("changed", {})
        requests.get(self.url + "/events", params={"boot": result["boot"], "after": result["cursor"]}, headers=auth, timeout=5)
        self.assertTrue(self.server.wait_ack(sequence, timeout=.01))
        self.assertEqual(requests.get(self.url + "/events", timeout=5).status_code, 401)

    def test_async_readings_and_update_progress_survive_probe_replacement(self):
        self.pair()
        self.server.configure({"commands": ["install"]}, {})
        self.server.set_reading("apt_updates", 0, {"friendly_name": "APT updates"})
        self.server.set_update({"installed_ver": "1", "new_ver": "2", "in_progress": True, "update_percentage": 42})
        self.server.update_snapshot({"version": 1, "readings": [{"key": "cpu", "value": 1}]})
        payload = self.readings().json()
        self.assertEqual({r["key"]: r["value"] for r in payload["readings"]}, {"cpu": 1, "apt_updates": 0})
        self.assertEqual(payload["features"]["monitor_update"]["update_percentage"], 42)

    def test_lan_and_tailnet_addresses_are_allowed_but_public_sources_are_not(self):
        for address in ("192.168.1.40", "10.0.0.3", "127.0.0.1", "100.64.0.1", "100.127.255.254"):
            self.assertTrue(is_pairing_address(address), address)
        for address in ("8.8.8.8", "1.1.1.1", "100.63.255.255", "100.128.0.1"):
            self.assertFalse(is_pairing_address(address), address)

    def test_pairing_authentication_and_fresh_readings(self):
        self.assertEqual(requests.get(self.url + "/readings", timeout=5).status_code, 401)
        self.assertEqual(self.pair().status_code, 200)
        self.assertEqual(self.readings().status_code, 503)
        payload = {"version": 1, "readings": [{"key": "cpu_load", "value": 0}]}
        self.assertTrue(self.server.update_snapshot(payload))
        payload["readings"][0]["value"] = 99
        response = self.readings()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["readings"][0]["value"], 0)
        self.assertGreaterEqual(response.json()["age_seconds"], 0)
        self.assertEqual(response.json()["device_id"], self.server.device_id)
        self.assertEqual(self.readings(secrets.token_urlsafe(32)).status_code, 401)

    def test_discover_after_first_value_and_keep_later_missing_values(self):
        self.pair()
        def publish(values):
            self.assertTrue(self.server.update_snapshot({"version": 1, "readings": [
                {"key": key, "value": value} for key, value in values.items()]}))
            return {r["key"]: r["value"] for r in self.readings().json()["readings"]}
        self.assertEqual(publish({"voltage": None, "fan": None, "cpu_load": 0,
                                  "sleeping": False}), {"cpu_load": 0, "sleeping": False})
        self.assertEqual(publish({"voltage": 0.93, "fan": None}), {"voltage": 0.93})
        self.assertEqual(publish({"voltage": None, "fan": None}), {"voltage": None})

    def test_pair_retries_and_a_second_owner(self):
        self.assertEqual(self.pair().status_code, 200)
        self.assertEqual(self.pair().status_code, 200)
        self.assertEqual(self.pair(secrets.token_urlsafe(32)).status_code, 409)

    def test_identity_and_pairing_survive_agent_restart(self):
        self.pair()
        identity = self.server.device_id
        self.server.close()
        self.server = CompanionServer("Renamed Server", "127.0.0.1", self.state_path, port=0)
        self.server.start(advertise=False)
        self.url = "http://127.0.0.1:%d" % self.server.port
        self.assertEqual(self.server.device_id, identity)
        self.assertEqual(self.readings().status_code, 503)
        saved = json.loads(self.state_path.read_text())
        self.assertNotIn(self.key, self.state_path.read_text())
        self.assertEqual(saved["key_hash"], hashlib.sha256(self.key.encode()).hexdigest())
        self.assertEqual(self.state_path.stat().st_mode & 0o777, 0o600)

    def test_unpair_requires_ownership_and_allows_new_pairing(self):
        self.pair()
        self.assertEqual(requests.delete(self.url + "/pair", timeout=5).status_code, 401)
        response = requests.delete(self.url + "/pair",
                                   headers={"Authorization": "Bearer " + self.key}, timeout=5)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.readings().status_code, 401)
        self.assertEqual(self.pair(secrets.token_urlsafe(32)).status_code, 200)

    def test_concurrent_pairing_has_one_owner(self):
        keys = [secrets.token_urlsafe(32), secrets.token_urlsafe(32)]
        with ThreadPoolExecutor(max_workers=2) as executor:
            statuses = list(executor.map(lambda key: self.pair(key).status_code, keys))
        self.assertEqual(sorted(statuses), [200, 409])

    def test_malformed_pairing_and_nonfinite_snapshots(self):
        for payload in ({}, {"id": "wrong", "key": self.key},
                        {"id": self.server.device_id, "key": "short"}):
            self.assertEqual(requests.post(self.url + "/pair", json=payload, timeout=5).status_code, 400)
        self.assertEqual(requests.post(self.url + "/pair", data="x" * 4097, timeout=5).status_code, 400)
        self.assertFalse(self.server.update_snapshot({"version": 1, "readings": [float("nan")]}))


if __name__ == "__main__":
    unittest.main()
