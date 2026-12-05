"""Tests for the local HTTP API."""
from __future__ import annotations

from pathlib import Path

import pytest

from baseus_bridge import api as api_mod
from baseus_bridge.api import Runtime, build_app
from baseus_bridge.cloud import Camera, Station
from baseus_bridge.config import Settings
from baseus_bridge.controls import ControlSpec
from baseus_bridge.session import SessionError
from baseus_bridge.station import ControlNotApplied, StationUnavailable

AUTH = {"Authorization": "Bearer tok"}
SPEC = ControlSpec(key="status_led", level="camera", platform="switch",
                   set_cmd=329, get_cmd=328)


def make_settings(**overrides) -> Settings:
    values = {
        "account": "a", "password": "p", "region": "AUTO", "country_code": "1",
        "stream_quality": "hd", "always_on": False, "start_timeout": 60,
        "close_after": 30, "rtsp_port": 8554, "webrtc_port": 8889, "hls_port": 8888,
        "rtsp_username": "", "rtsp_password": "", "api_token": "tok",
        "log_level": "info", "data_dir": Path("/data"), "runtime_dir": Path("/run"),
    }
    values.update(overrides)
    return Settings(**values)


class FakeControl:
    """Stand-in for StationControl with the same control surface."""

    def __init__(self, station: Station, cameras: list[Camera]) -> None:
        self.station = station
        self.cameras = {c.slug: c for c in cameras}
        self.values: dict[str, dict] = {}
        self.mode = "ok"
        self.control_session = "connected"
        self.last_error: str | None = None

    def state(self) -> dict:
        return {
            "control_session": self.control_session,
            "last_error": self.last_error,
            "controls": self.values.get(self.station.sn, {}),
        }

    def controls(self, target) -> dict:
        return dict(self.values.get(target.slug, {}))

    def update_cameras(self, cameras: list[Camera]) -> None:
        self.cameras = {c.slug: c for c in cameras}

    async def set(self, spec: ControlSpec, target, value):
        if self.mode == "unavailable":
            raise StationUnavailable("no control session to BASE")
        if self.mode == "timeout":
            raise SessionError(f"cmd {spec.set_cmd} timeout", timeout=True)
        if self.mode == "not_applied":
            raise ControlNotApplied("status_led read back as False, wanted True")
        spec.validate(value)
        normalized = spec.normalize(value)
        self.values.setdefault(target.slug, {})[spec.key] = normalized
        return normalized


@pytest.fixture(autouse=True)
def _register_spec(monkeypatch):
    monkeypatch.setattr(api_mod, "spec_for",
                        lambda key: SPEC if key == "status_led" else None)


@pytest.fixture
def runtime(tmp_path):
    station = Station(sn="BASE", name="Home", model="H1", host="10.0.0.2",
                      p2p_password="pw")
    camera = Camera(name="Front door", slug="front-door", host="10.0.0.2",
                    device_sn="BASE", p2p_password="pw", channel=0,
                    camera_sn="CAM1", station_sn="BASE", is_homebase_child=True)

    async def refresh() -> None:
        return None

    settings = make_settings(data_dir=tmp_path, runtime_dir=tmp_path)
    control = FakeControl(station, [camera])
    return Runtime(settings, "iid", [camera], {"BASE": control}, refresh)


async def test_health_needs_no_auth(aiohttp_client, runtime):
    client = await aiohttp_client(build_app(runtime))
    resp = await client.get("/api/health")
    assert resp.status == 200
    assert await resp.json() == {"status": "ok", "version": api_mod.__version__,
                                 "instance_id": "iid"}


async def test_state_requires_a_token(aiohttp_client, runtime):
    client = await aiohttp_client(build_app(runtime))
    resp = await client.get("/api/state")
    assert resp.status == 401
    assert (await resp.json())["error"] == "unauthorized"

    resp = await client.get("/api/state", headers=AUTH)
    assert resp.status == 200
    body = await resp.json()
    assert body["instance_id"] == "iid"
    assert body["rtsp"]["port"] == 8554
    assert [c["slug"] for c in body["cameras"]] == ["front-door"]
    assert body["stations"][0]["control_session"] == "connected"


