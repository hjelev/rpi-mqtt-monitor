"""Poll authenticated host snapshots and manage registered sensor devices."""
import asyncio
from datetime import timedelta
import logging
import math

from aiohttp import ClientError, ClientTimeout

from homeassistant.const import Platform
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_point_in_utc_time, async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import CONF_EXPIRE_AFTER, CONF_HOST_ID, DOMAIN, MAX_READINGS
from .api import AlreadyPaired, CannotConnect, async_pair, base_url
from .protocol import METADATA_KEYS, validate_snapshot

PLATFORMS = [Platform.SENSOR]
_LOGGER = logging.getLogger(__name__)

async def async_setup_entry(hass, entry):
    """Restore sensor descriptions before loading the sensor platform."""
    runtime = MonitorRuntime(hass, entry)
    await runtime.async_load()
    entry.runtime_data = runtime
    try:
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
        self.descriptions = {}
        self.readings = {}
        self.online = False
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
            await self._store.async_save({"version": 1, "readings": [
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
                async with session.get(url, headers=headers, timeout=ClientTimeout(total=5)) as response:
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
                readings = validate_snapshot(payload)
                seconds = self.entry.options.get(CONF_EXPIRE_AFTER, data[CONF_EXPIRE_AFTER])
                if age >= seconds:
                    self._expire(dt_util.utcnow())
                    return
                await self.async_publish(readings, age)
            except (ClientError, TimeoutError, ValueError, AlreadyPaired, CannotConnect):
                return

    async def async_publish(self, readings, age=0):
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
            if descriptions != self.descriptions:
                await self._store.async_save({
                    "version": 1,
                    "readings": [{"key": key, "value": None, "attributes": attrs}
                                 for key, attrs in descriptions.items()],
                })
            self.descriptions = descriptions
            self.readings = readings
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

    async def async_close(self):
        """Wait for any in-flight write before unloading."""
        self.closed = True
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
