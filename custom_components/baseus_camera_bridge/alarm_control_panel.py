"""Alarm panel platform: the security mode control, if it is a scene/arm mode."""
from __future__ import annotations

from homeassistant.components.alarm_control_panel import (
    AlarmControlPanelEntity,
    AlarmControlPanelEntityFeature,
    AlarmControlPanelState,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import BaseusCoordinator
from .entity import BaseusEntity, control_targets

PLATFORM = "alarm_control_panel"

MODE_TO_STATE = {
    "home": AlarmControlPanelState.ARMED_HOME,
    "away": AlarmControlPanelState.ARMED_AWAY,
    "disarmed": AlarmControlPanelState.DISARMED,
    "custom": AlarmControlPanelState.ARMED_CUSTOM_BYPASS,
}
STATE_TO_MODE = {state: mode for mode, state in MODE_TO_STATE.items()}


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
                new.append(BaseusAlarmPanel(coordinator, target_id, spec, station))
        if new:
            async_add_entities(new)

    _sync()
    entry.async_on_unload(coordinator.async_add_listener(_sync))


class BaseusAlarmPanel(BaseusEntity, AlarmControlPanelEntity):
    _attr_code_arm_required = False

    def __init__(self, coordinator: BaseusCoordinator, target_id: str, spec: dict,
                 station: bool) -> None:
        super().__init__(coordinator, target_id, station=station)
        self._key = spec["key"]
        self._attr_translation_key = self._key
        self._attr_unique_id = f"{target_id}_{self._key}"
        features = (AlarmControlPanelEntityFeature.ARM_HOME
                    | AlarmControlPanelEntityFeature.ARM_AWAY)
        if "custom" in spec.get("options", ()):
            features |= AlarmControlPanelEntityFeature.ARM_CUSTOM_BYPASS
        self._attr_supported_features = features

    @property
    def _control_key(self) -> str:
        return self._key

    @property
    def alarm_state(self) -> AlarmControlPanelState | None:
        value = self.control_value
        if value is None:
            return None
        return MODE_TO_STATE.get(str(value))

    @property
    def extra_state_attributes(self) -> dict:
        return {"baseus_mode": self.control_value}

    async def async_alarm_arm_home(self, code: str | None = None) -> None:
        await self._set("home")

    async def async_alarm_arm_away(self, code: str | None = None) -> None:
        await self._set("away")

    async def async_alarm_disarm(self, code: str | None = None) -> None:
        await self._set("disarmed")

    async def async_alarm_arm_custom_bypass(self, code: str | None = None) -> None:
        await self._set("custom")

    async def _set(self, mode: str) -> None:
        await self.coordinator.async_set_control(self._target_id, self._key, mode)