async def test_unknown_target(aiohttp_client, runtime):
    client = await aiohttp_client(build_app(runtime))
    resp = await client.post("/api/controls", headers=AUTH,
                             json={"target": "nope", "control": "status_led", "value": True})
    assert resp.status == 404
    assert (await resp.json())["error"] == "unknown_target"


async def test_unknown_control(aiohttp_client, runtime):
    client = await aiohttp_client(build_app(runtime))
    resp = await client.post("/api/controls", headers=AUTH,
                             json={"target": "front-door", "control": "nope", "value": True})
    assert resp.status == 404
    assert (await resp.json())["error"] == "unknown_control"


async def test_control_level_must_match_the_target(aiohttp_client, runtime):
    client = await aiohttp_client(build_app(runtime))
    resp = await client.post("/api/controls", headers=AUTH,
                             json={"target": "BASE", "control": "status_led", "value": True})
    assert resp.status == 404
    assert (await resp.json())["error"] == "unknown_control"


async def test_invalid_value(aiohttp_client, runtime):
    client = await aiohttp_client(build_app(runtime))
    resp = await client.post("/api/controls", headers=AUTH,
                             json={"target": "front-door", "control": "status_led",
                                   "value": "yes"})
    assert resp.status == 400
    assert (await resp.json())["error"] == "invalid_value"


async def test_station_unavailable(aiohttp_client, runtime):
    runtime.stations["BASE"].mode = "unavailable"
    client = await aiohttp_client(build_app(runtime))
    resp = await client.post("/api/controls", headers=AUTH,
                             json={"target": "front-door", "control": "status_led",
                                   "value": True})
    assert resp.status == 503
    assert (await resp.json())["error"] == "station_unavailable"


async def test_timeout(aiohttp_client, runtime):
    runtime.stations["BASE"].mode = "timeout"
    client = await aiohttp_client(build_app(runtime))
    resp = await client.post("/api/controls", headers=AUTH,
                             json={"target": "front-door", "control": "status_led",
                                   "value": True})
    assert resp.status == 504
    assert (await resp.json())["error"] == "timeout"


async def test_not_applied(aiohttp_client, runtime):
    runtime.stations["BASE"].mode = "not_applied"
    client = await aiohttp_client(build_app(runtime))
    resp = await client.post("/api/controls", headers=AUTH,
                             json={"target": "front-door", "control": "status_led",
                                   "value": True})
    assert resp.status == 502
    assert (await resp.json())["error"] == "not_applied"


async def test_success_shows_up_in_state(aiohttp_client, runtime):
    client = await aiohttp_client(build_app(runtime))
    resp = await client.post("/api/controls", headers=AUTH,
                             json={"target": "front-door", "control": "status_led",
                                   "value": True})
    assert resp.status == 200
    assert await resp.json() == {"target": "front-door", "control": "status_led",
                                 "value": True}

    state = await (await client.get("/api/state", headers=AUTH)).json()
    assert state["cameras"][0]["controls"] == {"status_led": True}


async def test_snapshot_missing(aiohttp_client, runtime):
    client = await aiohttp_client(build_app(runtime))
    resp = await client.get("/api/cameras/front-door/snapshot")
    assert resp.status == 404


async def test_snapshot_served(aiohttp_client, runtime):
    snapshots = runtime.settings.data_dir / "snapshots"
    snapshots.mkdir(parents=True, exist_ok=True)
    (snapshots / "front-door.jpg").write_bytes(b"\xff\xd8\xff\xe0jpeg")
    client = await aiohttp_client(build_app(runtime))
    resp = await client.get("/api/cameras/front-door/snapshot")
    assert resp.status == 200
    assert resp.headers["Content-Type"] == "image/jpeg"
    assert await resp.read() == b"\xff\xd8\xff\xe0jpeg"


async def test_refresh_requires_a_token(aiohttp_client, runtime):
    client = await aiohttp_client(build_app(runtime))
    assert (await client.post("/api/refresh")).status == 401
    assert (await client.post("/api/refresh", headers=AUTH)).status == 202
