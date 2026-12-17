"""Connectivity, monitor update and display state without an MQTT broker."""
from homeassistant.components.binary_sensor import BinarySensorEntity

from .entity import MonitorEntity, setup_dynamic


async def async_setup_entry(hass, entry, async_add_entities):
    def keys():
        return ["status"] + [key for key in ("git_update", "display_state")
                             if entry.runtime_data.features.get(key)]
    setup_dynamic(hass, entry, async_add_entities, keys, MonitorBinarySensor)


class MonitorBinarySensor(MonitorEntity, BinarySensorEntity):
    @property
    def name(self):
        if self.key in self.runtime.entry.data.get("mqtt_entity_names", {}):
            return self.runtime.entry.data["mqtt_entity_names"][self.key]
        return {"status": "Status", "git_update": "RPi MQTT Monitor",
                "display_state": "Display"}[self.key]

    @property
    def device_class(self):
        return {"status": "connectivity", "git_update": "update", "display_state": "power"}[self.key]

    @property
    def available(self):
        if self.key == "status":
            return True
        if self.key == "display_state":
            reading = self.runtime.readings.get(self.key)
            return self.runtime.online and reading is not None and reading["value"] is not None
        return self.runtime.online and bool(self.runtime.features.get("monitor_update"))

    @property
    def is_on(self):
        if self.key == "status":
            return self.runtime.online and not self.runtime.sleeping
        if self.key == "git_update":
            update = self.runtime.features.get("monitor_update", {})
            return update.get("installed_ver") != update.get("new_ver")
        value = self.runtime.readings.get(self.key, {}).get("value")
        return value in (True, 1, "ON", "on") if value is not None else None
