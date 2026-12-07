"""The Baseus Camera Bridge integration.

Pairs with the Baseus Camera Bridge app: the app bridges the cameras' local P2P
stream to RTSP and exposes the device controls over a local HTTP API, and this
integration turns both into native Home Assistant entities.
"""
from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.typing import ConfigType

from .coordinator import BaseusCoordinator
from .motion import MotionImageView

type BaseusConfigEntry = ConfigEntry[BaseusCoordinator]

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.CAMERA,
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.SWITCH,
    Platform.SELECT,
    Platform.NUMBER,
    Platform.ALARM_CONTROL_PANEL,
    Platform.SIREN,
    Platform.EVENT,
    Platform.IMAGE,
]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the authenticated motion thumbnail endpoint."""
    hass.http.register_view(MotionImageView)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: BaseusConfigEntry) -> bool:
    """Set up Baseus Camera Bridge from a config entry."""
    coordinator = BaseusCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    data = coordinator.data or {}
    cameras = data.get("cameras", [])
    _LOGGER.info(
        "Baseus Camera Bridge app %s: %d camera(s) %s, %d station(s), "
        "%d control spec(s)",
        data.get("version", "?"),
        len(cameras),
        [cam.get("slug") for cam in cameras],
        len(data.get("stations", [])),
        len(data.get("control_specs", [])),
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: BaseusConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
