"""Tests for the local HTTP API."""
from __future__ import annotations

from pathlib import Path

import pytest

from baseus_bridge import api as api_mod
from baseus_bridge.api import Runtime, build_app
from baseus_bridge.cloud import Camera, Station
from baseus_bridge.config import Settings
from baseus_bridge.control import ControlNotApplied, ControlService, ControlUnavailable
from baseus_bridge.controls import ControlSpec
from baseus_bridge.snapshot import SnapshotError

AUTH = {"Authorization": "Bearer tok"}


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
    """Stand-in for ControlService with the same control surface."""

    def __init__(self, cameras: list[Camera]) -> None:
        self.cameras = cameras
        self.values: dict[str, dict] = {}
        self.motion_jpeg: bytes | None = None
        self.mode = "ok"
        self.link = "connected"
        self.last_error: str | None = None

    def state(self) -> dict:
        return {"control_session": self.link, "last_error": self.last_error}

    def controls(self, camera: Camera) -> dict:
        return dict(self.values.get(camera.slug, {}))

    def device_state(self, camera: Camera) -> dict:
        return dict(camera.info or {})

    def motion_events(self, camera: Camera) -> list[dict]:
        return []

    def motion_image(self, camera: Camera, event_id: str | None) -> bytes | None:
        return self.motion_jpeg

    def seed(self, stations, cameras) -> None:
        self.cameras = cameras

    async def set(self, camera: Camera, spec: ControlSpec, value):
        if self.mode == "unavailable":
            raise ControlUnavailable("not connected to the Baseus MQTT broker")
        if self.mode == "not_applied":
            raise ControlNotApplied("light_status read back as False, wanted True")
        spec.validate(value)
        normalized = spec.denormalize(spec.normalize(value))
        self.values.setdefault(camera.slug, {})[spec.key] = normalized
        return normalized


@pytest.fixture
def runtime(tmp_path):
    station = Station(sn="BASE", name="Home", model="H1", host="10.0.0.2",
                      p2p_password="pw")
    camera = Camera(name="Front door", slug="front-door", host="10.0.0.2",
                    device_sn="BASE", p2p_password="pw", channel=0,
                    camera_sn="CAM1", station_sn="BASE", is_homebase_child=True,
                    info={"camera_on": 1, "PIR": {"pir_state": 1, "pir_sen": 78}})

    async def refresh() -> None:
        return None

    settings = make_settings(data_dir=tmp_path, runtime_dir=tmp_path)
    control = FakeControl([camera])
    return Runtime(settings, "iid", [camera], [station], control, refresh)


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
    assert [s["key"] for s in body["control_specs"]] == [
        "security_mode", "camera_on", "motion_detection", "motion_sensitivity",
        "status_led", "night_vision", "siren", "spotlight",
        "spotlight_brightness", "speaker_volume",
    ]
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


async def test_control_unavailable(aiohttp_client, runtime):
    runtime.control.mode = "unavailable"
    client = await aiohttp_client(build_app(runtime))
    resp = await client.post("/api/controls", headers=AUTH,
                             json={"target": "front-door", "control": "status_led",
                                   "value": True})
    assert resp.status == 503
    assert (await resp.json())["error"] == "control_unavailable"


async def test_not_applied(aiohttp_client, runtime):
    runtime.control.mode = "not_applied"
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


async def test_select_value_round_trip(aiohttp_client, runtime):
    client = await aiohttp_client(build_app(runtime))
    resp = await client.post("/api/controls", headers=AUTH,
                             json={"target": "front-door", "control": "night_vision",
                                   "value": "turn_off"})
    assert resp.status == 200
    assert (await resp.json())["value"] == "turn_off"


async def test_snapshot_missing(aiohttp_client, runtime):
    client = await aiohttp_client(build_app(runtime))
    resp = await client.get("/api/cameras/front-door/snapshot", headers=AUTH)
    assert resp.status == 404


async def test_snapshot_served(aiohttp_client, runtime):
    snapshots = runtime.settings.data_dir / "snapshots"
    snapshots.mkdir(parents=True, exist_ok=True)
    (snapshots / "front-door.jpg").write_bytes(b"\xff\xd8\xff\xe0jpeg")
    client = await aiohttp_client(build_app(runtime))
    path = "/api/cameras/front-door/snapshot"
    assert (await client.get(path)).status == 401
    wrong_auth = {"Authorization": "Bearer wrong"}
    assert (await client.get(path, headers=wrong_auth)).status == 401
    resp = await client.get(path, headers=AUTH)
    assert resp.status == 200
    assert resp.headers["Content-Type"] == "image/jpeg"
    assert await resp.read() == b"\xff\xd8\xff\xe0jpeg"


