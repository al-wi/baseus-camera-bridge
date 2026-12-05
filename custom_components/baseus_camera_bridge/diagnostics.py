"""Diagnostics support: dump what the app reports, with the token masked."""
from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONF_TOKEN
from .coordinator import BaseusCoordinator


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return the app's state and the entry configuration for a bug report."""
    coordinator: BaseusCoordinator = entry.runtime_data
    data = dict(entry.data)
    if CONF_TOKEN in data:
        data[CONF_TOKEN] = "**REDACTED**"
    return {
        "entry": {
            "title": entry.title,
            "unique_id": entry.unique_id,
            "data": data,
        },
        "last_update_success": coordinator.last_update_success,
        "app_state": coordinator.data or {},
    }
