"""Switch platform: every shipped control whose platform is ``switch``."""
from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import BaseusCoordinator
from .entity import CONFIG_KEYS, BaseusEntity, control_targets

PLATFORM = "switch"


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
        for spec in (coordinator.data or {}).get("control_specs", []):
            if spec["platform"] != PLATFORM:
                continue
            for target_id, station in control_targets(coordinator, spec):
                marker = (target_id, spec["key"])
                if marker in known:
                    continue
                known.add(marker)
                new.append(BaseusSwitch(coordinator, target_id, spec["key"], station))
        if new:
            async_add_entities(new)

    _sync()
    entry.async_on_unload(coordinator.async_add_listener(_sync))


class BaseusSwitch(BaseusEntity, SwitchEntity):
    def __init__(self, coordinator: BaseusCoordinator, target_id: str, key: str,
                 station: bool) -> None:
        super().__init__(coordinator, target_id, station=station)
        self._key = key
        self._attr_translation_key = key
        self._attr_unique_id = f"{target_id}_{key}"
        if key in CONFIG_KEYS:
            self._attr_entity_category = EntityCategory.CONFIG

    @property
    def _control_key(self) -> str:
        return self._key

    @property
    def is_on(self) -> bool | None:
        value = self.control_value
        return None if value is None else bool(value)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_control(self._target_id, self._key, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_control(self._target_id, self._key, False)
