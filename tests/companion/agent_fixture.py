"""An actual advertised monitor for disposable HA integration tests."""
import json
from pathlib import Path
import signal
import socket
import sys
import time

sys.path.insert(0, "/work/src")
from companion_server import CompanionServer

server = CompanionServer(
    "Companion Test Server", socket.gethostbyname(socket.gethostname()),
    "/config/agent/pairing.json", port=9648)
server.start()
payload = {"version": 1, "readings": [
    {"key": "cpu_load", "value": 0,
     "attributes": {"friendly_name": "CPU Load", "unit_of_measurement": "%", "state_class": "measurement"}},
    {"key": "cpu_temp", "value": 42,
     "attributes": {"friendly_name": "CPU Temperature", "unit_of_measurement": "°C",
                    "device_class": "temperature", "state_class": "measurement"}},
]}

def publish():
    current = {"version": 1, "readings": list(payload["readings"])}
    if not Path("/config/agent/retired").exists():
        current["readings"].append({"key": "retired", "value": 1, "attributes": {"friendly_name": "Retired metric"}})
    server.update_snapshot(current)

publish()
Path("/config/agent/info.json").write_text(json.dumps({"id": server.device_id, "port": server.port}))
def close(signum, frame):
    server.close()
    sys.exit(0)
signal.signal(signal.SIGTERM, close)
while True:
    publish()
    time.sleep(1)
