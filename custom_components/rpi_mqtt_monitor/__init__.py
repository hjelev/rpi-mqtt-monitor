"""Receive authenticated host snapshots and manage registered sensor devices."""
import asyncio
from datetime import timedelta
import json

from homeassistant.components.http import HomeAssistantView
from homeassistant.const import Platform
from homeassistant.core import callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import CONF_EXPIRE_AFTER, CONF_HOST_ID, DOMAIN, MAX_BODY_SIZE, MAX_READINGS
from .protocol import METADATA_KEYS, validate_snapshot

PLATFORMS = [Platform.SENSOR]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass, config):
    """Register the authenticated HTTP endpoint once."""
    hass.data[DOMAIN] = {}
    hass.http.register_view(MonitorView())
    return True


async def async_setup_entry(hass, entry):
    """Restore sensor descriptions before loading the sensor platform."""
    runtime = MonitorRuntime(hass, entry)
    await runtime.async_load()
    entry.runtime_data = runtime
    hass.data[DOMAIN][entry.data[CONF_HOST_ID]] = runtime
    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        hass.data[DOMAIN].pop(entry.data[CONF_HOST_ID], None)
        await runtime.async_close()
        raise
    return True


async def async_unload_entry(hass, entry):
    """Stop expiry callbacks and release the host route when unloaded."""
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    runtime = entry.runtime_data
    await runtime.async_close()
    hass.data[DOMAIN].pop(entry.data[CONF_HOST_ID], None)
    return True


async def async_remove_entry(hass, entry):
    """Delete the host's stored descriptions when its entry is removed."""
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
        self._cancel_expiry = None
        self._store = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}",
                            private=True, atomic_writes=True)

    async def async_load(self):
        """Restore identities with unavailable values until the next push."""
        if stored := await self._store.async_load():
            readings = validate_snapshot(stored)
            self.descriptions = {key: item["attributes"] for key, item in readings.items()}

    async def async_publish(self, readings):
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
                self.hass, self._expire, dt_util.utcnow() + timedelta(seconds=seconds))
            async_dispatcher_send(self.hass, self.signal)

    @callback
    def _expire(self, now):
        """Mark the host offline without deleting registered entities."""
        self._cancel_expiry = None
        self.online = False
        async_dispatcher_send(self.hass, self.signal)

    async def async_close(self):
        """Wait for any in-flight write before unloading."""
        async with self._lock:
            self.closed = True
            if self._cancel_expiry:
                self._cancel_expiry()
                self._cancel_expiry = None


class MonitorView(HomeAssistantView):
    """Accept snapshots only for explicitly configured hosts."""
    url = "/api/rpi_mqtt_monitor/{host_id}"
    name = "api:rpi_mqtt_monitor"
    requires_auth = True

    async def post(self, request, host_id):
        hass = request.app["hass"]
        runtime = hass.data[DOMAIN].get(host_id)
        if runtime is None:
            return self.json({"error": "Host is not configured"}, status_code=404)
        try:
            body = bytearray()
            async for chunk in request.content.iter_chunked(65536):
                body.extend(chunk)
                if len(body) > MAX_BODY_SIZE:
                    return self.json({"error": "Payload too large"}, status_code=413)
            readings = validate_snapshot(json.loads(body))
            await runtime.async_publish(readings)
        except (ValueError, UnicodeError, RecursionError):
            return self.json({"error": "Invalid snapshot"}, status_code=400)
        return self.json({"accepted": len(readings)})
