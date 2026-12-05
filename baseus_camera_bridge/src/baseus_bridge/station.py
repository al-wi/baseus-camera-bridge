"""Persistent control session for one HomeStation.

Holds a single PPPP session to the station, reconnects with backoff, polls the
station-level controls every 60 s and the camera-level ones every 900 s, and
applies SETs with a read-back so a silent rejection cannot look like success.

With ``idle_timeout`` set the session is opened on demand and closed again after
that many idle seconds -- the fallback if a persistent control session disturbs
live view or the Baseus app.
"""
from __future__ import annotations

import asyncio
import logging
import time

from .cloud import Camera, Station
from .config import Settings
from .controls import CONTROLS, ControlSpec, set_accepted, specs_by_cmd
from .session import SessionError, XmSession, connect

log = logging.getLogger(__name__)

STATION_POLL = 60.0
CAMERA_POLL = 900.0
CAMERA_POLL_STAGGER = 5.0
BACKOFF = (5.0, 10.0, 20.0, 40.0, 60.0)


class ControlNotApplied(RuntimeError):
    """The device did not end up in the requested state."""


class StationUnavailable(RuntimeError):
    """No live control session to the station."""


def station_creds(station: Station) -> dict:
    return {
        "host": station.host, "device_sn": station.sn, "p2p_password": station.p2p_password,
        "channel": 0, "camera_sn": station.sn, "is_homebase_child": False,
    }


