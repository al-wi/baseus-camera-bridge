"""Supervisor discovery: tell Home Assistant our integration is available.

No ``hassio_api`` permission is needed for this endpoint; the app only has to
list ``baseus_camera_bridge`` in ``discovery`` in config.yaml.
"""
from __future__ import annotations

import logging
import os

import aiohttp

from .api import API_PORT

DISCOVERY_URL = "http://supervisor/discovery"
SERVICE = "baseus_camera_bridge"

log = logging.getLogger(__name__)


async def send_discovery(settings, instance_id: str) -> bool:
    """POST the discovery payload; a failure is a warning, never fatal."""
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        log.debug("SUPERVISOR_TOKEN not set; skipping discovery")
        return False
    payload = {
        "service": SERVICE,
        "config": {
            "host": "127.0.0.1",
            "port": API_PORT,
            "token": settings.api_token,
            "instance_id": instance_id,
        },
    }
    try:
        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(DISCOVERY_URL, json=payload,
                                    headers={"Authorization": f"Bearer {token}"}) as resp:
                if resp.status >= 400:
                    log.warning("discovery failed: HTTP %s", resp.status)
                    return False
    except Exception as err:  # noqa: BLE001 - discovery is best effort
        log.warning("discovery failed: %s", err)
        return False
    log.info("discovery sent")
    return True
