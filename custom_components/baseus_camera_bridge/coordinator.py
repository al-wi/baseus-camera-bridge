"""Data coordinator: poll the app's local API and write controls through it."""
from __future__ import annotations

import logging
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import BaseusBridgeClient, CannotConnect, ControlError, InvalidAuth
from .const import (
    CONF_HOST,
    CONF_PORT,
    CONF_TOKEN,
    DOMAIN,
    UPDATE_INTERVAL_SECONDS,
)

_LOGGER = logging.getLogger(__name__)


class BaseusCoordinator(DataUpdateCoordinator[dict]):
    """Polls ``/api/state`` and applies control writes."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.entry = entry
        self.client = BaseusBridgeClient(
            async_get_clientsession(hass),
            entry.data[CONF_HOST],
            entry.data[CONF_PORT],
            entry.data[CONF_TOKEN],
        )
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=UPDATE_INTERVAL_SECONDS),
        )

    async def _async_update_data(self) -> dict:
        try:
            return await self.client.async_state()
        except InvalidAuth as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except CannotConnect as err:
            raise UpdateFailed(str(err)) from err

    async def async_set_control(self, target: str, control: str, value) -> None:
        """Write one control, then refresh so the entities catch up."""
        try:
            await self.client.async_set_control(target, control, value)
        except ControlError as err:
            raise HomeAssistantError(str(err)) from err
        except CannotConnect as err:
            raise HomeAssistantError(str(err)) from err
        await self.async_request_refresh()
