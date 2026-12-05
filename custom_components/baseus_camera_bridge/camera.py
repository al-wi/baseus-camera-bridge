"""Camera platform: one streamed entity per Baseus camera."""
from __future__ import annotations

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import CannotConnect
from .const import CONF_HOST
from .coordinator import BaseusCoordinator
from .entity import BaseusEntity, control_spec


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
            new.append(BaseusCamera(coordinator, slug))
        if new:
            async_add_entities(new)

    _sync()
    entry.async_on_unload(coordinator.async_add_listener(_sync))


class BaseusCamera(BaseusEntity, Camera):
    """A Baseus camera, streamed from the app's RTSP endpoint."""

    _attr_name = None
    _attr_supported_features = (
        CameraEntityFeature.STREAM | CameraEntityFeature.ON_OFF)

    def __init__(self, coordinator: BaseusCoordinator, slug: str) -> None:
        BaseusEntity.__init__(self, coordinator, slug)
        Camera.__init__(self)
        self._attr_unique_id = f"{slug}_camera"

    @property
    def _control_key(self) -> str:
        return "camera_on"

    async def stream_source(self) -> str | None:
        data = self.coordinator.data or {}
        rtsp = data.get("rtsp", {})
        host = self.coordinator.entry.data[CONF_HOST]
        auth = ""
        if rtsp.get("username"):
            auth = f"{rtsp['username']}:{rtsp.get('password', '')}@"
        return f"rtsp://{auth}{host}:{rtsp.get('port', 8554)}/{self._target_id}"

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """The live snapshot; the last motion thumbnail while nothing streams."""
        try:
            image = await self.coordinator.client.async_snapshot(self._target_id)
            if image is None:
                image = await self.coordinator.client.async_event_image(
                    self._target_id)
            return image
        except CannotConnect:
            return None

    @property
    def is_on(self) -> bool | None:
        if control_spec(self.coordinator, "camera_on") is None:
            return None
        value = self.control_value
        return None if value is None else bool(value)

    async def async_turn_on(self, **kwargs) -> None:
        await self._set_camera_on(True)

    async def async_turn_off(self, **kwargs) -> None:
        await self._set_camera_on(False)

    @property
    def motion_detection_enabled(self) -> bool:
        value = (self.target or {}).get("controls", {}).get("motion_detection")
        return bool(value) if value is not None else False

    async def async_enable_motion_detection(self) -> None:
        await self._set_motion_detection(True)

    async def async_disable_motion_detection(self) -> None:
        await self._set_motion_detection(False)

    async def _set_motion_detection(self, value: bool) -> None:
        if control_spec(self.coordinator, "motion_detection") is None:
            raise HomeAssistantError("motion_detection not supported")
        await self.coordinator.async_set_control(
            self._target_id, "motion_detection", value)

    async def _set_camera_on(self, value: bool) -> None:
        if control_spec(self.coordinator, "camera_on") is None:
            raise HomeAssistantError("camera_on not supported")
        await self.coordinator.async_set_control(self._target_id, "camera_on", value)
