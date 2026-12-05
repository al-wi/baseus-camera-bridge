"""Registry of the local P2P controls exposed by the app and the integration.

Each entry maps one user-facing control onto the XM command pair the Baseus app
uses. A control is added to :data:`CONTROLS` only after it has been verified on
real hardware -- GET returns the value shown in the app, SET changes it, and a
read-back confirms it. Everything verified is documented in ``docs/PROTOCOL.md``.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .cloud import Camera, Station

Level = Literal["station", "camera"]
Platform = Literal["alarm_control_panel", "switch", "select", "number", "siren"]


def _sn(target: Camera | Station) -> str:
    return target.camera_sn if isinstance(target, Camera) else target.sn


def _channel(target: Camera | Station) -> int:
    return target.channel if isinstance(target, Camera) else 0


@dataclass(frozen=True)
class ControlSpec:
    """One control: how to read it, how to write it, and how to name it.

    ``set_cmd`` comes first because dataclass fields without a default cannot
    follow fields with one; the public field names are the ones in the docs.
    """

    key: str
    level: Level
    platform: Platform
    set_cmd: int
    get_cmd: int | None = None
    options: tuple[str, ...] = ()      # select / alarm values, as string names
    min: int | None = None             # number
    max: int | None = None             # number
    step: int = 1                      # number

    # --- request bodies ---
    def get_body(self, target) -> dict:
        return {"camera_sn": _sn(target), "channel": _channel(target)}

    def set_body(self, target, value) -> dict:
        return self.get_body(target) | {self.key: self.normalize(value)}

    # --- values ---
    def normalize(self, value):
        """Coerce an API value to the type the device expects."""
        if self.platform in ("switch", "siren"):
            return bool(value)
        if self.platform == "number":
            return int(value)
        return str(value)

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

    def parse(self, resp: dict):
        """Device JSON response -> API value."""
        return resp.get(self.key)

    def cloud_value(self, info: dict):
        """Fallback value from the cloud's ``child_info``/``device_info``."""
        return None

    def as_dict(self) -> dict:
        return {
            "key": self.key, "level": self.level, "platform": self.platform,
            "options": list(self.options), "min": self.min, "max": self.max,
            "step": self.step,
        }


def set_accepted(resp: dict) -> bool:
    """Success predicate for a SET response.

    Replaced by the exact shape verified in Phase B; until then: the envelope
    must report success and a zero code.
    """
    if not isinstance(resp, dict) or ("result" not in resp and "code" not in resp):
        return False
    ok = str(resp.get("result", "ok")).lower() in ("ok", "success", "0")
    try:
        code = int(resp.get("code", 0) or 0)
    except (TypeError, ValueError):
        return False
    return ok and code == 0


# Every control is added here once it is verified on hardware.
CONTROLS: tuple[ControlSpec, ...] = ()


def specs(platform: Platform | None = None) -> tuple[ControlSpec, ...]:
    if platform is None:
        return CONTROLS
    return tuple(s for s in CONTROLS if s.platform == platform)


def spec_for(key: str) -> ControlSpec | None:
    return next((s for s in CONTROLS if s.key == key), None)


def specs_by_cmd() -> dict[int, ControlSpec]:
    """Map every GET/SET command id to its spec (for push handling)."""
    out: dict[int, ControlSpec] = {}
    for spec in CONTROLS:
        out[spec.set_cmd] = spec
        if spec.get_cmd is not None:
            out[spec.get_cmd] = spec
    return out


__all__ = ["CONTROLS", "ControlSpec", "Platform", "Level", "set_accepted",
           "spec_for", "specs", "specs_by_cmd"]
