"""Configured host actions over the paired HTTP channel."""
from homeassistant.components.button import ButtonEntity

from .entity import MonitorEntity, setup_dynamic


async def async_setup_entry(hass, entry, async_add_entities):
    setup_dynamic(hass, entry, async_add_entities,
                  lambda: entry.runtime_data.features.get("buttons", {}), MonitorButton)


class MonitorButton(MonitorEntity, ButtonEntity):
    @property
    def description(self):
        return self.runtime.features.get("buttons", {}).get(self.key, {})

    @property
    def name(self):
        return self.runtime.entry.data.get("mqtt_entity_names", {}).get(self.key, self.description.get("name", self.key.replace("_", " ").title()))

    @property
    def icon(self):
        return self.description.get("icon")

    @property
    def device_class(self):
        return self.description.get("device_class")

    @property
    def available(self):
        return super().available and self.key in self.runtime.features.get("buttons", {})

    async def async_press(self):
        await self.runtime.async_command(self.description["command"])
