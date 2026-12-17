"""Exercise real discovery, pairing, polling and Home Assistant registries.

Run through run_container_tests.py so this never targets a household instance.
"""
import asyncio
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import secrets
import sys
import time
import unittest
import uuid
import socket
import tempfile
sys.path.insert(0, "/work/src")
from companion_server import CompanionServer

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


def snapshot(value=0):
    return {"version": 1, "readings": [
        {"key": "cpu_load", "value": value, "attributes": {
            "friendly_name": "CPU Load", "unit_of_measurement": "%", "state_class": "measurement"}},
        {"key": "cpu_temp", "value": 42, "attributes": {
            "friendly_name": "CPU Temperature", "unit_of_measurement": "°C",
            "device_class": "temperature", "state_class": "measurement"}},
    ]}


def registered(entry_id, all_platforms=False):
    return [e for e in ws({"type": "config/entity_registry/list"})
            if e.get("config_entry_id") == entry_id and (all_platforms or e["entity_id"].startswith("sensor."))]


def wait_for(get, predicate, description, seconds=40):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        value = get()
        if predicate(value):
            return value
        time.sleep(.3)
    raise AssertionError(f"Timed out: {description}; last result: {value!r}")


def state(client, entity_id):
    response = client.get(URL + "/api/states/" + entity_id, timeout=5)
    return response.json() if response.status_code == 200 else {}


def same_state(actual, expected):
    try:
        return Decimal(actual) == Decimal(expected)
    except (InvalidOperation, TypeError):
        return actual == expected


def wait_state(client, entity_id, expected):
    return wait_for(lambda: state(client, entity_id), lambda v: same_state(v.get("state"), expected),
                    f"{entity_id} -> {expected}")


def post_flow(client, flow, data):
    response = client.post(URL + "/api/config/config_entries/flow/" + flow["flow_id"],
                           json=data, timeout=30)
    response.raise_for_status()
    return response.json()


def add_agent(client, agent, discovery=False):
    if discovery:
        flows = wait_for(lambda: ws({"type": "config_entries/flow/progress"}),
            lambda flows: any(f.get("context", {}).get("unique_id") == agent.device_id for f in flows),
            "real mDNS discovery")
        flow = next(f for f in flows if f.get("context", {}).get("unique_id") == agent.device_id)
        response = client.get(URL + "/api/config/config_entries/flow/" + flow["flow_id"], timeout=10)
        response.raise_for_status()
        flow = response.json()
    else:
        response = client.post(URL + "/api/config/config_entries/flow",
                               json={"handler": "rpi_mqtt_monitor"}, timeout=30)
        response.raise_for_status()
        flow = response.json()
        assert flow["step_id"] == "user", flow
        flow = post_flow(client, flow, {"host": "127.0.0.1", "port": agent.port})
    assert flow["step_id"] == "confirm", flow
    assert not flow["data_schema"], flow  # No token, host ID or pairing code.
    result = post_flow(client, flow, {})
    assert result["type"] == "create_entry", result
    assert result["result"]["state"] == "loaded", result
    return result["result"]["entry_id"]


def remove(client, entry_id):
    response = client.delete(URL + "/api/config/config_entries/entry/" + entry_id, timeout=30)
    assert response.status_code == 200, response.text


class IntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = session()

    def test_direct_controls_updates_sleep_and_rfid(self):
        import threading
        with tempfile.TemporaryDirectory() as directory:
            agent = CompanionServer("Full-feature Monitor", "127.0.0.1", Path(directory) / "pairing.json", port=0)
            actions = []
            names = ["restart", "shutdown", "suspend", "hibernate", "display_on", "display_off",
                     "lock_sessions", "logout_remote_sessions", "logout_all_sessions", "backup"]
            def execute(command):
                actions.append(command)
                if command == "install":
                    agent.set_update({"installed_ver": "1", "new_ver": "2", "in_progress": True, "update_percentage": 40})
            commands = names + ["install", "lock_session", "logout_session"]
            agent.configure({"commands": commands, "buttons": {
                name: {"command": name, "name": name.replace("_", " ").title()}
                for name in names}, "git_update": True, "display_state": True, "sleep_state": True,
                "monitor_update": {"installed_ver": "1", "new_ver": "2"}},
                {name: execute for name in commands})
            agent.update_snapshot(snapshot())
            agent.set_reading("display_state", "ON")
            agent.set_reading("sleep_state", "awake")
            agent.set_reading("apt_updates", 3, {"friendly_name": "APT updates", "state_class": "measurement"})
            agent.set_reading("user_sessions", 1, {"friendly_name": "Logged-in users", "sessions": [{"id": "c42", "user": "tester"}]})
            agent.start(advertise=False)
            entry = None
            try:
                entry = add_agent(self.client, agent)
                entities = wait_for(lambda: registered(entry, True), lambda e: len(e) == 19, "all native feature platforms")
                self.assertEqual(len({e["device_id"] for e in entities}), 1)
                by_key = {e["unique_id"].split(":", 1)[1]: e["entity_id"] for e in entities}
                self.assertTrue(by_key["display_state"].startswith("binary_sensor."))
                wait_state(self.client, by_key["status"], "on")
                wait_state(self.client, by_key["display_state"], "on")
                update_state = wait_state(self.client, by_key["git_update"], "on")
                self.assertEqual(update_state["attributes"]["friendly_name"],
                                 "Full-feature Monitor RPi MQTT Monitor")
                wait_state(self.client, by_key["apt_updates"], "3")
                self.assertEqual(state(self.client, by_key["user_sessions"])["attributes"]["sessions"][0]["id"], "c42")
                for name in names:
                    response = self.client.post(URL + "/api/services/button/press", json={"entity_id": by_key[name]}, timeout=10)
                    self.assertEqual(response.status_code, 200, response.text)
                wait_for(lambda: actions, lambda a: len(a) == len(names), "fake action callbacks")
                self.assertEqual(set(actions), set(names))
                response = self.client.post(URL + "/api/services/rpi_mqtt_monitor/control_session", json={
                    "entry_id": entry, "action": "lock_session", "session_id": "c42"}, timeout=10)
                self.assertEqual(response.status_code, 200, response.text)
                wait_for(lambda: actions, lambda a: "lock_session:c42" in a, "session action")
                response = self.client.post(URL + "/api/services/update/install", json={"entity_id": by_key["update"]}, timeout=10)
                self.assertEqual(response.status_code, 200, response.text)
                wait_for(lambda: state(self.client, by_key["update"]), lambda v: v.get("attributes", {}).get("update_percentage") == 40, "update progress")
                agent.set_update({"installed_ver": "2", "new_ver": "2", "in_progress": False, "update_percentage": None})
                wait_state(self.client, by_key["update"], "off")
                wait_state(self.client, by_key["git_update"], "off")
                # Sleep is delivered and acknowledged during logind's delay window.
                seq = agent.set_reading("sleep_state", "sleeping")
                self.assertTrue(agent.wait_ack(seq, 3), "HA did not acknowledge sleep before suspend")
                wait_state(self.client, by_key["sleep_state"], "sleeping")
                wait_state(self.client, by_key["status"], "off")
                agent.set_reading("sleep_state", "awake")
                wait_state(self.client, by_key["status"], "on")
                # Subscribe to the real HA event bus before generating an RFID scan.
                async def receive_tag():
                    token = json.loads(AUTH_FILE.read_text())["access_token"]
                    async with aiohttp.ClientSession() as client:
                        async with client.ws_connect(URL + "/api/websocket") as socket:
                            await socket.receive_json()
                            await socket.send_json({"type": "auth", "access_token": token})
                            await socket.receive_json()
                            await socket.send_json({"id": 1, "type": "subscribe_events", "event_type": "tag_scanned"})
                            await socket.receive_json()
                            agent.emit("tag", {"tag_id": "AABBCC"})
                            return (await asyncio.wait_for(socket.receive_json(), 10))["event"]["data"]
                event = asyncio.run(receive_tag())
                self.assertEqual(event["tag_id"], "AABBCC")
                self.assertEqual(event["device_id"], entities[0]["device_id"])
                # Disabled controls disappear from the advertised command set and reject calls.
                agent.configure({"commands": [], "buttons": {}, "git_update": False, "display_state": False,
                                 "metric_flags": {"cpu_temp": False}}, {})
                agent.emit("changed", {})
                wait_for(lambda: registered(entry, True), lambda es: not any(e["entity_id"] == by_key["restart"] for e in es), "endpoint-disabled button removed")
                response = self.client.post(URL + "/api/services/button/press", json={"entity_id": by_key["restart"]}, timeout=10)
                self.assertEqual(len(actions), len(names) + 2)
                remaining = registered(entry, True)
                self.assertFalse(any(e["unique_id"].endswith(":cpu_temp") for e in remaining))
                self.assertFalse(any(e["entity_id"].startswith(("button.", "update.")) for e in remaining))
                # Endpoint re-enable creates the same stable identities again.
                agent.configure({"commands": ["restart"], "buttons": {"restart": {"command": "restart", "name": "Restart"}},
                                 "metric_flags": {"cpu_temp": True}}, {"restart": execute})
                agent.emit("changed", {})
                wait_for(lambda: registered(entry, True), lambda es: any(e["unique_id"].endswith(":restart") for e in es), "re-enabled endpoint button")
            finally:
                if entry:
                    remove(self.client, entry)
                agent.close()

    def test_discovery_pairing_registry_rename_and_cleanup(self):
        with tempfile.TemporaryDirectory() as directory:
            agent = CompanionServer("Test Monitor", socket.gethostbyname(socket.gethostname()),
                                    Path(directory) / "pairing.json", port=0)
            agent.update_snapshot(snapshot())
            agent.start()
            entry = None
            try:
                entry = add_agent(self.client, agent, discovery=True)
                entities = wait_for(lambda: registered(entry), lambda e: len(e) == 2, "two sensors")
                self.assertEqual({e["unique_id"] for e in entities},
                                 {agent.device_id + ":cpu_load", agent.device_id + ":cpu_temp"})
                self.assertEqual(len({e["device_id"] for e in entities}), 1)
                self.assertIsNotNone(entities[0]["device_id"])
                load = next(e["entity_id"] for e in entities if e["unique_id"].endswith(":cpu_load"))
                wait_state(self.client, load, "0")
                renamed = "sensor.user_chosen_" + uuid.uuid4().hex[:8]
                ws({"type": "config/entity_registry/update", "entity_id": load,
                    "new_entity_id": renamed, "name": "My CPU"})
                agent.update_snapshot(snapshot(12))
                wait_state(self.client, renamed, "12")
                self.assertEqual(len(registered(entry)), 2)
                # Removal releases pairing and descriptions so the same agent can be added again.
                remove(self.client, entry)
                entry = None
                info = requests.get(f"http://127.0.0.1:{agent.port}/info", timeout=5).json()
                self.assertFalse(info["paired"])
            finally:
                if entry:
                    remove(self.client, entry)
                agent.close()

    def test_manual_address_offline_and_recovery(self):
        with tempfile.TemporaryDirectory() as directory:
            agent = CompanionServer("Routed Monitor", "127.0.0.1", Path(directory) / "pairing.json", port=0)
            agent.update_snapshot(snapshot())
            agent.start(advertise=False)
            entry = None
            try:
                entry = add_agent(self.client, agent)
                entities = wait_for(lambda: registered(entry), lambda e: len(e) == 2, "manual-IP sensors")
                load = next(e["entity_id"] for e in entities if e["unique_id"].endswith(":cpu_load"))
                temp = next(e["entity_id"] for e in entities if e["unique_id"].endswith(":cpu_temp"))
                wait_state(self.client, load, "0")
                # A second HA flow cannot create a duplicate device for the UUID.
                first = self.client.post(URL + "/api/config/config_entries/flow",
                                          json={"handler": "rpi_mqtt_monitor"}, timeout=30).json()
                duplicate = post_flow(self.client, first, {"host": "127.0.0.1", "port": agent.port})
                self.assertEqual(duplicate["reason"], "already_configured")
                # Missing and null readings become unavailable; zero remains a real reading.
                agent.update_snapshot({"version": 1, "readings": [snapshot()["readings"][0]]})
                wait_state(self.client, temp, "unavailable")
                self.assertTrue(same_state(state(self.client, load)["state"], "0"))
                null = snapshot(); null["readings"][0]["value"] = None
                agent.update_snapshot(null)
                wait_state(self.client, load, "unavailable")
                agent.update_snapshot(snapshot(7))
                wait_state(self.client, load, "7")
                # Actual options reload and age-based expiry, followed by a new collection.
                flow = self.client.post(URL + "/api/config/config_entries/options/flow",
                                         json={"handler": entry}, timeout=30).json()
                response = self.client.post(URL + "/api/config/config_entries/options/flow/" + flow["flow_id"],
                                              json={"expire_after": 10}, timeout=30)
                self.assertEqual(response.json()["type"], "create_entry", response.text)
                wait_state(self.client, load, "unavailable")
                # Keep collecting while waiting for the next 15-second HA poll.
                wait_for(lambda: (agent.update_snapshot(snapshot(9)), state(self.client, load))[1],
                         lambda v: same_state(v.get("state"), "9"), "fresh recovery")
                self.assertEqual({e["unique_id"] for e in registered(entry)},
                                 {e["unique_id"] for e in entities})
            finally:
                if entry:
                    remove(self.client, entry)
                agent.close()

    def test_retired_sensor_delete_survives_reload(self):
        with tempfile.TemporaryDirectory() as directory:
            agent = CompanionServer("Cleanup Monitor", "127.0.0.1", Path(directory) / "pairing.json", port=0)
            agent.update_snapshot(snapshot())
            agent.start(advertise=False)
            entry = None
            try:
                entry = add_agent(self.client, agent)
                entities = wait_for(lambda: registered(entry), lambda e: len(e) == 2, "cleanup sensors")
                retired = next(e["entity_id"] for e in entities if e["unique_id"].endswith(":cpu_temp"))
                renamed = "sensor.retired_" + uuid.uuid4().hex[:8]
                ws({"type": "config/entity_registry/update", "entity_id": retired,
                    "new_entity_id": renamed})
                agent.update_snapshot({"version": 1, "readings": [snapshot()["readings"][0]]})
                wait_state(self.client, renamed, "unavailable")
                ws({"type": "config/entity_registry/remove", "entity_id": renamed})
                wait_for(lambda: registered(entry), lambda e: len(e) == 1, "retired entry removed")
                # Give the registry event's storage write time to complete before reload.
                time.sleep(.5)
                response = self.client.post(URL + "/api/config/config_entries/entry/" + entry + "/reload", timeout=30)
                response.raise_for_status()
                remaining = wait_for(lambda: registered(entry), lambda e: len(e) == 1, "cleanup after reload")
                self.assertTrue(remaining[0]["unique_id"].endswith(":cpu_load"))
                self.assertEqual(len(registered(entry)), 1)
            finally:
                if entry:
                    remove(self.client, entry)
                agent.close()

    def test_reconfigure_preserves_identity_and_rejects_another_device(self):
        with tempfile.TemporaryDirectory() as directory:
            agent = CompanionServer("Moved Monitor", "127.0.0.1", Path(directory) / "pairing.json", port=0)
            foreign = CompanionServer("Other Monitor", "127.0.0.1", Path(directory) / "other.json", port=0)
            agent.update_snapshot(snapshot()); agent.start(advertise=False); foreign.start(advertise=False)
            entry = None
            try:
                entry = add_agent(self.client, agent)
                entities = wait_for(lambda: registered(entry), lambda e: len(e) == 2, "move sensors")
                old_port = agent.port
                agent.close()
                agent = CompanionServer("Moved Monitor", "127.0.0.1", Path(directory) / "pairing.json", port=0)
                agent.update_snapshot(snapshot(6)); agent.start(advertise=False)
                self.assertNotEqual(agent.port, old_port)
                response = self.client.post(URL + "/api/config/config_entries/flow", json={
                    "handler": "rpi_mqtt_monitor", "entry_id": entry}, timeout=30)
                response.raise_for_status(); flow = response.json()
                self.assertEqual(flow["step_id"], "reconfigure", flow)
                wrong = post_flow(self.client, flow, {"host": "127.0.0.1", "port": foreign.port})
                self.assertEqual(wrong["errors"].get("base"), "cannot_connect", wrong)
                self.assertFalse(requests.get(f"http://127.0.0.1:{foreign.port}/info", timeout=5).json()["paired"])
                result = post_flow(self.client, flow, {"host": "127.0.0.1", "port": agent.port})
                self.assertEqual(result["type"], "abort", result)
                self.assertEqual(result["reason"], "reconfigure_successful", result)
                load = next(e["entity_id"] for e in entities if e["unique_id"].endswith(":cpu_load"))
                wait_state(self.client, load, "6")
                identity = lambda es: {(e["entity_id"], e["unique_id"], e["device_id"]) for e in es}
                self.assertEqual(identity(registered(entry)), identity(entities))
            finally:
                if entry:
                    remove(self.client, entry)
                agent.close(); foreign.close()


