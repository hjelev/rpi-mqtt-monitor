"""Monitor installation and progress through the authenticated agent."""
from homeassistant.components.update import UpdateEntity, UpdateEntityFeature

from .entity import MonitorEntity, setup_dynamic


async def async_setup_entry(hass, entry, async_add_entities):
    setup_dynamic(hass, entry, async_add_entities,
                  lambda: ["update"] if "install" in entry.runtime_data.features.get("commands", []) else [],
                  MonitorUpdate)


class MonitorUpdate(MonitorEntity, UpdateEntity):
    _attr_name = "RPi MQTT Monitor"
    _attr_supported_features = UpdateEntityFeature.INSTALL | UpdateEntityFeature.PROGRESS

    @property
    def version_data(self):
        return self.runtime.features.get("monitor_update", {})

    @property
    def installed_version(self):
        return self.version_data.get("installed_ver")

    @property
    def latest_version(self):
        return self.version_data.get("new_ver")

    @property
    def in_progress(self):
        return self.version_data.get("in_progress", False)

    @property
    def update_percentage(self):
        return self.version_data.get("update_percentage")

    @property
    def release_url(self):
        version = self.latest_version
        return f"https://github.com/hjelev/rpi-mqtt-monitor/releases/tag/{version}" if version else None

    @property
    def release_summary(self):
        return self.version_data.get("release_summary")

    @property
    def available(self):
        return super().available and "install" in self.runtime.features.get("commands", [])

    async def async_install(self, version, backup, **kwargs):
        await self.runtime.async_command("install")
