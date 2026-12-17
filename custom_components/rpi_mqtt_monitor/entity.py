"""Common lifecycle for directly connected monitor controls."""
from homeassistant.core import callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import DeviceInfo, Entity

from .const import CONF_HOST_ID, DOMAIN


class MonitorEntity(Entity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, runtime, key):
        self.runtime = runtime
        self.key = key
        self._attr_unique_id = f"{runtime.entry.data[CONF_HOST_ID]}:{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, runtime.entry.data[CONF_HOST_ID])},
            name=runtime.entry.data.get("mqtt_device_name", runtime.entry.title), manufacturer="RPi MQTT Monitor", model="System monitor")

    async def async_added_to_hass(self):
        self.async_on_remove(async_dispatcher_connect(
            self.hass, self.runtime.signal, self.async_write_ha_state))

    @property
    def available(self):
        return self.runtime.online


def setup_dynamic(hass, entry, async_add_entities, keys, factory):
    added = set()

    @callback
    def discover():
        current = set(keys())
        added.intersection_update(current)
        fresh = current - added
        if fresh:
            added.update(fresh)
            async_add_entities([factory(entry.runtime_data, key) for key in sorted(fresh)])

    entry.async_on_unload(async_dispatcher_connect(hass, entry.runtime_data.signal, discover))
    discover()
