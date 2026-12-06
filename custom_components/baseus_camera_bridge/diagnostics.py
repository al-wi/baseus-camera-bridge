"""Diagnostics with API and RTSP credentials redacted."""
from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant

from .const import CONF_TOKEN
from .coordinator import BaseusCoordinator


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return the app's state and the entry configuration for a bug report."""
    coordinator: BaseusCoordinator = entry.runtime_data
    app_state = coordinator.data or {}
    if "rtsp" in app_state:
        app_state = {
            **app_state,
            "rtsp": async_redact_data(app_state["rtsp"], {CONF_USERNAME, CONF_PASSWORD}),
        }
    return {
        "entry": {
            "title": entry.title,
            "unique_id": entry.unique_id,
            "data": async_redact_data(entry.data, {CONF_TOKEN}),
        },
        "last_update_success": coordinator.last_update_success,
        "app_state": app_state,
    }
