"""Config flow: Supervisor discovery plus a manual host/port/token setup."""
from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service_info.hassio import HassioServiceInfo

from .api import BaseusBridgeClient, CannotConnect, InvalidAuth
from .const import (
    CONF_HOST,
    CONF_PORT,
    CONF_TOKEN,
    DEFAULT_HOST,
    DEFAULT_PORT,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

TITLE = "Baseus Camera Bridge"


class BaseusCameraBridgeConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Baseus Camera Bridge."""

    VERSION = 1

    def __init__(self) -> None:
        self._discovered: dict[str, Any] = {}

    # --- Supervisor discovery ---
    async def async_step_hassio(
        self, discovery_info: HassioServiceInfo
    ) -> ConfigFlowResult:
        config = discovery_info.config
        await self.async_set_unique_id(str(config.get("instance_id", "")))
        self._abort_if_unique_id_configured(updates={
            CONF_HOST: config.get(CONF_HOST, DEFAULT_HOST),
            CONF_PORT: config.get(CONF_PORT, DEFAULT_PORT),
            CONF_TOKEN: config.get(CONF_TOKEN, ""),
        })
        self._discovered = {
            CONF_HOST: config.get(CONF_HOST, DEFAULT_HOST),
            CONF_PORT: int(config.get(CONF_PORT, DEFAULT_PORT)),
            CONF_TOKEN: config.get(CONF_TOKEN, ""),
        }
        return await self.async_step_hassio_confirm()

    async def async_step_hassio_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(title=TITLE, data=self._discovered)
        return self.async_show_form(
            step_id="hassio_confirm",
            description_placeholders={
                "host": str(self._discovered.get(CONF_HOST, DEFAULT_HOST)),
                "port": str(self._discovered.get(CONF_PORT, DEFAULT_PORT)),
            },
        )

    # --- manual setup ---
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            client = BaseusBridgeClient(
                async_get_clientsession(self.hass),
                user_input[CONF_HOST],
                user_input[CONF_PORT],
                user_input[CONF_TOKEN],
            )
            try:
                health = await client.async_health()
                await client.async_state()
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except Exception:  # noqa: BLE001 - never leak a traceback to the UI
                _LOGGER.exception("unexpected error talking to the app")
                errors["base"] = "cannot_connect"
            else:
                await self.async_set_unique_id(
                    str(health.get("instance_id")
                        or f"{user_input[CONF_HOST]}:{user_input[CONF_PORT]}")
                )
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title=TITLE, data=user_input)

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({
                vol.Required(CONF_HOST, default=DEFAULT_HOST): str,
                vol.Required(CONF_PORT, default=DEFAULT_PORT): int,
                vol.Required(CONF_TOKEN): str,
            }),
            errors=errors,
        )
