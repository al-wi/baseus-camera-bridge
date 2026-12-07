"""Local HTTP API on port 8780, consumed by the companion HA integration.

Everything except ``/api/health`` requires ``Authorization: Bearer <api_token>``.
The token lives in ``/data/api_token`` (app) or ``./data/api_token`` (dev) unless
the app option ``api_token`` sets it explicitly.
"""
from __future__ import annotations

import logging

from aiohttp import web

from . import __version__
from .cloud import Camera, Station, station_telemetry, telemetry
from .control import ControlNotApplied, ControlService, ControlUnavailable
from .controls import CONTROLS, spec_for
from .mqtt import MqttError
from .snapshot import SnapshotError, capture_live_snapshot

API_PORT = 8780

log = logging.getLogger(__name__)


class Runtime:
    """What the API needs: settings, discovered devices, and the control link."""

    def __init__(self, settings, instance_id: str, cameras: list[Camera],
                 stations: list[Station], control: ControlService, refresh):
        self.settings = settings
        self.instance_id = instance_id
        self.cameras = cameras
        self.stations = stations
        self.control = control
        self.refresh = refresh

    def state(self) -> dict:
        link = self.control.state()
        stations = [
            {
                "sn": station.sn, "name": station.name, "model": station.model,
                "online": station.online,
                **station_telemetry(station.info),
                **link,
                "controls": {},
            }
            for station in self.stations
        ]
        cameras = []
        for cam in self.cameras:
            events = self.control.motion_events(cam)
            cameras.append({
                "slug": cam.slug, "name": cam.name, "sn": cam.camera_sn,
                "station_sn": cam.station_sn, "channel": cam.channel,
                "model": cam.model, "online": cam.online,
                **telemetry({**(cam.info or {}), **self.control.device_state(cam)}),
                "controls": self.control.controls(cam),
                "motion_events": events,
                "last_event": max(reversed(events), key=lambda event: event["at"], default=None),
            })
        return {
            "version": __version__,
            "instance_id": self.instance_id,
            "rtsp": {
                "port": self.settings.rtsp_port,
                "username": self.settings.rtsp_username,
                "password": self.settings.rtsp_password,
            },
            "control_specs": [s.as_dict() for s in CONTROLS],
            "stations": stations,
            "cameras": cameras,
        }


def _lookup(runtime: Runtime, target: str):
    """Resolve a camera slug (or a station SN) to its control target."""
    for cam in runtime.cameras:
        if cam.slug == target:
            return cam
    for station in runtime.stations:
        if station.sn == target:
            return station
    return None


def _authorized(request: web.Request) -> bool:
    token = request.app[RUNTIME_KEY].settings.api_token
    return bool(token) and request.headers.get("Authorization") == f"Bearer {token}"


def _unauthorized() -> web.Response:
    return web.json_response({"error": "unauthorized"}, status=401)


def _error(status: int, code: str, message: str = "") -> web.Response:
    return web.json_response({"error": code, "message": message}, status=status)


RUNTIME_KEY = web.AppKey("runtime", Runtime)


def build_app(runtime: Runtime) -> web.Application:
    app = web.Application()
    app[RUNTIME_KEY] = runtime
    app.router.add_get("/api/health", _health)
    app.router.add_get("/api/state", _state)
    app.router.add_post("/api/controls", _controls)
    app.router.add_post("/api/refresh", _refresh)
    app.router.add_get("/api/cameras/{slug}/snapshot", _snapshot)
    app.router.add_post("/api/cameras/{slug}/snapshot", _live_snapshot)
    app.router.add_get("/api/cameras/{slug}/event.jpg", _event_image)
    return app


async def _health(request: web.Request) -> web.Response:
    runtime = request.app[RUNTIME_KEY]
    return web.json_response({
        "status": "ok", "version": __version__, "instance_id": runtime.instance_id,
    })


async def _state(request: web.Request) -> web.Response:
    if not _authorized(request):
        return _unauthorized()
    return web.json_response(request.app[RUNTIME_KEY].state())


async def _refresh(request: web.Request) -> web.Response:
    if not _authorized(request):
        return _unauthorized()
    await request.app[RUNTIME_KEY].refresh()
    return web.json_response({"status": "accepted"}, status=202)


async def _controls(request: web.Request) -> web.Response:
    if not _authorized(request):
        return _unauthorized()
    runtime = request.app[RUNTIME_KEY]
    try:
        body = await request.json()
    except ValueError:
        return _error(400, "invalid_value", "body must be JSON")
    if not isinstance(body, dict):
        return _error(400, "invalid_value", "body must be a JSON object")

    target_name = body.get("target")
    key = body.get("control")
    target = _lookup(runtime, str(target_name))
    if target is None:
        return _error(404, "unknown_target", f"unknown target {target_name!r}")
    spec = spec_for(str(key))
    if spec is None or not isinstance(target, Camera) or spec.level != "camera":
        return _error(404, "unknown_control", f"unknown control {key!r} for this target")

    try:
        value = await runtime.control.set(target, spec, body.get("value"))
    except ValueError as err:
        return _error(400, "invalid_value", str(err))
    except ControlUnavailable as err:
        return _error(503, "control_unavailable", str(err))
    except MqttError as err:
        return _error(503, "control_unavailable", str(err))
    except ControlNotApplied as err:
        return _error(502, "not_applied", str(err))
    except Exception as err:  # noqa: BLE001 - never leak a traceback to the client
        log.warning("control %s on %s failed: %s", key, target_name, err)
        return _error(502, "not_applied", str(err))
    return web.json_response({"target": target_name, "control": key, "value": value})


async def _event_image(request: web.Request) -> web.Response:
    """Serve the specified motion thumbnail or the latest event's thumbnail."""
    if not _authorized(request):
        return _unauthorized()
    runtime = request.app[RUNTIME_KEY]
    slug = request.match_info["slug"]
    camera = _lookup(runtime, slug)
    if not isinstance(camera, Camera):
        return _error(404, "unknown_target", f"unknown camera {slug!r}")
    image = runtime.control.motion_image(camera, request.query.get("id"))
    if not image:
        return _error(404, "no_event", f"no motion event image for {slug!r}")
    return web.Response(body=image, content_type="image/jpeg")


async def _snapshot(request: web.Request) -> web.Response:
    if not _authorized(request):
        return _unauthorized()
    runtime = request.app[RUNTIME_KEY]
    slug = request.match_info["slug"]
    path = runtime.settings.data_dir / "snapshots" / f"{slug}.jpg"
    if not path.is_file():
        return _error(404, "no_snapshot", f"no snapshot for {slug!r}")
    return web.FileResponse(path, headers={"Content-Type": "image/jpeg"})


async def _live_snapshot(request: web.Request) -> web.Response:
    if not _authorized(request):
        return _unauthorized()
    runtime = request.app[RUNTIME_KEY]
    slug = request.match_info["slug"]
    camera = _lookup(runtime, slug)
    if not isinstance(camera, Camera):
        return _error(404, "unknown_target", f"unknown camera {slug!r}")

    try:
        jpeg = await capture_live_snapshot(runtime.settings, camera.slug)
    except TimeoutError:
        return _error(504, "snapshot_timeout", "Timed out waiting for a live camera frame")
    except SnapshotError as err:
        log.warning("Live snapshot for %s failed: %s", camera.slug, err)
        return _error(502, "snapshot_failed", "Could not capture a live camera frame")
    return web.Response(body=jpeg, content_type="image/jpeg")
