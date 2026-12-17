"""Poll authenticated host snapshots and manage registered sensor devices."""
import asyncio
from datetime import timedelta
import logging
import math
import secrets
import voluptuous as vol

from aiohttp import ClientError, ClientTimeout

from homeassistant.const import Platform
from homeassistant.core import callback
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.components import tag
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_point_in_utc_time, async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import CONF_EXPIRE_AFTER, CONF_HOST_ID, DOMAIN, MAX_READINGS
from .api import AlreadyPaired, CannotConnect, async_pair, base_url
from .migration import async_migrate_mqtt
from .protocol import METADATA_KEYS, validate_snapshot
from .features import validate_features, metric_enabled

PLATFORMS = [Platform.SENSOR, Platform.BUTTON, Platform.BINARY_SENSOR, Platform.UPDATE]
_LOGGER = logging.getLogger(__name__)
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

async def async_setup(hass, config):
    """Register per-session actions using the same paired channel as buttons."""
    async def control_session(call):
        entry = hass.config_entries.async_get_entry(call.data["entry_id"])
        if entry is None or entry.domain != DOMAIN or not hasattr(entry, "runtime_data"):
            raise HomeAssistantError("Monitor is not loaded")
        await entry.runtime_data.async_command(call.data["action"], call.data["session_id"])
    hass.services.async_register(DOMAIN, "control_session", control_session, schema=vol.Schema({
        vol.Required("entry_id"): str,
        vol.Required("action"): vol.In(("lock_session", "logout_session")),
        vol.Required("session_id"): vol.All(str, vol.Match(r"^[A-Za-z0-9_-]{1,64}$")),
    }))
    return True


async def async_setup_entry(hass, entry):
    """Restore sensor descriptions before loading the sensor platform."""
    runtime = MonitorRuntime(hass, entry)
    await runtime.async_load()
    entry.runtime_data = runtime
    try:
        await runtime.async_refresh()
        if not runtime.online and not er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id):
            raise ConfigEntryNotReady("Waiting for the first authenticated monitor snapshot")
        await async_migrate_mqtt(hass, entry, runtime)
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        await runtime.async_close()
        raise
    runtime.start()
    await runtime.async_refresh()
    return True


async def async_unload_entry(hass, entry):
    """Stop expiry callbacks and release the host runtime when unloaded."""
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    runtime = entry.runtime_data
    await runtime.async_close()
    return True


async def async_remove_entry(hass, entry):
    """Release the device pairing and remove stored sensor descriptions."""
    try:
        async with async_get_clientsession(hass).delete(
            base_url(entry.data["host"], entry.data["port"]) + "/pair",
            headers={"Authorization": "Bearer " + entry.data["pairing_key"]},
            timeout=ClientTimeout(total=5),
        ) as response:
            response.raise_for_status()
    except (ClientError, TimeoutError):
        _LOGGER.warning("Could not release pairing for %s while removing it", entry.title)
    await Store(hass, 1, f"{DOMAIN}.{entry.entry_id}", private=True,
                atomic_writes=True).async_remove()


