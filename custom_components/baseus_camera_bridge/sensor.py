"""Sensor platform: battery, Wi-Fi, firmware and HomeStation storage."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfInformation
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import BaseusCoordinator
from .entity import BaseusEntity


@dataclass(frozen=True, kw_only=True)
class BaseusSensorDescription(SensorEntityDescription):
    value_fn: Callable[[dict], Any]
    station: bool = False


SENSORS: tuple[BaseusSensorDescription, ...] = (
    BaseusSensorDescription(
        key="battery",
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda cam: cam.get("battery"),
    ),
    BaseusSensorDescription(
        key="wifi_signal",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda cam: cam.get("wifi_signal"),
    ),
    BaseusSensorDescription(
        key="firmware",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda cam: cam.get("firmware"),
    ),
    BaseusSensorDescription(
        key="storage_free",
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.MEGABYTES,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda station: station.get("storage_free_mb"),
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
        for desc in SENSORS:
            key = "stations" if desc.station else "cameras"
            id_key = "sn" if desc.station else "slug"
            for item in data.get(key, []):
                marker = (item[id_key], desc.key)
                if marker in known or desc.value_fn(item) is None:
                    continue
                known.add(marker)
                new.append(BaseusSensor(coordinator, item[id_key], desc))
        if new:
            async_add_entities(new)

    _sync()
    entry.async_on_unload(coordinator.async_add_listener(_sync))


class BaseusSensor(BaseusEntity, SensorEntity):
    entity_description: BaseusSensorDescription

    def __init__(self, coordinator: BaseusCoordinator, target_id: str,
                 description: BaseusSensorDescription) -> None:
        super().__init__(coordinator, target_id, station=description.station)
        self.entity_description = description
        self._attr_translation_key = description.key
        self._attr_unique_id = f"{target_id}_{description.key}"

    @property
    def _control_key(self) -> str:
        return self.entity_description.key

    @property
    def native_value(self):
        target = self.target
        if target is None:
            return None
        return self.entity_description.value_fn(target)
