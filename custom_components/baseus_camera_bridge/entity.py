"""Shared entity base for Baseus Camera Bridge."""
from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER
from .coordinator import BaseusCoordinator


def control_spec(coordinator: BaseusCoordinator, key: str) -> dict | None:
    """The app's description of one control, or None when it is not shipped."""
    for spec in (coordinator.data or {}).get("control_specs", []):
        if spec["key"] == key:
            return spec
    return None


def control_targets(coordinator: BaseusCoordinator, spec: dict) -> list[tuple[str, bool]]:
    """``(target_id, is_station)`` for every target that reports this control."""
    data = coordinator.data or {}
    out: list[tuple[str, bool]] = []
    if spec["level"] == "station":
        for item in data.get("stations", []):
            if item.get("controls", {}).get(spec["key"]) is not None:
                out.append((item["sn"], True))
    else:
        for item in data.get("cameras", []):
            if item.get("controls", {}).get(spec["key"]) is not None:
                out.append((item["slug"], False))
    return out


CONFIG_KEYS = frozenset({"status_led", "night_vision", "motion_sensitivity",
                         "spotlight_brightness", "speaker_volume"})


class BaseusEntity(CoordinatorEntity[BaseusCoordinator]):
    """An entity bound to one station (``station=True``) or one camera."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: BaseusCoordinator, target_id: str, *,
                 station: bool = False) -> None:
        super().__init__(coordinator)
        self._target_id = target_id
        self._is_station = station

    @property
    def target(self) -> dict | None:
        data = self.coordinator.data or {}
        if self._is_station:
            for item in data.get("stations", []):
                if item["sn"] == self._target_id:
                    return item
            return None
        for item in data.get("cameras", []):
            if item["slug"] == self._target_id:
                return item
        return None

    @property
    def control_value(self):
        """Value of this entity's control, straight from ``/api/state``."""
        target = self.target
        if target is None:
            return None
        return target.get("controls", {}).get(self._control_key)

    @property
    def _control_key(self) -> str:
        raise NotImplementedError

    @property
    def available(self) -> bool:
        target = self.target
        return super().available and target is not None and target.get("online", True)

    @property
    def device_info(self) -> DeviceInfo:
        target = self.target
        if self._is_station:
            return DeviceInfo(
                identifiers={(DOMAIN, self._target_id)},
                name=(target or {}).get("name", self._target_id),
                manufacturer=MANUFACTURER,
                model=(target or {}).get("model") or "Baseus HomeStation",
                sw_version=(target or {}).get("firmware"),
            )
        # No via_device: Home Assistant 2026 escalates the deprecated tuple form
        # into a RuntimeError while adding entities (the call happens inside the
        # core entity platform, so it cannot be attributed to this integration)
        # and the second camera entity then fails to be created at all.
        return DeviceInfo(
            identifiers={(DOMAIN, (target or {}).get("sn", self._target_id))},
            name=(target or {}).get("name", self._target_id),
            manufacturer=MANUFACTURER,
            model=(target or {}).get("model") or "Baseus Camera",
            sw_version=(target or {}).get("firmware"),
        )