async def test_live_snapshot_requires_auth_and_a_camera(aiohttp_client, runtime):
    client = await aiohttp_client(build_app(runtime))
    path = "/api/cameras/front-door/snapshot"
    assert (await client.post(path)).status == 401
    assert (await client.post(path, headers={"Authorization": "Bearer wrong"})).status == 401
    for slug in ("missing", "BASE"):
        resp = await client.post(f"/api/cameras/{slug}/snapshot", headers=AUTH)
        assert resp.status == 404
        assert (await resp.json())["error"] == "unknown_target"


@pytest.mark.parametrize(("failure", "status", "code"), [
    (None, 200, None),
    (TimeoutError(), 504, "snapshot_timeout"),
    (SnapshotError("stream closed"), 502, "snapshot_failed"),
])
async def test_live_snapshot_does_not_use_cached_images(
    aiohttp_client, runtime, monkeypatch, failure, status, code,
):
    cache = runtime.settings.data_dir / "snapshots"
    cache.mkdir()
    (cache / "front-door.jpg").write_bytes(b"\xff\xd8old")
    runtime.control.motion_jpeg = b"\xff\xd8old_motion"

    async def capture(settings, slug):
        if failure is not None:
            raise failure
        return b"\xff\xd8live"

    monkeypatch.setattr(api_mod, "capture_live_snapshot", capture)
    client = await aiohttp_client(build_app(runtime))
    async with client.post("/api/cameras/front-door/snapshot", headers=AUTH) as resp:
        assert resp.status == status
        if code is None:
            assert resp.content_type == "image/jpeg"
            assert await resp.read() == b"\xff\xd8live"
        else:
            assert (await resp.json())["error"] == code


async def test_refresh_requires_a_token(aiohttp_client, runtime):
    client = await aiohttp_client(build_app(runtime))
    assert (await client.post("/api/refresh")).status == 401
    assert (await client.post("/api/refresh", headers=AUTH)).status == 202


async def test_failed_or_out_of_order_motion_never_returns_another_thumbnail(
    aiohttp_client, runtime, monkeypatch,
):
    camera = runtime.cameras[0]
    control = runtime.control = ControlService(runtime.settings, runtime.stations, [camera])

    async def download(url):
        return b"\xff\xd8first" if url == "first" else None

    monkeypatch.setattr(control, "_download", download)
    await control._store_event(camera, {"thumb_url": "first", "thumb_create": 1000})
    await control._store_event(camera, {"thumb_url": "failed", "thumb_create": 2000})
    await control._store_event(camera, {"thumb_url": "first", "thumb_create": 500})
    client = await aiohttp_client(build_app(runtime))
    state = await (await client.get("/api/state", headers=AUTH)).json()
    first, failed, older = state["cameras"][0]["motion_events"]
    assert state["cameras"][0]["last_event"] == failed
    assert [(event["at"], event["has_image"]) for event in (first, failed, older)] == [
        (1.0, True), (2.0, False), (0.5, True),
    ]

    path = "/api/cameras/front-door/event.jpg"
    first_path = f"{path}?id={first['id']}"
    assert (await client.get(first_path)).status == 401
    resp = await client.get(first_path, headers=AUTH)
    assert resp.status == 200
    assert resp.content_type == "image/jpeg"
    assert await resp.read() == b"\xff\xd8first"
    for missing in (path, f"{path}?id={failed['id']}", f"{path}?id=unknown"):
        assert (await client.get(missing, headers=AUTH)).status == 404
    wrong_camera = f"/api/cameras/BASE/event.jpg?id={first['id']}"
    assert (await client.get(wrong_camera, headers=AUTH)).status == 404


async def test_event_image_missing(aiohttp_client, runtime):
    # A previous release may have left its last thumbnail on disk.
    events = runtime.settings.data_dir / "events"
    events.mkdir()
    (events / "front-door.jpg").write_bytes(b"\xff\xd8old")
    client = await aiohttp_client(build_app(runtime))
    resp = await client.get("/api/cameras/front-door/event.jpg")
    assert resp.status == 401
    resp = await client.get("/api/cameras/front-door/event.jpg", headers=AUTH)
    assert resp.status == 404
