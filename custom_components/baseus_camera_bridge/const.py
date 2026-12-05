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
# A control write may have to wake a battery camera and wait for its reply;
# measured 20-25 s for the first write after a long idle, so stay above it.
SET_CONTROL_TIMEOUT = 60
