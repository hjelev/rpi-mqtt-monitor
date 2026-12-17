"""Discover a monitor and pair it when the user clicks Add."""
import secrets
import uuid

from aiohttp import ClientError, ClientTimeout

try:
    import probatio
except ImportError:
    import voluptuous as probatio

from homeassistant.config_entries import ConfigFlow, OptionsFlowWithReload
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import AlreadyPaired, CannotConnect, async_pair, base_url
from .const import CONF_EXPIRE_AFTER, CONF_HOST_ID, DEFAULT_EXPIRE_AFTER, DOMAIN


class MonitorConfigFlow(ConfigFlow, domain=DOMAIN):
    """Configure a discovered monitor without asking for HA credentials."""
    VERSION = 1

    async def async_step_zeroconf(self, discovery_info):
        try:
            device_id = str(uuid.UUID(discovery_info.properties["id"]))
            if discovery_info.properties.get("protocol") != "1" or not discovery_info.port:
                raise ValueError()
        except (KeyError, ValueError, TypeError):
            return self.async_abort(reason="unsupported_device")
        await self.async_set_unique_id(device_id)
        self._abort_if_unique_id_configured(updates={
            "host": str(discovery_info.ip_address), "port": discovery_info.port,
        })
        self._discovered = {
            CONF_HOST_ID: device_id,
            "host": str(discovery_info.ip_address),
            "port": discovery_info.port,
            "name": discovery_info.properties.get("name", "RPi MQTT Monitor"),
        }
        self._pairing_key = secrets.token_urlsafe(32)
        self.context["title_placeholders"] = {"name": self._discovered["name"]}
        return await self.async_step_confirm()

    async def async_step_confirm(self, user_input=None):
        errors = {}
        if user_input is not None:
            try:
                await async_pair(
                    async_get_clientsession(self.hass),
                    self._discovered["host"], self._discovered["port"],
                    self._discovered[CONF_HOST_ID], self._pairing_key,
                )
            except AlreadyPaired:
                errors["base"] = "already_paired"
            except CannotConnect:
                errors["base"] = "cannot_connect"
            else:
                return self.async_create_entry(
                    title=self._discovered["name"], data={
                        **self._discovered, "pairing_key": self._pairing_key,
                        CONF_EXPIRE_AFTER: DEFAULT_EXPIRE_AFTER,
                    })
        return self.async_show_form(
            step_id="confirm", data_schema=probatio.Schema({}), errors=errors,
            description_placeholders={
                "name": self._discovered["name"],
                "host": self._discovered["host"],
            },
        )

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input is not None:
            host = user_input["host"].strip()
            port = int(user_input.get("port", 9648))
            try:
                async with async_get_clientsession(self.hass).get(
                    base_url(host, port) + "/info", timeout=ClientTimeout(total=5), allow_redirects=False,
                ) as response:
                    response.raise_for_status()
                    info = await response.json()
                device_id = str(uuid.UUID(info["id"]))
                if info.get("protocol") != 1:
                    raise ValueError()
            except (ClientError, TimeoutError, ValueError, KeyError, TypeError):
                errors["base"] = "cannot_connect"
            else:
                await self.async_set_unique_id(device_id)
                self._abort_if_unique_id_configured()
                self._discovered = {
                    CONF_HOST_ID: device_id, "host": host, "port": port,
                    "name": info.get("name", "RPi MQTT Monitor"),
                }
                self._pairing_key = secrets.token_urlsafe(32)
                return await self.async_step_confirm()
        return self.async_show_form(
            step_id="user", errors=errors, data_schema=probatio.Schema({
                probatio.Required("host"): str,
                probatio.Required("port", default=9648): selector.NumberSelector(
                    selector.NumberSelectorConfig(min=1, max=65535,
                                                  mode=selector.NumberSelectorMode.BOX)),
            }),
        )

    async def async_step_reconfigure(self, user_input=None):
        """Change the address while preserving pairing and entity identities."""
        entry = self._get_reconfigure_entry()
        errors = {}
        if user_input is not None:
            host, port = user_input["host"].strip(), int(user_input["port"])
            try:
                await async_pair(async_get_clientsession(self.hass), host, port,
                                 entry.data[CONF_HOST_ID], entry.data["pairing_key"])
            except AlreadyPaired:
                errors["base"] = "already_paired"
            except CannotConnect:
                errors["base"] = "cannot_connect"
            else:
                return self.async_update_reload_and_abort(
                    entry, data_updates={"host": host, "port": port})
        return self.async_show_form(step_id="reconfigure", errors=errors,
            data_schema=probatio.Schema({
                probatio.Required("host", default=entry.data["host"]): str,
                probatio.Required("port", default=entry.data["port"]): selector.NumberSelector(
                    selector.NumberSelectorConfig(min=1, max=65535,
                                                  mode=selector.NumberSelectorMode.BOX)),
            }))

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return MonitorOptionsFlow()


class MonitorOptionsFlow(OptionsFlowWithReload):
    """Change the offline timeout."""

    async def async_step_init(self, user_input=None):
        if user_input is not None:
            return self.async_create_entry(title="", data={
                CONF_EXPIRE_AFTER: int(user_input[CONF_EXPIRE_AFTER]),
            })
        return self.async_show_form(
            step_id="init", data_schema=probatio.Schema({
                probatio.Required(
                    CONF_EXPIRE_AFTER, default=self.config_entry.options.get(
                        CONF_EXPIRE_AFTER, self.config_entry.data[CONF_EXPIRE_AFTER]),
                ): selector.NumberSelector(selector.NumberSelectorConfig(
                    min=10, max=86400, mode=selector.NumberSelectorMode.BOX,
                    unit_of_measurement="s")),
            }),
        )
