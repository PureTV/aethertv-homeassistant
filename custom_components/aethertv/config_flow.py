"""Config flow for AetherTV (Zeroconf auto-discovery + manual setup + Reauth 401)."""
from __future__ import annotations

from typing import Any
import voluptuous as vol

from homeassistant import config_entries
from homeassistant.components import zeroconf
from homeassistant.data_entry_flow import FlowResult

from .const import (
    CONF_DEVICE_ID,
    CONF_HOST,
    CONF_PACKAGE_NAME,
    CONF_PORT,
    CONF_REMOTE_ENTITY,
    CONF_TOKEN,
    DEFAULT_PACKAGE_NAME,
    DEFAULT_PORT,
    DEFAULT_REMOTE_ENTITY,
    DOMAIN,
)


class AetherTVConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for AetherTV."""

    VERSION = 1

    def __init__(self) -> None:
        self._discovered_host: str | None = None
        self._discovered_port: int = DEFAULT_PORT
        self._discovered_device_id: str = "shield"
        self._reauth_entry: config_entries.ConfigEntry | None = None

    async def async_step_zeroconf(
        self, discovery_info: zeroconf.ZeroconfServiceInfo
    ) -> FlowResult:
        """Handle Zeroconf discovery (_aethertv._tcp.local.) with persistent device_id UUID."""
        props = discovery_info.properties or {}
        device_id = str(props.get("device_id") or discovery_info.name.split(".")[0]).lower()
        await self.async_set_unique_id(device_id)
        self._abort_if_unique_id_configured(
            updates={
                CONF_HOST: discovery_info.host,
                CONF_PORT: discovery_info.port or DEFAULT_PORT,
            }
        )
        self._discovered_host = discovery_info.host
        self._discovered_port = discovery_info.port or DEFAULT_PORT
        self._discovered_device_id = device_id
        self.context["title_placeholders"] = {
            "name": f"AetherTV ({props.get('name') or device_id})",
            "host": discovery_info.host,
        }
        return await self.async_step_user()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Handle manual or post-discovery configuration."""
        if user_input is not None:
            device_id = user_input[CONF_DEVICE_ID].strip().lower()
            await self.async_set_unique_id(device_id)
            self._abort_if_unique_id_configured()
            return self.async_create_entry(
                title=f"AetherTV ({device_id})",
                data=user_input,
            )

        schema = vol.Schema(
            {
                vol.Required(CONF_DEVICE_ID, default=self._discovered_device_id): str,
                vol.Required(CONF_HOST, default=self._discovered_host or ""): str,
                vol.Optional(CONF_PORT, default=self._discovered_port): int,
                vol.Required(CONF_TOKEN): str,
                vol.Optional(CONF_REMOTE_ENTITY, default=DEFAULT_REMOTE_ENTITY): str,
                vol.Optional(CONF_PACKAGE_NAME, default=DEFAULT_PACKAGE_NAME): str,
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema)

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> FlowResult:
        """Handle re-authentication when token is regenerated on TV (HTTP 401)."""
        self._reauth_entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Ask user for the new short token displayed on TV."""
        if user_input is not None and self._reauth_entry is not None:
            updated = dict(self._reauth_entry.data)
            updated[CONF_TOKEN] = user_input[CONF_TOKEN].strip()
            self.hass.config_entries.async_update_entry(self._reauth_entry, data=updated)
            await self.hass.config_entries.async_reload(self._reauth_entry.entry_id)
            return self.async_abort(reason="reauth_successful")

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_TOKEN): str}),
        )
