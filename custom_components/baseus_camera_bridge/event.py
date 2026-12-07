"""Publish each recent Baseus motion event as a Home Assistant event state."""
from __future__ import annotations

from homeassistant.components.event import EventDeviceClass, EventEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import BaseusCoordinator
from .entity import BaseusEntity
from .motion import MOTION_IMAGE_URL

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
        self._seen: set[str] = set()

    @property
    def _control_key(self) -> str:
        return MOTION

    async def async_added_to_hass(self) -> None:
        """Skip events the bridge already held when this entity was added."""
        await super().async_added_to_hass()
        self._seen = {event["id"] for event in (self.target or {}).get("motion_events", ())}

    @callback
    def _handle_coordinator_update(self) -> None:
        target = self.target
        if target is None:
            super()._handle_coordinator_update()
            return

        events = target.get("motion_events", ())
        seen, self._seen = self._seen, {event["id"] for event in events}
        published = False
        for event in events:
            event_id = event["id"]
            if event_id in seen:
                continue
            attrs = {
                "event_id": event_id,
                "at": dt_util.utc_from_timestamp(event["at"]).isoformat(),
                "channel": event["channel"],
                "sn": event["sn"],
                "has_image": event["has_image"],
            }
            if event["has_image"]:
                attrs["image_url"] = MOTION_IMAGE_URL.format(
                    entry_id=self.coordinator.entry.entry_id,
                    slug=self._target_id,
                    event_id=event_id,
                )
            self._trigger_event(MOTION, attrs)
            super()._handle_coordinator_update()
            published = True
        if not published:
            super()._handle_coordinator_update()
