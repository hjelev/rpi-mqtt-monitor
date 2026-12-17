"""Registered sensors sharing one device for each configured monitor."""
from datetime import date

from homeassistant.components.sensor import SensorEntity, SensorDeviceClass
from homeassistant.core import callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.util import dt as dt_util

from .const import CONF_HOST_ID, DOMAIN


async def async_setup_entry(hass, entry, async_add_entities):
    """Restore known sensors and add newly reported keys."""
    runtime = entry.runtime_data
    added = set()

    @callback
    def add_sensors():
        keys = set(runtime.descriptions)
        if "display_state" in runtime.features:
            keys.discard("display_state")
        added.intersection_update(keys)
        fresh = keys - added
        if fresh:
            added.update(fresh)
            async_add_entities([MonitorSensor(runtime, key) for key in sorted(fresh)])

    entry.async_on_unload(async_dispatcher_connect(hass, runtime.signal, add_sensors))
    add_sensors()


class MonitorSensor(SensorEntity):
    """Represent one stable reading from a polled snapshot."""
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, runtime, key):
        self.runtime = runtime
        self.key = key
        self._attr_unique_id = f"{runtime.entry.data[CONF_HOST_ID]}:{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, runtime.entry.data[CONF_HOST_ID])},
            name=runtime.entry.data.get("mqtt_device_name", runtime.entry.title),
            manufacturer="RPi MQTT Monitor",
            model="System monitor",
        )

    async def async_added_to_hass(self):
        """Write subsequent snapshots and availability changes."""
        self.async_on_remove(async_dispatcher_connect(
            self.hass, self.runtime.signal, self.async_write_ha_state))

    @property
    def name(self):
        return self.runtime.entry.data.get("mqtt_entity_names", {}).get(self.key, self.runtime.descriptions.get(self.key, {}).get("friendly_name", self.key.replace("_", " ").title()))

    @property
    def available(self):
        reading = self.runtime.readings.get(self.key)
        return self.runtime.online and reading is not None and reading["value"] is not None

    @property
    def native_value(self):
        reading = self.runtime.readings.get(self.key)
        if reading is None or reading["value"] is None:
            return None
        value = reading["value"]
        if self.device_class == SensorDeviceClass.TIMESTAMP:
            return dt_util.parse_datetime(value)
        if self.device_class == SensorDeviceClass.DATE:
            return date.fromisoformat(value)
        return value

    @property
    def native_unit_of_measurement(self):
        return self.runtime.descriptions.get(self.key, {}).get("unit_of_measurement")

    @property
    def device_class(self):
        return self.runtime.descriptions.get(self.key, {}).get("device_class")

    @property
    def state_class(self):
        return self.runtime.descriptions.get(self.key, {}).get("state_class")

    @property
    def icon(self):
        return self.runtime.descriptions.get(self.key, {}).get("icon")

    @property
    def extra_state_attributes(self):
        reading = self.runtime.readings.get(self.key)
        if reading is None:
            return None
        return {key: value for key, value in reading["attributes"].items()
                if key not in ("friendly_name", "icon", "unit_of_measurement",
                               "device_class", "state_class")}
