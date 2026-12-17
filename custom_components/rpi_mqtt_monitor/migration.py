"""Adopt existing MQTT registry records without renaming recorder identities."""
import asyncio
import logging
import re

from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import entity_sources

from .const import CONF_HOST_ID, DOMAIN

_LOGGER = logging.getLogger(__name__)


def _mac(value):
    if not isinstance(value, str):
        return None
    value = re.sub(r"[:-]", "", value).lower()
    return value if re.fullmatch(r"[0-9a-f]{12}", value) and value != "0" * 12 else None


async def async_migrate_mqtt(hass, entry, runtime):
    """Move only a uniquely MAC-matched monitor's supported MQTT entities.

    The native platform migration retains registry IDs, entity IDs, overrides,
    labels, disabled settings and recorder history. Never rename statistic IDs,
    unload the broker, clear discovery topics, or match by a display name.
    """
    identity = runtime.mqtt_identity
    if not runtime.online or not isinstance(identity, dict) or not (mac := _mac(identity.get("mac"))):
        return
    registry = er.async_get(hass)
    devices = dr.async_get(hass)
    mqtt_devices = {device.id: device for mqtt_entry in hass.config_entries.async_entries("mqtt")
                    for device in dr.async_entries_for_config_entry(devices, mqtt_entry.entry_id)}
    candidates = [device for device in mqtt_devices.values()
                  if str(device.model or "").startswith("RPi MQTT Monitor")
                  and device.manufacturer == "github.com/hjelev"
                  and any(kind == dr.CONNECTION_NETWORK_MAC and _mac(value) == mac
                          for kind, value in device.connections)]
    if not candidates:
        return
    if len(candidates) != 1:
        raise ConfigEntryNotReady("Ambiguous legacy MQTT monitor MAC; refusing duplicate identities")
    device = candidates[0]
    sensors = set(runtime.descriptions) - {"display_state"}
    domains = {key: "sensor" for key in sensors}
    domains["status"] = "binary_sensor"
    domains.update({key: "binary_sensor" for key in ("git_update", "display_state")
                    if runtime.features.get(key)})
    domains.update({key: "button" for key in runtime.features.get("buttons", {})})
    old_entities = er.async_entries_for_device(registry, device.id, include_disabled_entities=True)
    matches = []
    for key, domain in domains.items():
        suffix = "_" + key + ("_button" if domain == "button" else "")
        sources = [entity for entity in old_entities
                   if entity.platform == "mqtt" and entity.domain == domain
                   and entity.unique_id.endswith(suffix)]
        if len(sources) > 1:
            raise ConfigEntryNotReady(f"Ambiguous legacy MQTT metric: {key}")
        if not sources:
            continue
        unique_id = f"{entry.data[CONF_HOST_ID]}:{key}"
        if registry.async_get_entity_id(domain, DOMAIN, unique_id):
            # Existing API installations are never silently reassigned.
            raise ConfigEntryNotReady(f"Both MQTT and companion identities exist for {key}")
        matches.append((sources[0], key, unique_id))
    if not matches:
        return
    if not hasattr(registry, "async_update_entity_platform"):
        raise ConfigEntryNotReady("This HA version lacks native entity platform migration")

    old_disabled = device.disabled_by
    moved = []
    old_data = dict(entry.data)
    try:
        # Disabling this one monitor unloads its MQTT entities and prevents
        # retained discovery from reclaiming the records. Other devices and
        # the MQTT broker keep running.
        devices.async_update_device(device.id, disabled_by=dr.DeviceEntryDisabler.INTEGRATION)
        async with asyncio.timeout(15):
            while any(entity.entity_id in entity_sources(hass) for entity, _, _ in matches):
                await asyncio.sleep(.1)
        names = dict(entry.data.get("mqtt_entity_names", {}))
        for entity, key, unique_id in matches:
            names[key] = entity.original_name
        hass.config_entries.async_update_entry(entry, data={
            **entry.data, "mqtt_entity_names": names,
            "mqtt_device_name": device.name or entry.title,
        })
        new_device = devices.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, entry.data[CONF_HOST_ID])},
            name=device.name or entry.title,
            manufacturer="RPi MQTT Monitor", model="System monitor",
        )
        devices.async_update_device(new_device.id, name_by_user=device.name_by_user,
                                    area_id=device.area_id, labels=device.labels)
        for entity, key, unique_id in matches:
            registry.async_update_entity_platform(
                entity.entity_id, DOMAIN, new_config_entry_id=entry.entry_id,
                new_config_subentry_id=None, new_unique_id=unique_id,
                new_device_id=new_device.id,
            )
            # Device-disabled is temporary; explicit user-disabled settings
            # and entity-level metadata remain exactly as before.
            registry.async_update_entity(entity.entity_id, disabled_by=entity.disabled_by)
            moved.append(entity)
    except Exception as err:
        for entity in reversed(moved):
            registry.async_update_entity_platform(
                entity.entity_id, entity.platform,
                new_config_entry_id=entity.config_entry_id,
                new_config_subentry_id=entity.config_subentry_id,
                new_unique_id=entity.unique_id, new_device_id=entity.device_id,
            )
            registry.async_update_entity(entity.entity_id, disabled_by=entity.disabled_by)
        hass.config_entries.async_update_entry(entry, data=old_data)
        devices.async_update_device(device.id, disabled_by=old_disabled)
        raise ConfigEntryNotReady("Could not safely migrate the legacy MQTT monitor") from err
    _LOGGER.info("Preserved %d MQTT entity identities for %s", len(moved), entry.title)
