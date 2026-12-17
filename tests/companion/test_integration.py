"""Exercise the real HA config flow, HTTP endpoint, registries and sender.

Run through run_container_tests.py so this never targets a household instance.
"""
import asyncio
import copy
import importlib.util
import json
from pathlib import Path
import secrets
import sys
import time
import types
import unittest
import uuid
from unittest.mock import patch

import aiohttp
import requests

URL = "http://127.0.0.1:8123"
AUTH_FILE = Path("/config/test-auth.json")
PERSISTENCE_FILE = Path("/config/test-persistence.json")


def wait_ready():
    for attempt in range(90):
        try:
            if requests.get(URL + "/api/onboarding", timeout=2).status_code in (200, 401, 404):
                return
        except requests.RequestException:
            pass
        time.sleep(1)
    raise AssertionError("Test Home Assistant did not start")


def session():
    wait_ready()
    if not AUTH_FILE.exists():
        response = requests.post(URL + "/api/onboarding/users", json={
            "client_id": URL + "/", "name": "Companion Test",
            "username": "companion_test", "password": secrets.token_urlsafe(32), "language": "en",
        }, timeout=30)
        response.raise_for_status()
        response = requests.post(URL + "/auth/token", data={
            "grant_type": "authorization_code", "code": response.json()["auth_code"],
            "client_id": URL + "/",
        }, timeout=10)
        response.raise_for_status()
        AUTH_FILE.write_text(json.dumps(response.json()))
        AUTH_FILE.chmod(0o600)
    client = requests.Session()
    client.headers["Authorization"] = "Bearer " + json.loads(AUTH_FILE.read_text())["access_token"]
    return client


async def _ws(command):
    token = json.loads(AUTH_FILE.read_text())["access_token"]
    async with aiohttp.ClientSession() as client:
        async with client.ws_connect(URL + "/api/websocket") as socket:
            await socket.receive_json()
            await socket.send_json({"type": "auth", "access_token": token})
            assert (await socket.receive_json())["type"] == "auth_ok"
            await socket.send_json({"id": 1, **command})
            response = await socket.receive_json()
            assert response["success"], response
            return response["result"]


def ws(command):
    return asyncio.run(_ws(command))


def create_host(client, host_id=None, timeout=300):
    host_id = host_id or "test-" + uuid.uuid4().hex[:12]
    response = client.post(URL + "/api/config/config_entries/flow",
                           json={"handler": "rpi_mqtt_monitor"}, timeout=30)
    response.raise_for_status()
    flow = response.json()
    assert flow["type"] == "form", flow
    response = client.post(URL + "/api/config/config_entries/flow/" + flow["flow_id"], json={
        "host_id": host_id, "name": "Test Pi " + host_id, "expire_after": timeout,
    }, timeout=30)
    response.raise_for_status()
    result = response.json()
    assert result["type"] == "create_entry", result
    assert result["result"]["state"] == "loaded", result
    return host_id, result["result"]["entry_id"]


def snapshot(value=0, key="cpu_load"):
    return {"version": 1, "readings": [{
        "key": key, "value": value,
        "attributes": {"friendly_name": "CPU Load", "unit_of_measurement": "%",
                       "state_class": "measurement"},
    }]}


def registered(entry_id):
    return [entity for entity in ws({"type": "config/entity_registry/list"})
            if entity.get("config_entry_id") == entry_id]


def wait_entities(entry_id, count):
    for attempt in range(50):
        entities = registered(entry_id)
        if len(entities) == count:
            return entities
        time.sleep(0.1)
    raise AssertionError("Registered entity count did not reach %d: %r" % (count, entities))


def wait_state(client, entity_id, expected):
    for attempt in range(60):
        response = client.get(URL + "/api/states/" + entity_id, timeout=5)
        if response.status_code == 200 and response.json()["state"] == expected:
            return response.json()
        time.sleep(0.2)
    raise AssertionError("Expected %s for %s, received %s" % (expected, entity_id, response.text))


class IntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = session()

    def setUp(self):
        self.host_id, self.entry_id = create_host(self.client)
        self.endpoint = URL + "/api/rpi_mqtt_monitor/" + self.host_id

    def tearDown(self):
        response = self.client.delete(
            URL + "/api/config/config_entries/entry/" + self.entry_id, timeout=30)
        self.assertEqual(response.status_code, 200, response.text)

    def publish(self, payload):
        response = self.client.post(self.endpoint, json=payload, timeout=10)
        self.assertEqual(response.status_code, 200, response.text)
        return response

    def test_registered_identity_device_group_and_user_rename(self):
        payload = snapshot()
        payload["readings"].append({
            "key": "cpu_temp", "value": 42,
            "attributes": {"friendly_name": "CPU Temperature", "device_class": "temperature",
                           "unit_of_measurement": "°C", "state_class": "measurement"},
        })
        self.publish(payload)
        entities = wait_entities(self.entry_id, 2)
        self.assertEqual({e["unique_id"] for e in entities},
                         {self.host_id + ":cpu_load", self.host_id + ":cpu_temp"})
        self.assertEqual(len({e["device_id"] for e in entities}), 1)
        device_id = entities[0]["device_id"]
        device = next(d for d in ws({"type": "config/device_registry/list"})
                      if d["id"] == device_id)
        self.assertIn(["rpi_mqtt_monitor", self.host_id], device["identifiers"])
        load = next(e for e in entities if e["unique_id"].endswith(":cpu_load"))
        renamed_id = "sensor.user_named_" + uuid.uuid4().hex[:8]
        ws({"type": "config/entity_registry/update",
            "entity_id": load["entity_id"], "new_entity_id": renamed_id})
        self.publish(payload)
        wait_state(self.client, renamed_id, "0.0")
        self.assertEqual(len(registered(self.entry_id)), 2)

    def test_zero_false_unavailable_and_full_snapshot_omissions(self):
        self.publish({"version": 1, "readings": [
            snapshot()["readings"][0],
            {"key": "flag", "value": False, "attributes": {"friendly_name": "Flag"}},
        ]})
        entities = wait_entities(self.entry_id, 2)
        load = next(e["entity_id"] for e in entities if e["unique_id"].endswith(":cpu_load"))
        flag = next(e["entity_id"] for e in entities if e["unique_id"].endswith(":flag"))
        wait_state(self.client, load, "0.0")
        wait_state(self.client, flag, "False")
        self.publish(snapshot(None))
        wait_state(self.client, load, "unavailable")
        wait_state(self.client, flag, "unavailable")

    def test_authentication_and_unknown_hosts(self):
        response = requests.post(self.endpoint, json=snapshot(), timeout=10)
        self.assertEqual(response.status_code, 401)
        response = requests.post(self.endpoint, json=snapshot(),
                                 headers={"Authorization": "Bearer invalid"}, timeout=10)
        self.assertEqual(response.status_code, 401)
        response = self.client.post(URL + "/api/rpi_mqtt_monitor/unknown",
                                    json=snapshot(), timeout=10)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(registered(self.entry_id), [])

    def test_invalid_batch_is_atomic_and_duplicate_keys_are_rejected(self):
        self.publish(snapshot(7))
        entity = wait_entities(self.entry_id, 1)[0]["entity_id"]
        bad = snapshot(99)
        bad["readings"].append({"key": "../invalid", "value": 0})
        self.assertEqual(self.client.post(self.endpoint, json=bad, timeout=10).status_code, 400)
        wait_state(self.client, entity, "7.0")
        bad = snapshot(99)
        bad["readings"].append(copy.deepcopy(bad["readings"][0]))
        self.assertEqual(self.client.post(self.endpoint, json=bad, timeout=10).status_code, 400)
        wait_state(self.client, entity, "7.0")

    def test_payload_limits_and_malformed_json(self):
        self.assertEqual(self.client.post(
            self.endpoint, data=b"not-json", timeout=10).status_code, 400)
        self.assertEqual(self.client.post(
            self.endpoint, data=b" " * (1024 * 1024 + 1), timeout=10).status_code, 413)
        bad = {"version": 1, "readings": [
            {"key": "key_" + str(i), "value": 0} for i in range(513)]}
        self.assertEqual(self.client.post(self.endpoint, json=bad, timeout=10).status_code, 400)
        self.assertEqual(registered(self.entry_id), [])

    def test_dynamic_sensors_and_metadata_updates(self):
        self.publish(snapshot())
        first = wait_entities(self.entry_id, 1)[0]
        payload = snapshot()
        payload["readings"].append({"key": "new_sensor", "value": "ready",
                                    "attributes": {"friendly_name": "New Sensor"}})
        self.publish(payload)
        entities = wait_entities(self.entry_id, 2)
        self.assertIn(first["id"], {e["id"] for e in entities})
        payload["readings"][0]["attributes"]["icon"] = "mdi:gauge"
        self.publish(payload)
        state = wait_state(self.client, first["entity_id"], "0.0")
        self.assertEqual(state["attributes"]["icon"], "mdi:gauge")

    def test_duplicate_host_flow_aborts(self):
        response = self.client.post(URL + "/api/config/config_entries/flow",
                                    json={"handler": "rpi_mqtt_monitor"}, timeout=30)
        flow = response.json()["flow_id"]
        response = self.client.post(URL + "/api/config/config_entries/flow/" + flow, json={
            "host_id": self.host_id, "name": "Duplicate", "expire_after": 300,
        }, timeout=30)
        self.assertEqual(response.json()["type"], "abort")
        self.assertEqual(response.json()["reason"], "already_configured")

    def test_options_reload_and_offline_recovery(self):
        self.publish(snapshot())
        entity = wait_entities(self.entry_id, 1)[0]
        response = self.client.post(URL + "/api/config/config_entries/options/flow",
                                    json={"handler": self.entry_id}, timeout=30)
        flow = response.json()["flow_id"]
        response = self.client.post(URL + "/api/config/config_entries/options/flow/" + flow,
                                    json={"expire_after": 10}, timeout=30)
        self.assertEqual(response.json()["type"], "create_entry", response.text)
        for attempt in range(60):
            response = self.client.post(self.endpoint, json=snapshot(), timeout=10)
            if response.status_code == 200:
                break
            time.sleep(0.1)
        self.assertEqual(response.status_code, 200, response.text)
        wait_state(self.client, entity["entity_id"], "0.0")
        time.sleep(10.5)
        wait_state(self.client, entity["entity_id"], "unavailable")
        self.publish(snapshot(5))
        wait_state(self.client, entity["entity_id"], "5.0")
        self.assertEqual(wait_entities(self.entry_id, 1)[0]["id"], entity["id"])

    def test_real_monitor_sender_creates_registered_sensors(self):
        sys.path.insert(0, "/work/tests")
        from test_hass_api import monitor, config
        token = json.loads(AUTH_FILE.read_text())["access_token"]
        with patch.object(config, "hass_companion_id", self.host_id), \
                patch.object(config, "hass_host", URL), \
                patch.object(config, "hass_token", token), \
                patch.object(monitor, "hostname", "original-sender-name"):
            self.assertTrue(monitor.publish_to_hass_api({"cpu_load": 0}))
        entity = wait_entities(self.entry_id, 1)[0]
        wait_state(self.client, entity["entity_id"], "0.0")
        with patch.object(config, "hass_companion_id", self.host_id), \
                patch.object(config, "hass_host", URL), \
                patch.object(config, "hass_token", token), \
                patch.object(monitor, "hostname", "new-sender-name"):
            self.assertTrue(monitor.publish_to_hass_api({"cpu_load": 5}))
        wait_state(self.client, entity["entity_id"], "5.0")
        self.assertEqual(wait_entities(self.entry_id, 1)[0]["id"], entity["id"])

    def test_dates_and_timezone_aware_timestamps(self):
        self.publish({"version": 1, "readings": [
            {"key": "last_boot", "value": "2026-12-17T12:00:00+00:00",
             "attributes": {"friendly_name": "Last Boot", "device_class": "timestamp"}},
            {"key": "sample_date", "value": "2026-12-17",
             "attributes": {"friendly_name": "Sample Date", "device_class": "date"}},
        ]})
        entities = wait_entities(self.entry_id, 2)
        for item in entities:
            expected = "2026-12-17" if item["unique_id"].endswith(":sample_date") else "2026-12-17T12:00:00+00:00"
            wait_state(self.client, item["entity_id"], expected)

    def test_concurrent_snapshots_keep_a_single_consistent_device(self):
        from concurrent.futures import ThreadPoolExecutor
        header = dict(self.client.headers)
        def publish(value):
            payload = {"version": 1, "readings": [
                {"key": "first", "value": value},
                {"key": "second", "value": value},
            ]}
            response = requests.post(self.endpoint, json=payload, headers=header, timeout=15)
            self.assertEqual(response.status_code, 200, response.text)
        with ThreadPoolExecutor(max_workers=4) as executor:
            list(executor.map(publish, range(8)))
        entities = wait_entities(self.entry_id, 2)
        self.assertEqual(len({e["device_id"] for e in entities}), 1)
        values = [self.client.get(URL + "/api/states/" + e["entity_id"], timeout=5).json()["state"]
                  for e in entities]
        self.assertEqual(values[0], values[1])

    def test_real_sender_full_sensor_snapshot(self):
        sys.path.insert(0, "/work/tests")
        sys.path.insert(0, "/work")
        from test_hass_api import monitor, config
        from custom_components.rpi_mqtt_monitor.protocol import validate_snapshot
        values = {
            "cpu_load": 0, "cpu_temp": 0, "used_space": 0, "voltage": 5,
            "sys_clock_speed": 0, "swap": 0, "memory": 0,
            "uptime": "2026-12-17T12:00:00+00:00", "uptime_seconds": 0,
            "wifi_signal": 0, "wifi_signal_dbm": -50, "rpi5_fan_speed": 0,
            "local_ipv4": "127.0.0.1", "local_ipv6": "::1",
            "external_ipv4": "192.0.2.1", "external_ipv6": "2001:db8::1",
            "rpi_power_status": "OK", "display_state": "OFF", "user_sessions": [],
            "drive_temps": {"system": 0},
            "ssd_health": {"system": {"health": "PASSED", "wear": 0,
                                      "power_on_hours": 0, "data_written": 0}},
            "used_space_paths": {"backup": 0},
            "disk_details": {"disk_free": 0, "disk_total": 100},
            "iperf3": {"lan": 0}, "data_sent": 0, "data_received": 0,
            "intel_gpu_render": 0, "intel_gpu_video": 0,
            "intel_gpu_freq": 0, "intel_gpu_power": 0,
            "nvidia_gpu_util": 0, "nvidia_gpu_mem": 0, "nvidia_gpu_freq": 0,
            "nvidia_gpu_power": 0, "nvidia_gpu_temp": 0,
            "amd_gpu_util": 0, "amd_gpu_mem": 0, "amd_gpu_freq": 0,
            "amd_gpu_power": 0, "amd_gpu_temp": 0,
            "ext_sensors": [("Room", "ds18b20", "1", 0),
                            ("Humidity", "sht21", "2", (20, 0)),
                            ("Reader", "mfrc522", "3", None)],
        }
        payloads = []
        token = json.loads(AUTH_FILE.read_text())["access_token"]
        real_post = monitor._post_to_home_assistant
        def checked_post(path, payload, description, session=None):
            for reading in payload["readings"]:
                try:
                    validate_snapshot({"version": 1, "readings": [reading]})
                except ValueError as err:
                    raise AssertionError(f"{reading['key']}: {reading['attributes']}: {err}") from err
            payloads.append(payload)
            return real_post(path, payload, description, session)
        with patch.object(config, "hass_companion_id", self.host_id), \
                patch.object(config, "hass_host", URL), \
                patch.object(config, "hass_token", token), \
                patch.object(monitor, "build_device_info", return_value={}), \
                patch.object(monitor, "_post_to_home_assistant", side_effect=checked_post):
            self.assertTrue(monitor.publish_to_hass_api(values))
        self.assertEqual(len(payloads), 1)
        entities = wait_entities(self.entry_id, len(payloads[0]["readings"]))
        self.assertEqual(len({e["device_id"] for e in entities}), 1)
        for entity in entities:
            response = self.client.get(URL + "/api/states/" + entity["entity_id"], timeout=5)
            self.assertEqual(response.status_code, 200)
            self.assertNotEqual(response.json()["state"], "unknown", entity["entity_id"])


