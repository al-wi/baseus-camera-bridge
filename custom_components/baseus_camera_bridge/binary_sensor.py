"""Binary sensor platform: connectivity, charging, SD card, control session."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import BaseusCoordinator
from .entity import BaseusEntity


@dataclass(frozen=True, kw_only=True)
class BaseusBinarySensorDescription(BinarySensorEntityDescription):
    value_fn: Callable[[dict], bool | None]
    station: bool = False


BINARY_SENSORS: tuple[BaseusBinarySensorDescription, ...] = (
    BaseusBinarySensorDescription(
        key="online",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        value_fn=lambda item: item.get("online"),
    ),
    BaseusBinarySensorDescription(
        key="charging",
        device_class=BinarySensorDeviceClass.BATTERY_CHARGING,
        value_fn=lambda item: item.get("charging"),
    ),
    BaseusBinarySensorDescription(
        key="sd_card",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda item: None if item.get("sd_card_ok") is None
        else not item["sd_card_ok"],
        station=True,
    ),
    BaseusBinarySensorDescription(
        key="control_session",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda item: item.get("control_session") == "connected",
        station=True,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: BaseusCoordinator = entry.runtime_data
    known: set[tuple[str, str]] = set()

    @callback
    def _sync() -> None:
        new = []
        data = coordinator.data or {}
        for desc in BINARY_SENSORS:
            key = "stations" if desc.station else "cameras"
            id_key = "sn" if desc.station else "slug"
            for item in data.get(key, []):
                marker = (item[id_key], desc.key)
                if marker in known or desc.value_fn(item) is None:
                    continue
                known.add(marker)
                new.append(BaseusBinarySensor(coordinator, item[id_key], desc))
        if new:
            async_add_entities(new)

    _sync()
    entry.async_on_unload(coordinator.async_add_listener(_sync))


class BaseusBinarySensor(BaseusEntity, BinarySensorEntity):
    entity_description: BaseusBinarySensorDescription

    def __init__(self, coordinator: BaseusCoordinator, target_id: str,
                 description: BaseusBinarySensorDescription) -> None:
        super().__init__(coordinator, target_id, station=description.station)
        self.entity_description = description
        self._attr_translation_key = description.key
        self._attr_unique_id = f"{target_id}_{description.key}"

    @property
    def _control_key(self) -> str:
        return self.entity_description.key

    @property
    def is_on(self) -> bool | None:
        target = self.target
        if target is None:
            return None
        return self.entity_description.value_fn(target)
