"""Set up one registered host from the Home Assistant UI."""
# HA transitioned its form schemas from voluptuous to probatio.
try:
    import probatio
except ImportError:
    import voluptuous as probatio

from homeassistant.config_entries import ConfigFlow, OptionsFlowWithReload
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.const import CONF_NAME

from .const import CONF_EXPIRE_AFTER, CONF_HOST_ID, DEFAULT_EXPIRE_AFTER, DOMAIN
from .protocol import HOST_ID_PATTERN



class MonitorConfigFlow(ConfigFlow, domain=DOMAIN):
    """Configure a stable host identity and display name."""
    VERSION = 1

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input is not None:
            host_id = user_input[CONF_HOST_ID].strip()
            name = user_input[CONF_NAME].strip()
            if not HOST_ID_PATTERN.fullmatch(host_id):
                errors[CONF_HOST_ID] = "invalid_host_id"
            elif not name:
                errors[CONF_NAME] = "invalid_name"
            else:
                await self.async_set_unique_id(host_id)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title=name, data={
                    CONF_HOST_ID: host_id,
                    CONF_NAME: name,
                    CONF_EXPIRE_AFTER: int(user_input[CONF_EXPIRE_AFTER]),
                })
        return self.async_show_form(
            step_id="user", errors=errors, data_schema=probatio.Schema({
                probatio.Required(CONF_HOST_ID): str,
                probatio.Required(CONF_NAME): str,
                probatio.Required(CONF_EXPIRE_AFTER, default=DEFAULT_EXPIRE_AFTER): selector.NumberSelector(selector.NumberSelectorConfig(
                    min=10, max=86400, mode=selector.NumberSelectorMode.BOX,
                    unit_of_measurement="s")),
            }),
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        """Allow offline timeout changes without changing device identity."""
        return MonitorOptionsFlow()


class MonitorOptionsFlow(OptionsFlowWithReload):
    """Reload the host after changing the timeout."""

    async def async_step_init(self, user_input=None):
        if user_input is not None:
            return self.async_create_entry(title="", data={CONF_EXPIRE_AFTER: int(user_input[CONF_EXPIRE_AFTER])})
        return self.async_show_form(
            step_id="init", data_schema=probatio.Schema({
                probatio.Required(
                    CONF_EXPIRE_AFTER,
                    default=self.config_entry.options.get(
                        CONF_EXPIRE_AFTER, self.config_entry.data[CONF_EXPIRE_AFTER]),
                ): selector.NumberSelector(selector.NumberSelectorConfig(
                    min=10, max=86400, mode=selector.NumberSelectorMode.BOX,
                    unit_of_measurement="s")),
            }),
        )
