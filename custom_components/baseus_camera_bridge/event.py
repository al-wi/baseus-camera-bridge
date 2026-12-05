"""Event platform: one motion event entity per camera.

The app reports motion as a ``DeviceNotify``/``EventThumb`` message from the
device; it buffers the last one and its thumbnail, and ``/api/state`` carries it
per camera. This entity turns each new timestamp into a fired event.
"""
from __future__ import annotations

from homeassistant.components.event import EventDeviceClass, EventEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import BaseusCoordinator
from .entity import BaseusEntity

MOTION = "motion"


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
            new.append(BaseusMotionEvent(coordinator, slug))
        if new:
            async_add_entities(new)

    _sync()
    entry.async_on_unload(coordinator.async_add_listener(_sync))


class BaseusMotionEvent(BaseusEntity, EventEntity):
    """Fires once per motion event the camera reports."""

    _attr_device_class = EventDeviceClass.MOTION
    _attr_event_types = [MOTION]
    _attr_translation_key = MOTION

    def __init__(self, coordinator: BaseusCoordinator, slug: str) -> None:
        BaseusEntity.__init__(self, coordinator, slug)
        EventEntity.__init__(self)
        self._attr_unique_id = f"{slug}_motion"
        self._last_seen: float | None = None

    @property
    def _control_key(self) -> str:
        return MOTION

    async def async_added_to_hass(self) -> None:
        """Remember the stored event so it is not replayed on setup."""
        await super().async_added_to_hass()
        event = (self.target or {}).get("last_event") or {}
        self._last_seen = event.get("at")

    @callback
    def _handle_coordinator_update(self) -> None:
        event = (self.target or {}).get("last_event") or {}
        at = event.get("at")
        if at is not None and (self._last_seen is None or at > self._last_seen):
            self._last_seen = at
            self._trigger_event(MOTION, {
                "at": dt_util.utc_from_timestamp(at).isoformat(),
                "channel": event.get("channel"),
                "sn": event.get("sn"),
                "has_image": event.get("has_image"),
            })
        super()._handle_coordinator_update()
