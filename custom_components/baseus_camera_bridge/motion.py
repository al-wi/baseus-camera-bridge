"""Serve motion notification attachments through Home Assistant authentication."""
from __future__ import annotations

import re

from aiohttp import web
from homeassistant.components.http import KEY_HASS, HomeAssistantView
from homeassistant.config_entries import ConfigEntryState

from .api import BaseusBridgeError
from .const import DOMAIN

MOTION_IMAGE_URL = f"/api/{DOMAIN}/{{entry_id}}/motion/{{slug}}/{{event_id}}.jpg"


class MotionImageView(HomeAssistantView):
    """Return the cached JPEG for the event named in the notification."""

    url = MOTION_IMAGE_URL
    name = f"api:{DOMAIN}:motion"
    requires_auth = True

    async def get(
        self, request: web.Request, entry_id: str, slug: str, event_id: str
    ) -> web.Response:
        """Fetch one immutable attachment, never the latest image as a fallback."""
        hass = request.app[KEY_HASS]
        entry = hass.config_entries.async_get_entry(entry_id)
        if (
            entry is None
            or entry.domain != DOMAIN
            or entry.state is not ConfigEntryState.LOADED
            or not re.fullmatch(r"[0-9a-f]{32}", event_id)
        ):
            raise web.HTTPNotFound

        coordinator = entry.runtime_data
        cameras = (coordinator.data or {}).get("cameras", ())
        if not any(camera["slug"] == slug for camera in cameras):
            raise web.HTTPNotFound

        try:
            image = await coordinator.client.async_event_image(slug, event_id=event_id)
        except BaseusBridgeError as err:
            raise web.HTTPBadGateway from err
        if image is None:
            raise web.HTTPNotFound
        return web.Response(
            body=image, content_type="image/jpeg", headers={"Cache-Control": "private"}
        )