def persistence(verify=False):
    client = session()
    wait_for(lambda: Path("/config/agent/info.json").exists(), bool, "fixture ready")
    info = json.loads(Path("/config/agent/info.json").read_text())
    agent = type("Agent", (), {"device_id": info["id"], "port": info["port"]})()
    if not verify:
        entry = add_agent(client, agent, discovery=True)
        entities = wait_for(lambda: registered(entry), lambda e: len(e) == 3, "persistent sensors")
        retired = next(e["entity_id"] for e in entities if e["unique_id"].endswith(":retired"))
        Path("/config/agent/retired").touch()
        wait_state(client, retired, "unavailable")
        ws({"type": "config/entity_registry/remove", "entity_id": retired})
        entities = wait_for(lambda: registered(entry), lambda e: len(e) == 2, "retired description removed")
        time.sleep(.5)
        for entity in entities:
            wait_state(client, entity["entity_id"], "0" if entity["unique_id"].endswith(":cpu_load") else "42")
        PERSISTENCE_FILE.write_text(json.dumps({"entry": entry, "entities": entities}))
    else:
        saved = json.loads(PERSISTENCE_FILE.read_text())
        entities = wait_for(lambda: registered(saved["entry"]), lambda e: len(e) == 2, "restored sensors")
        fields = lambda values: {(e["entity_id"], e["unique_id"], e["device_id"]) for e in values}
        assert fields(entities) == fields(saved["entities"])
        for entity in entities:
            wait_state(client, entity["entity_id"], "0" if entity["unique_id"].endswith(":cpu_load") else "42")
        remove(client, saved["entry"])
        assert not requests.get("http://127.0.0.1:9648/info", timeout=5).json()["paired"]


if __name__ == "__main__":
    if "--prepare-restart" in sys.argv:
        persistence()
    elif "--verify-restart" in sys.argv:
        persistence(verify=True)
    else:
        unittest.main(verbosity=2)
