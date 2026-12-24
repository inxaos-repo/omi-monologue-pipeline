"""Config flow: omi-ingest address and token (kept in HA's config entry store)."""

from typing import Any

import aiohttp
import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_TOKEN, CONF_URL
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import CONF_DEVICE, DEFAULT_DEVICE, DEFAULT_URL, DOMAIN, PATH


class BobVoiceConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up Bob voice."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for address, token and device id, and check them without starting a turn."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._async_abort_entries_match({CONF_DEVICE: user_input[CONF_DEVICE]})
            try:
                async with async_get_clientsession(self.hass).post(
                    user_input[CONF_URL].rstrip("/") + PATH,
                    json={"device": user_input[CONF_DEVICE], "text": ""},
                    headers={"Authorization": f"Bearer {user_input[CONF_TOKEN]}"},
                    timeout=aiohttp.ClientTimeout(total=10),
                ) as resp:
                    body = await resp.json(content_type=None)
                if resp.status == 401:
                    errors["base"] = "invalid_auth"
                elif resp.status != 400 or body.get("error") != "empty text":
                    errors["base"] = "cannot_connect"
            except (aiohttp.ClientError, TimeoutError, ValueError):
                errors["base"] = "cannot_connect"
            if not errors:
                return self.async_create_entry(title="Bob", data=user_input)
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_URL, default=DEFAULT_URL): str,
                    vol.Required(CONF_TOKEN): str,
                    vol.Required(CONF_DEVICE, default=DEFAULT_DEVICE): str,
                }
            ),
            errors=errors,
        )
