"""Image platform: the thumbnail of the last motion event, per camera."""
from __future__ import annotations

from homeassistant.components.image import ImageEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .api import CannotConnect
from .coordinator import BaseusCoordinator
from .entity import BaseusEntity

LAST_EVENT = "last_event"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: BaseusCoordinator = entry.runtime_data
    known: set[str] = set()

    @callback
    def _sync() -> None:
        new = []
        for cam in (coordinator.data or {}).get("cameras", []):
            slug = cam["slug"]
            if slug in known:
                continue
            known.add(slug)
            new.append(BaseusEventImage(coordinator, slug))
        if new:
            async_add_entities(new)

    _sync()
    entry.async_on_unload(coordinator.async_add_listener(_sync))


class BaseusEventImage(BaseusEntity, ImageEntity):
    """The last motion thumbnail the device reported."""

    _attr_translation_key = LAST_EVENT
    _attr_content_type = "image/jpeg"

    def __init__(self, coordinator: BaseusCoordinator, slug: str) -> None:
        BaseusEntity.__init__(self, coordinator, slug)
        ImageEntity.__init__(self, coordinator.hass)
        self._attr_unique_id = f"{slug}_last_event"
        self._attr_image_last_updated = None

    @property
    def _control_key(self) -> str:
        return LAST_EVENT

    async def async_image(self) -> bytes | None:
        try:
            return await self.coordinator.client.async_event_image(self._target_id)
        except CannotConnect:
            return None

    @callback
    def _handle_coordinator_update(self) -> None:
        event = (self.target or {}).get("last_event") or {}
        at = event.get("at")
        if at is not None:
            self._attr_image_last_updated = dt_util.utc_from_timestamp(at)
        super()._handle_coordinator_update()
