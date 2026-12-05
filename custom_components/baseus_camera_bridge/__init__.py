"""The Baseus Camera Bridge integration.

Pairs with the Baseus Camera Bridge app: the app bridges the cameras' local P2P
stream to RTSP and exposes the device controls over a local HTTP API, and this
integration turns both into native Home Assistant entities.
"""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .coordinator import BaseusCoordinator

type BaseusConfigEntry = ConfigEntry[BaseusCoordinator]

PLATFORMS: list[Platform] = [
    Platform.CAMERA,
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.SWITCH,
    Platform.SELECT,
    Platform.NUMBER,
    Platform.ALARM_CONTROL_PANEL,
    Platform.SIREN,
]


async def async_setup_entry(hass: HomeAssistant, entry: BaseusConfigEntry) -> bool:
    """Set up Baseus Camera Bridge from a config entry."""
    coordinator = BaseusCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: BaseusConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