class MonitorRuntime:
    """Keep the latest snapshot and persistent descriptions for one host."""

    def __init__(self, hass, entry):
        self.hass = hass
        self.entry = entry
        self.mqtt_identity = None
        self.descriptions = {}
        self.readings = {}
        self.online = False
        self.sleeping = False
        self.features = {}
        self._event_task = None
        self.closed = False
        self.signal = f"{DOMAIN}_{entry.entry_id}"
        self._lock = asyncio.Lock()
        self._refresh_lock = asyncio.Lock()
        self._cancel_poll = None
        self._cancel_registry = None
        self._registry_keys = {}
        self._cancel_expiry = None
        self._store = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}",
                            private=True, atomic_writes=True)

    async def async_load(self):
        """Restore identities with unavailable values until fresh readings arrive."""
        if stored := await self._store.async_load():
            self.features = validate_features(stored.get("features", {}))
            readings = validate_snapshot(stored)
            self.descriptions = {key: item["attributes"] for key, item in readings.items()}

    @callback
    def start(self):
        """Poll the local companion API."""
        registry = er.async_get(self.hass)
        prefix = self.entry.data[CONF_HOST_ID] + ":"
        for entity in er.async_entries_for_config_entry(registry, self.entry.entry_id):
            if entity.platform == DOMAIN and entity.unique_id.startswith(prefix):
                self._registry_keys[entity.entity_id] = entity.unique_id[len(prefix):]
        self._cancel_registry = self.hass.bus.async_listen(
            er.EVENT_ENTITY_REGISTRY_UPDATED, self._registry_updated)
        self._event_task = self.hass.async_create_background_task(self.async_events(), f"{DOMAIN} events {self.entry.entry_id}")
        self._cancel_poll = async_track_time_interval(
            self.hass, self.async_refresh, timedelta(seconds=15))

    @callback
    def _registry_updated(self, event):
        entity_id = event.data["entity_id"]
        if event.data["action"] == "remove":
            key = self._registry_keys.pop(entity_id, None)
            if key is not None and not self.closed:
                self.hass.async_create_task(self.async_forget(key))
            return
        previous = event.data.get("changes", {}).get("entity_id")
        if previous:
            self._registry_keys.pop(previous, None)
        entity = er.async_get(self.hass).async_get(entity_id)
        prefix = self.entry.data[CONF_HOST_ID] + ":"
        if (entity and entity.config_entry_id == self.entry.entry_id
                and entity.platform == DOMAIN and entity.unique_id.startswith(prefix)):
            self._registry_keys[entity_id] = entity.unique_id[len(prefix):]

    async def async_forget(self, key):
        """Forget a user-deleted, retired reading through HA's storage API."""
        async with self._lock:
            if self.closed or key not in self.descriptions:
                return
            descriptions = {k: value for k, value in self.descriptions.items() if k != key}
            await self._store.async_save({"version": 1, "features": self.features, "readings": [
                {"key": k, "value": None, "attributes": attrs}
                for k, attrs in descriptions.items()]})
            self.descriptions = descriptions
            self.readings.pop(key, None)
            async_dispatcher_send(self.hass, self.signal)

    async def async_refresh(self, now=None):
        """Fetch fresh, authenticated readings without overlapping polls."""
        if self.closed or self._refresh_lock.locked():
            return
        async with self._refresh_lock:
            data = self.entry.data
            session = async_get_clientsession(self.hass)
            url = base_url(data["host"], data["port"]) + "/readings"
            headers = {"Authorization": "Bearer " + data["pairing_key"]}
            try:
                async with session.get(url, headers=headers, timeout=ClientTimeout(total=5), allow_redirects=False) as response:
                    if response.status == 401:
                        await async_pair(session, data["host"], data["port"],
                                         data[CONF_HOST_ID], data["pairing_key"])
                        return
                    response.raise_for_status()
                    payload = await response.json()
                if not isinstance(payload, dict):
                    raise ValueError("Invalid snapshot object")
                if payload.get("device_id") != data[CONF_HOST_ID]:
                    return
                age = payload.get("age_seconds")
                if not isinstance(age, (int, float)) or isinstance(age, bool) or not math.isfinite(age) or age < 0:
                    return
                features = validate_features(payload.get("features", {}))
                # display_state is a native power binary sensor, not a duplicate
                # text sensor. The scalar validator handles only sensor metadata.
                readings = validate_snapshot(payload)
                seconds = self.entry.options.get(CONF_EXPIRE_AFTER, data[CONF_EXPIRE_AFTER])
                if age >= seconds:
                    self._expire(dt_util.utcnow())
                    return
                self.mqtt_identity = payload.get("mqtt_identity")
                await self.async_publish(readings, age, features)
            except (ClientError, TimeoutError, ValueError, AlreadyPaired, CannotConnect):
                return

    async def async_publish(self, readings, age=0, features=None):
        """Apply a validated full snapshot atomically."""
        async with self._lock:
            if self.closed:
                raise ValueError("Host is unloading")
            descriptions = dict(self.descriptions)
            for key, reading in readings.items():
                descriptions[key] = {field: reading["attributes"][field]
                                     for field in METADATA_KEYS if field in reading["attributes"]}
            if len(descriptions) > MAX_READINGS:
                raise ValueError("Host sensor limit exceeded")
            features = self.features if features is None else features
            for group, old_keys in self.features.get("configured_metrics", {}).items():
                if group in features.get("configured_metrics", {}):
                    for key in set(old_keys) - set(features["configured_metrics"][group]):
                        features.setdefault("metric_flags", {})[key] = False
            descriptions = {key: attrs for key, attrs in descriptions.items() if metric_enabled(key, features)}
            readings = {key: value for key, value in readings.items() if metric_enabled(key, features)}
            if descriptions != self.descriptions or features != self.features:
                await self._store.async_save({
                    "version": 1,
                    "features": features,
                    "readings": [{"key": key, "value": None, "attributes": attrs}
                                 for key, attrs in descriptions.items()],
                })
            self.features = features
            self.descriptions = descriptions
            self.readings = readings
            self.sleeping = readings.get("sleep_state", {}).get("value") == "sleeping"
            # A deliberate endpoint config change retires native entities. A failed
            # read or offline host does not. Use HA's registry API, never .storage.
            registry = er.async_get(self.hass)
            prefix = self.entry.data[CONF_HOST_ID] + ":"
            for entity in er.async_entries_for_config_entry(registry, self.entry.entry_id):
                if entity.platform != DOMAIN or not entity.unique_id.startswith(prefix):
                    continue
                key = entity.unique_id[len(prefix):]
                domain = entity.entity_id.split(".", 1)[0]
                remove = False
                if domain == "sensor":
                    remove = not metric_enabled(key, features)
                elif domain == "button":
                    remove = key not in features.get("buttons", {})
                elif domain == "binary_sensor" and key != "status":
                    remove = features.get(key) is False
                elif domain == "update":
                    remove = "install" not in features.get("commands", [])
                if remove:
                    registry.async_remove(entity.entity_id)
            self.online = True
            if self._cancel_expiry:
                self._cancel_expiry()
            seconds = self.entry.options.get(
                CONF_EXPIRE_AFTER, self.entry.data[CONF_EXPIRE_AFTER])
            self._cancel_expiry = async_track_point_in_utc_time(
                self.hass, self._expire, dt_util.utcnow() + timedelta(seconds=seconds-age))
            async_dispatcher_send(self.hass, self.signal)

    @callback
    def _expire(self, now):
        """Mark the host offline without deleting registered entities."""
        self._cancel_expiry = None
        self.online = False
        async_dispatcher_send(self.hass, self.signal)

    async def async_command(self, command, session_id=None):
        """Dispatch an advertised action once; never follow credential redirects."""
        if self.closed or not self.online or command not in self.features.get("commands", []):
            raise HomeAssistantError("Monitor action is unavailable or disabled")
        data = self.entry.data
        payload = {"command": command, "request_id": secrets.token_urlsafe(24)}
        if session_id is not None:
            payload["session_id"] = session_id
        try:
            async with async_get_clientsession(self.hass).post(
                base_url(data["host"], data["port"]) + "/command", json=payload,
                headers={"Authorization": "Bearer " + data["pairing_key"]},
                timeout=ClientTimeout(total=5), allow_redirects=False,
            ) as response:
                if response.status not in (200, 202) or (await response.json()).get("accepted") is not True:
                    raise HomeAssistantError("Monitor rejected the action")
        except (ClientError, TimeoutError, ValueError) as err:
            raise HomeAssistantError("Could not confirm the monitor action; check its state before retrying") from err

    async def async_events(self):
        """Consume non-retained RFID and immediate sleep/update notifications."""
        boot, cursor = "", -1
        data = self.entry.data
        session = async_get_clientsession(self.hass)
        while not self.closed:
            try:
                async with session.get(
                    base_url(data["host"], data["port"]) + "/events",
                    params={"boot": boot, "after": cursor},
                    headers={"Authorization": "Bearer " + data["pairing_key"]},
                    timeout=ClientTimeout(total=25), allow_redirects=False,
                ) as response:
                    response.raise_for_status()
                    payload = await response.json()
                if (not isinstance(payload, dict) or not isinstance(payload.get("boot"), str)
                        or type(payload.get("cursor")) is not int or not isinstance(payload.get("events"), list)):
                    raise ValueError("Invalid event stream")
                for event in payload["events"]:
                    if not isinstance(event, dict) or not isinstance(event.get("data"), dict):
                        raise ValueError("Invalid event")
                    if event.get("type") == "tag":
                        tag_id = event["data"].get("tag_id")
                        if not isinstance(tag_id, str) or not 0 < len(tag_id) <= 255:
                            raise ValueError("Invalid tag")
                        registry = dr.async_get(self.hass)
                        if hasattr(registry, "async_get_device_by_identifier"):
                            device = registry.async_get_device_by_identifier((DOMAIN, data[CONF_HOST_ID]), self.entry.entry_id)
                        else:
                            device = registry.async_get_device(identifiers={(DOMAIN, data[CONF_HOST_ID])})
                        await tag.async_scan_tag(self.hass, tag_id, device.id if device else None)
                    elif event.get("type") == "command_failed":
                        _LOGGER.error("A monitor action failed on %s", self.entry.title)
                if payload["events"]:
                    await self.async_refresh()
                boot, cursor = payload["boot"], payload["cursor"]
            except (ClientError, TimeoutError, ValueError, KeyError, TypeError):
                await asyncio.sleep(5)

    async def async_close(self):
        """Wait for any in-flight write before unloading."""
        self.closed = True
        if self._event_task:
            self._event_task.cancel()
            try:
                await self._event_task
            except asyncio.CancelledError:
                pass
            self._event_task = None
        if self._cancel_registry:
            self._cancel_registry()
            self._cancel_registry = None
        if self._cancel_poll:
            self._cancel_poll()
            self._cancel_poll = None
        async with self._refresh_lock, self._lock:
            self.closed = True
            if self._cancel_expiry:
                self._cancel_expiry()
                self._cancel_expiry = None
