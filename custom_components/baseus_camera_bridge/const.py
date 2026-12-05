"""Constants for the Baseus Camera Bridge integration."""
from __future__ import annotations

DOMAIN = "baseus_camera_bridge"

CONF_HOST = "host"
CONF_PORT = "port"
CONF_TOKEN = "token"

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8780

MANUFACTURER = "Baseus"

# The app pushes state changes itself; this is just the safety net.
UPDATE_INTERVAL_SECONDS = 10
# Camera wakes are slow, so control writes get their own, longer timeout.
SET_CONTROL_TIMEOUT = 30