def prepare_restart():
    client = session()
    host_id, entry_id = create_host(client, timeout=300)
    response = client.post(URL + "/api/rpi_mqtt_monitor/" + host_id, json=snapshot(12), timeout=10)
    response.raise_for_status()
    entity = wait_entities(entry_id, 1)[0]
    wait_state(client, entity["entity_id"], "12.0")
    PERSISTENCE_FILE.write_text(json.dumps({"host_id": host_id, "entry_id": entry_id, "entity": entity}))
    print("Prepared restart with a registered device and entity")


def verify_restart():
    client = session()
    saved = json.loads(PERSISTENCE_FILE.read_text())
    entities = wait_entities(saved["entry_id"], 1)
    assert entities[0]["id"] == saved["entity"]["id"]
    assert entities[0]["unique_id"] == saved["entity"]["unique_id"]
    assert entities[0]["device_id"] == saved["entity"]["device_id"]
    wait_state(client, entities[0]["entity_id"], "unavailable")
    response = client.post(URL + "/api/rpi_mqtt_monitor/" + saved["host_id"],
                           json=snapshot(8), timeout=10)
    response.raise_for_status()
    wait_state(client, entities[0]["entity_id"], "8.0")
    response = client.delete(URL + "/api/config/config_entries/entry/" + saved["entry_id"], timeout=30)
    response.raise_for_status()
    assert client.post(URL + "/api/rpi_mqtt_monitor/" + saved["host_id"],
                       json=snapshot(), timeout=10).status_code == 404
    assert not registered(saved["entry_id"])
    assert not Path("/config/.storage/rpi_mqtt_monitor." + saved["entry_id"]).exists()
    print("PASS real restart recovery, stable registries, removal and storage cleanup")


if __name__ == "__main__":
    if "--prepare-restart" in sys.argv:
        prepare_restart()
    elif "--verify-restart" in sys.argv:
        verify_restart()
    else:
        unittest.main(verbosity=2)
