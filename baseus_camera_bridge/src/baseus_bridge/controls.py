"""Registry of the device controls, and how each maps onto an MQTT message.

Every entry was verified against the user's own HomeStation: the message below
was published, the device answered ``AppControlReply`` echoing the new value,
and a ``DeviceProperty`` notification (and the cloud's ``child_info``) agreed.
See ``docs/PROTOCOL.md`` for the evidence.

The device state lives in one flat JSON object per device, in exactly the shape
the device and the cloud use, e.g.::

    {"camera_on": 1, "light_status": 0, "NightVisionMode": 0,
     "PIR": {"pir_state": 1, "pir_sen": 78},
     "scene_mode": {"mode": 0, "status": 3, "plan": []},
     "alert_voice": 0}

``path`` says where a control's value sits in that object; ``payload`` builds
the message from the same object, so a control that shares an object with
another (``PIR``, ``scene_mode``) preserves its sibling fields.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Level = Literal["camera"]
Platform = Literal["alarm_control_panel", "switch", "select", "number", "siren"]


@dataclass(frozen=True)
class ControlSpec:
    key: str
    level: Level
    platform: Platform
    path: tuple[str, ...]              # where the value lives in the device state
    options: tuple[str, ...] = ()      # select / alarm values, as string names
    option_values: tuple[int, ...] = ()  # the device's numbers for those names
    min: int | None = None             # number
    max: int | None = None             # number
    step: int = 1                      # number
    on_value: int = 1                  # switch: the device value for "on"
    off_value: int = 0                 # switch: the device value for "off"
    action_id: str = ""                # send as AppAction with this id
    extra: tuple[tuple[str, int], ...] = ()  # fixed fields the device needs too
    default: bool | int | str | None = None  # value before the device reports one
    alt_path: tuple[str, ...] = ()     # the same value under another device key

    # --- values ---
    def normalize(self, value) -> int:
        """API value -> the number the device expects."""
        if self.platform in ("switch", "siren"):
            return self.on_value if value else self.off_value
        if self.platform == "number":
            return int(value)
        return self.option_values[self.options.index(str(value))]

    def denormalize(self, raw):
        """Device value -> API value."""
        if raw is None:
            return None
        if self.platform in ("switch", "siren"):
            if raw == self.on_value:
                return True
            if raw == self.off_value:
                return False
            return None
        if self.platform == "number":
            try:
                return int(raw)
            except (TypeError, ValueError):
                return None
        try:
            return self.options[self.option_values.index(int(raw))]
        except (ValueError, IndexError):
            return None

    def validate(self, value) -> None:
        if self.platform in ("switch", "siren"):
            if not isinstance(value, bool):
                raise ValueError(f"{self.key} expects true/false")
            return
        if self.platform == "number":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{self.key} expects a number")
            if self.min is not None and value < self.min:
                raise ValueError(f"{self.key} must be >= {self.min}")
            if self.max is not None and value > self.max:
                raise ValueError(f"{self.key} must be <= {self.max}")
            return
        if value not in self.options:
            raise ValueError(f"{self.key} must be one of {', '.join(self.options)}")

    # --- device state <-> message ---
    @staticmethod
    def _lookup(state: dict, path: tuple[str, ...]) -> tuple[bool, object]:
        node: object = state
        for part in path:
            if not isinstance(node, dict) or part not in node:
                return False, None
            node = node[part]
        return True, node

    def parse(self, state: dict):
        """Read the control out of a device state / notification payload."""
        found, node = self._lookup(state, self.path)
        if not found and self.alt_path:
            found, node = self._lookup(state, self.alt_path)
        return self.denormalize(node) if found else None

    def payload(self, value, state: dict) -> dict:
        """Build the AppControl payload, keeping sibling fields of the object."""
        device_value = self.normalize(value)
        if len(self.path) == 1:
            return {**dict(self.extra), self.path[0]: device_value}
        head, field = self.path[0], self.path[-1]
        obj = dict(state.get(head) or {})
        obj[field] = device_value
        return {head: obj}

    def as_dict(self) -> dict:
        return {
            "key": self.key, "level": self.level, "platform": self.platform,
            "options": list(self.options), "min": self.min, "max": self.max,
            "step": self.step,
        }


# Verified on hardware: HomeStation H1 (S1UA00) + N1 Plus cameras (S0ST00).
CONTROLS: tuple[ControlSpec, ...] = (
    ControlSpec(
        "security_mode", "camera", "alarm_control_panel", ("scene_mode", "mode"),
        options=("home", "away", "disarmed"), option_values=(0, 1, 2),
    ),
    ControlSpec("camera_on", "camera", "switch", ("camera_on",)),
    ControlSpec("motion_detection", "camera", "switch", ("PIR", "pir_state")),
    ControlSpec(
        "motion_sensitivity", "camera", "number", ("PIR", "pir_sen"),
        min=0, max=100, step=1,
    ),
    ControlSpec("status_led", "camera", "switch", ("light_status",)),
    ControlSpec(
        "night_vision", "camera", "select", ("NightVisionMode",),
        options=("b_w_night_vision", "spotlight_night_vision", "turn_off"),
        option_values=(0, 1, 2),
    ),
    ControlSpec("siren", "camera", "switch", ("alert_voice",)),
    # The app's live-view spotlight button: AppAction/VisualSwitch, 5 = on,
    # 6 = off, and it always sends a brightness with it.
    ControlSpec(
        "spotlight", "camera", "switch", ("vision_state",),
        on_value=5, off_value=6, action_id="VisualSwitch",
        extra=(("spotlight_bri", 50),), default=False,
    ),
    # The app's spotlight settings slider: AppControl {"SpotlightBrightness": n}
    # (msgType 10042). The device reports the same value as spotlight_bri.
    ControlSpec(
        "spotlight_brightness", "camera", "number", ("SpotlightBrightness",),
        min=1, max=100, step=1, alt_path=("spotlight_bri",), default=50,
    ),
    # The app's audio settings slider: AppControl {"speaker_vol": n} (10015).
    ControlSpec("speaker_volume", "camera", "number", ("speaker_vol",),
                min=0, max=100, step=1),
)


def specs(platform: Platform | None = None) -> tuple[ControlSpec, ...]:
    if platform is None:
        return CONTROLS
    return tuple(s for s in CONTROLS if s.platform == platform)


def spec_for(key: str) -> ControlSpec | None:
    return next((s for s in CONTROLS if s.key == key), None)


def state_for(spec: ControlSpec, state: dict):
    """Convenience wrapper so callers do not need to know about ``parse``."""
    return spec.parse(state)


__all__ = ["CONTROLS", "ControlSpec", "Level", "Platform", "spec_for", "specs",
           "state_for"]
