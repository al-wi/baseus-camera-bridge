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
from .controls import CONTROLS, spec_for
from .session import SessionError
from .station import ControlNotApplied, StationControl, StationUnavailable

API_PORT = 8780

log = logging.getLogger(__name__)


class Runtime:
    """What the API needs: settings, discovered devices, and control sessions."""

    def __init__(self, settings, instance_id: str, cameras: list[Camera],
                 stations: dict[str, StationControl], refresh):
        self.settings = settings
        self.instance_id = instance_id
        self.cameras = cameras
        self.stations = stations
        self.refresh = refresh

    def state(self) -> dict:
        stations = []
        for ctrl in self.stations.values():
            station = ctrl.station
            entry = {
                "sn": station.sn, "name": station.name, "model": station.model,
                "online": station.online,
                **station_telemetry(station.info),
                **ctrl.state(),
            }
            stations.append(entry)
        cameras = []
        for cam in self.cameras:
            ctrl = self.stations.get(cam.station_sn)
            entry = {
                "slug": cam.slug, "name": cam.name, "sn": cam.camera_sn,
                "station_sn": cam.station_sn, "channel": cam.channel,
                "model": cam.model, "online": cam.online,
                **telemetry(cam.info),
                "controls": ctrl.controls(cam) if ctrl else {},
            }
            cameras.append(entry)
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
    """Resolve a station SN or camera slug to ``(station control, target)``."""
    for ctrl in runtime.stations.values():
        if ctrl.station.sn == target:
            return ctrl, ctrl.station
    for cam in runtime.cameras:
        if cam.slug == target:
            return runtime.stations.get(cam.station_sn), cam
    return None, None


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
    ctrl, target = _lookup(runtime, str(target_name))
    if target is None:
        return _error(404, "unknown_target", f"unknown target {target_name!r}")
    spec = spec_for(str(key))
    level = "station" if isinstance(target, Station) else "camera"
    if spec is None or spec.level != level:
        return _error(404, "unknown_control", f"unknown control {key!r} for this target")
    if ctrl is None:
        return _error(503, "station_unavailable", "no station control session")

    try:
        value = await ctrl.set(spec, target, body.get("value"))
    except ValueError as err:
        return _error(400, "invalid_value", str(err))
    except StationUnavailable as err:
        return _error(503, "station_unavailable", str(err))
    except SessionError as err:
        if err.timeout:
            return _error(504, "timeout", str(err))
        return _error(502, "session_error", str(err))
    except ControlNotApplied as err:
        return _error(502, "not_applied", str(err))
    except Exception as err:  # noqa: BLE001 - never leak a traceback to the client
        log.warning("control %s on %s failed: %s", key, target_name, err)
        return _error(502, "not_applied", str(err))
    return web.json_response({"target": target_name, "control": key, "value": value})


async def _snapshot(request: web.Request) -> web.Response:
    runtime = request.app[RUNTIME_KEY]
    slug = request.match_info["slug"]
    path = runtime.settings.data_dir / "snapshots" / f"{slug}.jpg"
    if not path.is_file():
        return _error(404, "no_snapshot", f"no snapshot for {slug!r}")
    return web.FileResponse(path, headers={"Content-Type": "image/jpeg"})
