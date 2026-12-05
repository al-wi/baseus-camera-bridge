"""Select platform: every shipped control whose platform is ``select``."""
from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import BaseusCoordinator
from .entity import CONFIG_KEYS, BaseusEntity, control_targets

PLATFORM = "select"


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
                new.append(BaseusSelect(coordinator, target_id, spec, station))
        if new:
            async_add_entities(new)

    _sync()
    entry.async_on_unload(coordinator.async_add_listener(_sync))


class BaseusSelect(BaseusEntity, SelectEntity):
    def __init__(self, coordinator: BaseusCoordinator, target_id: str, spec: dict,
                 station: bool) -> None:
        super().__init__(coordinator, target_id, station=station)
        self._key = spec["key"]
        self._attr_options = list(spec.get("options", ()))
        self._attr_translation_key = self._key
        self._attr_unique_id = f"{target_id}_{self._key}"
        if self._key in CONFIG_KEYS:
            self._attr_entity_category = EntityCategory.CONFIG

    @property
    def _control_key(self) -> str:
        return self._key

    @property
    def current_option(self) -> str | None:
        value = self.control_value
        return None if value is None else str(value)

    async def async_select_option(self, option: str) -> None:
        await self.coordinator.async_set_control(self._target_id, self._key, option)
