"""Local companion API with mDNS discovery and automatic per-device pairing."""
from collections import deque, OrderedDict
from urllib.parse import urlparse, parse_qs
import copy
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import tempfile
import threading
import time
import uuid

SERVICE_TYPE = "_rpimonitor._tcp.local."
MAX_PAIR_BODY = 4096


def is_pairing_address(address):
    """Allow LAN/loopback and Tailscale's non-public shared-address range."""
    parsed = ipaddress.ip_address(address)
    return parsed.is_private or parsed in ipaddress.ip_network("100.64.0.0/10")


class CompanionServer:
    """Advertise one monitor and serve snapshots to its paired HA instance."""

    def __init__(self, name, address, state_path, port=9648, mqtt_identity=None):
        self.mqtt_identity = copy.deepcopy(mqtt_identity)
        self.name = name
        self.address = address
        self.state_path = Path(state_path)
        self._lock = threading.Lock()
        self._snapshot = None
        self._extras = {}
        self._features = {}
        self._commands = {}
        self._command_lock = threading.Lock()
        self._requests = OrderedDict()
        self._events = deque(maxlen=256)
        self._sequence = 0
        self._acknowledged = 0
        self._boot = str(uuid.uuid4())
        self._condition = threading.Condition(self._lock)
        self._supported_keys = set()
        self._updated = None
        self._zc = None
        self._info = None
        self._thread = None
        self._http = None
        if self.state_path.exists():
            self._state = json.loads(self.state_path.read_text())
            uuid.UUID(self._state["id"])
        else:
            self._state = {"id": str(uuid.uuid4()), "key_hash": None}
            self._save()
        self.device_id = self._state["id"]
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def setup(self):
                super().setup()
                self.connection.settimeout(5)

            def log_message(self, *args):
                # HTTP paths, credentials and snapshot contents stay out of logs.
                pass

            def respond(self, status, payload):
                body = json.dumps(payload, allow_nan=False).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # A long-poll consumer may unload or change address.

            def authorized(self):
                header = self.headers.get("Authorization", "")
                if not header.startswith("Bearer "):
                    return False
                digest = hashlib.sha256(header[7:].encode()).hexdigest()
                with owner._lock:
                    expected = owner._state.get("key_hash")
                return expected is not None and hmac.compare_digest(expected, digest)

            def do_GET(self):
                if self.path == "/info":
                    with owner._lock:
                        paired = owner._state.get("key_hash") is not None
                    self.respond(200, {"id": owner.device_id, "name": owner.name,
                                       "protocol": 1, "paired": paired})
                elif urlparse(self.path).path == "/events":
                    if not self.authorized():
                        self.respond(401, {"error": "Pairing required"})
                        return
                    try:
                        query = parse_qs(urlparse(self.path).query)
                        after = int(query.get("after", ["-1"])[0])
                        boot = query.get("boot", [""])[0]
                    except ValueError:
                        self.respond(400, {"error": "Invalid event cursor"})
                        return
                    with owner._condition:
                        if boot != owner._boot or after < 0 or after > owner._sequence:
                            events = []
                        else:
                            owner._acknowledged = max(owner._acknowledged, after)
                            owner._condition.notify_all()
                            owner._condition.wait_for(lambda: owner._sequence > after, timeout=20)
                            events = [e for e in owner._events if e["sequence"] > after]
                        result = {"boot": owner._boot, "cursor": owner._sequence, "events": events}
                    self.respond(200, result)
                elif self.path == "/readings":
                    if not self.authorized():
                        self.respond(401, {"error": "Pairing required"})
                        return
                    with owner._lock:
                        snapshot = copy.deepcopy(owner._snapshot)
                        if snapshot is not None:
                            snapshot["readings"] = [r for r in snapshot["readings"] if r["key"] not in owner._extras]
                            snapshot["readings"].extend(copy.deepcopy(list(owner._extras.values())))
                            snapshot["features"] = copy.deepcopy(owner._features)
                        age = time.monotonic() - owner._updated if owner._updated is not None else None
                    if snapshot is None:
                        self.respond(503, {"error": "Waiting for readings"})
                    else:
                        if owner.mqtt_identity is not None:
                            snapshot["mqtt_identity"] = copy.deepcopy(owner.mqtt_identity)
                        snapshot["device_id"] = owner.device_id
                        snapshot["age_seconds"] = age
                        self.respond(200, snapshot)
                else:
                    self.respond(404, {"error": "Unknown endpoint"})

            def do_POST(self):
                if self.path == "/command":
                    if not self.authorized():
                        self.respond(401, {"error": "Pairing required"})
                        return
                    try:
                        length = int(self.headers.get("Content-Length", "0"))
                        if not 0 < length <= MAX_PAIR_BODY or self.headers.get("Transfer-Encoding"):
                            raise ValueError()
                        payload = json.loads(self.rfile.read(length))
                        command = payload["command"]
                        request_id = payload["request_id"]
                        if not isinstance(command, str) or not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", request_id):
                            raise ValueError()
                        parameter = None
                        if command in ("lock_session", "logout_session"):
                            parameter = payload.get("session_id")
                            if not isinstance(parameter, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", parameter):
                                raise ValueError()
                    except (KeyError, TypeError, ValueError, UnicodeError):
                        self.respond(400, {"error": "Invalid command request"})
                        return
                    with owner._command_lock:
                        previous = owner._requests.get(request_id)
                        signature = (command, parameter)
                        if previous is not None:
                            self.respond(200 if previous == signature else 409, {"accepted": previous == signature})
                            return
                        handler = owner._commands.get(command)
                        if handler is None:
                            self.respond(403, {"error": "Command is disabled"})
                            return
                        # Record before dispatch: retrying a timed-out power or update
                        # request must never execute the action a second time.
                        owner._requests[request_id] = signature
                        while len(owner._requests) > 256:
                            owner._requests.popitem(last=False)
                        def run():
                            try:
                                handler(command if parameter is None else command + ":" + parameter)
                            except Exception:
                                owner.emit("command_failed", {"request_id": request_id, "command": command})
                        threading.Thread(target=run, daemon=True).start()
                    self.respond(202, {"accepted": True})
                    return
                if self.path != "/pair":
                    self.respond(404, {"error": "Unknown endpoint"})
                    return
                if not is_pairing_address(self.client_address[0]):
                    self.respond(403, {"error": "Pair on the local network"})
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= MAX_PAIR_BODY or self.headers.get("Transfer-Encoding"):
                        raise ValueError()
                    payload = json.loads(self.rfile.read(length))
                    key = payload["key"]
                    if payload["id"] != owner.device_id or not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43,128}", key):
                        raise ValueError()
                except (KeyError, TypeError, ValueError, UnicodeError):
                    self.respond(400, {"error": "Invalid pairing request"})
                    return
                digest = hashlib.sha256(key.encode()).hexdigest()
                with owner._lock:
                    existing = owner._state.get("key_hash")
                    if existing is not None and existing != digest:
                        self.respond(409, {"error": "Already paired"})
                        return
                    owner._state["key_hash"] = digest
                    owner._save()
                self.respond(200, {"id": owner.device_id, "paired": True})

            def do_DELETE(self):
                if self.path != "/pair":
                    self.respond(404, {"error": "Unknown endpoint"})
                    return
                if not self.authorized():
                    self.respond(401, {"error": "Pairing required"})
                    return
                with owner._lock:
                    owner._state["key_hash"] = None
                    owner._save()
                self.respond(200, {"paired": False})

        self._handler = Handler
        self.port = port

    def _save(self):
        """Atomically persist the device ID and pairing-key hash."""
        self.state_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", dir=self.state_path.parent, delete=False) as stream:
                temporary = Path(stream.name)
                json.dump(self._state, stream)
            os.chmod(temporary, 0o600)
            os.replace(temporary, self.state_path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def start(self, advertise=True):
        """Start the local API and advertise its permanent identity."""
        self._http = ThreadingHTTPServer(("0.0.0.0", self.port), self._handler)
        self.port = self._http.server_port
        self._thread = threading.Thread(target=self._http.serve_forever, daemon=True)
        self._thread.start()
        if advertise:
            from zeroconf import IPVersion, ServiceInfo, Zeroconf
            self._zc = Zeroconf(interfaces=[self.address], ip_version=IPVersion.V4Only)
            self._info = ServiceInfo(
                SERVICE_TYPE, self.device_id + "." + SERVICE_TYPE,
                addresses=[socket.inet_aton(self.address)], port=self.port,
                properties={"id": self.device_id, "name": self.name, "protocol": "1"},
                server="rpimonitor-" + self.device_id + ".local.",
            )
            try:
                self._zc.register_service(self._info)
            except Exception:
                self.close()
                raise

    def update_snapshot(self, payload):
        """Replace the complete snapshot without retaining caller-owned objects."""
        try:
            snapshot = json.loads(json.dumps(payload, allow_nan=False))
        except (TypeError, ValueError):
            return False
        if not isinstance(snapshot, dict) or not isinstance(snapshot.get("readings"), list):
            return False
        if any(not isinstance(item, dict) or not isinstance(item.get("key"), str)
               for item in snapshot["readings"]):
            return False
        with self._lock:
            # Discover each metric after its first real value. Never confuse an
            # unsupported capability with a supported sensor's transient failure.
            self._supported_keys.update(item["key"] for item in snapshot["readings"]
                                        if item.get("value") is not None)
            snapshot["readings"] = [item for item in snapshot["readings"]
                                    if item["key"] in self._supported_keys]
            self._snapshot = snapshot
            self._updated = time.monotonic()
        return True

    def configure(self, features, commands):
        """Expose only explicitly enabled controls and their registered metadata."""
        with self._lock:
            self._features = copy.deepcopy(features)
        with self._command_lock:
            self._commands = dict(commands)

    def set_reading(self, key, value, attributes=None):
        """Update asynchronous readings without losing the normal probe snapshot."""
        with self._lock:
            self._extras[key] = {"key": key, "value": value, "attributes": attributes or {}}
        return self.emit("changed", {})

    def set_update(self, value):
        with self._lock:
            self._features["monitor_update"] = copy.deepcopy(value)
        return self.emit("changed", {})

    def emit(self, event_type, data):
        """Bounded, non-retained event stream; a new consumer skips old events."""
        with self._condition:
            self._sequence += 1
            sequence = self._sequence
            self._events.append({"sequence": sequence, "type": event_type, "data": copy.deepcopy(data)})
            self._condition.notify_all()
            return sequence

    def wait_ack(self, sequence, timeout=3):
        with self._condition:
            return self._condition.wait_for(lambda: self._acknowledged >= sequence, timeout=timeout)

    def close(self):
        """Stop advertisements and request threads."""
        if self._zc is not None:
            if self._info is not None:
                self._zc.unregister_service(self._info)
            self._zc.close()
            self._zc = None
        if self._http is not None:
            self._http.shutdown()
            self._http.server_close()
            self._http = None