class StationControl:
    """Control channel + cached control state for one station."""

    def __init__(self, station: Station, cameras: list[Camera], settings: Settings,
                 idle_timeout: float | None = None):
        self.station = station
        self.settings = settings
        self.idle_timeout = idle_timeout
        self.cameras: dict[str, Camera] = {c.slug: c for c in cameras}
        self.session: XmSession | None = None
        self.control_session = "connecting"
        self.last_error: str | None = None
        self.values: dict[str, dict] = {}          # target id -> {control key: value}
        self._task: asyncio.Task | None = None
        self._stopping = False
        self._lock = asyncio.Lock()
        self._idle_task: asyncio.Task | None = None
        self._next_station = 0.0
        self._next_camera: dict[str, float] = {}

    # --- lifecycle ---
    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        self._stopping = True
        for task in (self._idle_task, self._task):
            if task is not None:
                task.cancel()
        if self.session is not None:
            self.session.close()
            self.session = None

    def update_cameras(self, cameras: list[Camera]) -> None:
        self.cameras = {c.slug: c for c in cameras}

    async def _run(self) -> None:
        attempt = 0
        while not self._stopping:
            try:
                if self.idle_timeout is None:
                    self.control_session = "connecting"
                    session = await connect(station_creds(self.station),
                                            on_disconnect=self._on_disconnect)
                    session.on_push = self.on_push
                    self.session = session
                    self.control_session = "connected"
                    self.last_error = None
                attempt = 0
                await self._poll_forever()
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001 - keep retrying
                self.control_session = "error"
                self.last_error = str(err)
                log.warning("[station %s] control session: %s", self.station.sn, err)
            finally:
                if self.session is not None:
                    self.session.close()
                    self.session = None
                if self.control_session == "connected":
                    self.control_session = "error"
                    self.last_error = "session closed"
            if self._stopping:
                return
            delay = BACKOFF[min(attempt, len(BACKOFF) - 1)]
            attempt += 1
            await asyncio.sleep(delay)

    def _on_disconnect(self, _dev) -> None:
        if self.session is not None:
            self.session.dead.set()

    # --- polling ---
    async def _poll_forever(self) -> None:
        now = time.monotonic()
        self._next_station = now
        for i, slug in enumerate(self.cameras):
            self._next_camera[slug] = now + i * CAMERA_POLL_STAGGER
        while not self._stopping:
            now = time.monotonic()
            if now >= self._next_station:
                self._next_station = now + STATION_POLL
                await self._poll_station()
            for slug, cam in list(self.cameras.items()):
                if now >= self._next_camera.get(slug, 0.0):
                    self._next_camera[slug] = now + CAMERA_POLL
                    await self._poll_camera(cam)
            if self.idle_timeout is None and (self.session is None
                                              or self.session.dead.is_set()):
                return
            await asyncio.sleep(1)

    async def _poll_station(self) -> None:
        for spec in CONTROLS:
            if spec.level != "station" or spec.get_cmd is None:
                continue
            try:
                value = await self.get(spec, self.station)
            except (SessionError, StationUnavailable) as err:
                log.debug("[station %s] GET %s failed: %s", self.station.sn, spec.key, err)
                self._cloud_fallback(self.station, spec)
                continue
            if value is not None:
                self._store(self.station, spec.key, value)

    async def _poll_camera(self, cam: Camera) -> None:
        if not cam.online:
            return
        for spec in CONTROLS:
            if spec.level != "camera" or spec.get_cmd is None:
                continue
            try:
                value = await self.get(spec, cam)
            except (SessionError, StationUnavailable) as err:
                log.debug("[station %s] GET %s on %s failed: %s",
                          self.station.sn, spec.key, cam.slug, err)
                self._cloud_fallback(cam, spec)
                continue
            if value is not None:
                self._store(cam, spec.key, value)

    def _cloud_fallback(self, target, spec: ControlSpec) -> None:
        if self._target_id(target) in self.values:
            return  # keep the last known value
        value = spec.cloud_value(target.info)
        if value is not None:
            self._store(target, spec.key, value)

    # --- commands ---
    async def get(self, spec: ControlSpec, target):
        session = await self._use_session()
        resp = await session.request(spec.get_cmd, spec.get_body(target),
                                     timeout=self._timeout(spec))
        return spec.parse(resp)

    async def set(self, spec: ControlSpec, target, value):
        session = await self._use_session()
        spec.validate(value)
        wanted = spec.normalize(value)
        resp = await session.request(spec.set_cmd, spec.set_body(target, value),
                                     timeout=self._timeout(spec))
        if not set_accepted(resp):
            raise ControlNotApplied(f"device rejected {spec.key}={wanted!r}: {resp}")
        if spec.get_cmd is not None:
            read = await session.request(spec.get_cmd, spec.get_body(target),
                                         timeout=self._timeout(spec))
            parsed = spec.parse(read)
            if parsed != wanted:
                raise ControlNotApplied(
                    f"{spec.key} read back as {parsed!r}, wanted {wanted!r}")
        self._store(target, spec.key, wanted)
        if isinstance(target, Camera):
            self._next_camera[target.slug] = time.monotonic() + CAMERA_POLL
        return wanted

    async def _use_session(self) -> XmSession:
        if self.idle_timeout is None:
            return self._require_session()
        return await self.acquire()

    def _require_session(self) -> XmSession:
        if self.session is None or self.session.dead.is_set():
            raise StationUnavailable(f"no control session to {self.station.sn}")
        return self.session

    @staticmethod
    def _timeout(spec: ControlSpec) -> float:
        return 8.0 if spec.level == "station" else 15.0

    # --- push handling ---
    def on_push(self, cmd: int, obj: dict) -> None:
        spec = specs_by_cmd().get(cmd)
        if spec is None:
            log.debug("[station %s] push cmd=%s", self.station.sn, cmd)
            return
        value = spec.parse(obj)
        if value is None:
            return
        if spec.level == "station":
            self._store(self.station, spec.key, value)
            return
        cam_sn = obj.get("camera_sn")
        for cam in self.cameras.values():
            if cam.camera_sn == cam_sn:
                self._store(cam, spec.key, value)
                return

    # --- state ---
    @staticmethod
    def _target_id(target) -> str:
        return target.slug if isinstance(target, Camera) else target.sn

    def _store(self, target, key: str, value) -> None:
        self.values.setdefault(self._target_id(target), {})[key] = value

    def controls(self, target) -> dict:
        return dict(self.values.get(self._target_id(target), {}))

    def state(self) -> dict:
        return {
            "control_session": self.control_session,
            "last_error": self.last_error,
            "controls": self.controls(self.station),
        }

    # --- idle-timeout mode ---
    async def acquire(self) -> XmSession:
        """Session for on-demand use; closes itself after ``idle_timeout``."""
        async with self._lock:
            if self.session is None or self.session.dead.is_set():
                self.session = await connect(station_creds(self.station),
                                             on_disconnect=self._on_disconnect)
                self.session.on_push = self.on_push
                self.control_session = "connected"
                self.last_error = None
            if self._idle_task is not None:
                self._idle_task.cancel()
            self._idle_task = asyncio.create_task(self._idle_close())
            return self.session

    async def _idle_close(self) -> None:
        try:
            await asyncio.sleep(self.idle_timeout or 20.0)
        except asyncio.CancelledError:
            return
        async with self._lock:
            if self.session is not None:
                self.session.close()
                self.session = None
                self.control_session = "error"
                self.last_error = "idle timeout"
