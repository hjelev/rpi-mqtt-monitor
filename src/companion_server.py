"""Local companion API with mDNS discovery and automatic per-device pairing."""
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

    def __init__(self, name, address, state_path, port=9648):
        self.name = name
        self.address = address
        self.state_path = Path(state_path)
        self._lock = threading.Lock()
        self._snapshot = None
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
                self.wfile.write(body)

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
                elif self.path == "/readings":
                    if not self.authorized():
                        self.respond(401, {"error": "Pairing required"})
                        return
                    with owner._lock:
                        snapshot = copy.deepcopy(owner._snapshot)
                        age = time.monotonic() - owner._updated if owner._updated is not None else None
                    if snapshot is None:
                        self.respond(503, {"error": "Waiting for readings"})
                    else:
                        snapshot["device_id"] = owner.device_id
                        snapshot["age_seconds"] = age
                        self.respond(200, snapshot)
                else:
                    self.respond(404, {"error": "Unknown endpoint"})

            def do_POST(self):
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
