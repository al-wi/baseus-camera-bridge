"""Control service: writes and reads device state over Baseus's MQTT broker.

One MQTT client serves the whole account. State per device is the flat JSON
object the device itself uses (``camera_on``, ``PIR``, ``light_status``,
``NightVisionMode``, ``scene_mode``, ``alert_voice``), seeded from the cloud's
``child_info`` and kept fresh by ``DeviceProperty`` notifications.

Writing a setting is three steps, all of them load-bearing:

  1. Wake the camera. Battery cameras sleep; without a ``WatchDevice`` wake a
     command is accepted by nobody and never answered.
  2. Publish the ``AppControl`` message for the camera's SN.
  3. Wait for ``AppControlReply`` with our sequence number. It carries the
     value the device actually applied, which is the read-back.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from uuid import uuid4, uuid5

import aiohttp

from .cloud import Camera, Station
from .config import Settings
from .controls import CONTROLS, ControlSpec
from .mqtt import BaseusMqtt, MqttError, MqttParams, fetch_params

log = logging.getLogger(__name__)

WAKE_WAIT = 15.0       # a sleeping camera can take this long to report in
WAKE_FRESH = 45.0      # a device seen this recently does not need a wake
MOTION_HISTORY_SIZE = 16  # per camera, evict the oldest published event first
MAX_THUMBNAIL_BYTES = 512 * 1024
EVENT_TIMEOUT = 15.0   # the thumbnail URL is a pre-signed S3 GET (30 min)
# The first write after a long idle has to survive the wake: measured 20-25 s
# on an N1 Plus, so the reply window has to be wider than the wait.
REPLY_TIMEOUT = 30.0


class ControlNotApplied(RuntimeError):
    """The device refused the write, or applied something else."""


class ControlUnavailable(RuntimeError):
    """No control link (MQTT) to the Baseus broker."""


class ControlService:
    """MQTT control link + cached device state for every camera."""

    def __init__(self, settings: Settings, stations: list[Station],
                 cameras: list[Camera], cloud=None):
        self.settings = settings
        self.cloud = cloud
        self.stations = {s.sn: s for s in stations}
        self.cameras = {c.slug: c for c in cameras}
        self.client: BaseusMqtt | None = None
        self.link = "connecting"
        self.last_error: str | None = None
        self._device_state: dict[str, dict] = {}
        self._last_seen: dict[str, float] = {}
        self._pending: dict[int, asyncio.Future] = {}
        self._events: dict[str, asyncio.Event] = {}
        self._motion_namespace = uuid4()
        self._pending_motion: set[str] = set()
        self._motion: dict[str, OrderedDict[str, tuple[dict, bytes | None]]] = {}
        self._lock = asyncio.Lock()
        self.seed(stations, cameras)

    # --- lifecycle ---
    def seed(self, stations: list[Station], cameras: list[Camera]) -> None:
        """(Re)seed device state from the cloud's device list.

        Live MQTT values win: the cloud snapshot can be older than the last
        ``DeviceProperty`` notification, so only unknown keys are filled in.
        """
        self.stations = {s.sn: s for s in stations}
        self.cameras = {c.slug: c for c in cameras}
        for cam in cameras:
            state = self._device_state.setdefault(cam.camera_sn, {})
            for key, value in (cam.info or {}).items():
                state.setdefault(key, value)

    async def start(self) -> None:
        """Fetch the broker endpoint and connect. Failures are reported, not fatal."""
        try:
            params: MqttParams = await asyncio.to_thread(self._fetch_params)
        except Exception as err:  # noqa: BLE001 - the app keeps serving video
            self.link = "error"
            self.last_error = f"mqtt parameters: {err}"
            log.warning("control link unavailable: %s", err)
            return
        self.client = BaseusMqtt(params, loop=asyncio.get_running_loop(),
                                 on_message=self._on_message)
        self.client.start()
        if not await asyncio.to_thread(self.client.wait_connected):
            self.link = "error"
            self.last_error = f"cannot connect to {params.url}"
            log.warning("control link unavailable: %s", self.last_error)
            return
        self.link = "connected"
        self.last_error = None
        log.info("control link up via %s", params.url)

    def _fetch_params(self) -> MqttParams:
        from .cloud import BaseusCloud

        cloud = self.cloud
        if cloud is None:
            cloud = BaseusCloud(self.settings.account, self.settings.password,
                                self.settings.region, self.settings.country_code)
        if not cloud.token:
            cloud.login()
        return fetch_params(cloud)

    async def stop(self) -> None:
        if self.client is not None:
            await asyncio.to_thread(self.client.stop)
            self.client = None
        self.link = "error"
        self.last_error = "stopped"

    # --- state ---
    def device_state(self, camera: Camera) -> dict:
        return self._device_state.get(camera.camera_sn, {})

    def controls(self, camera: Camera) -> dict:
        """Current value of every control on one camera (None when unknown)."""
        state = self.device_state(camera)
        out = {}
        for spec in CONTROLS:
            value = spec.parse(state)
            if value is None:
                value = spec.default
            if value is not None:
                out[spec.key] = value
        return out

    def state(self) -> dict:
        return {"control_session": self.link, "last_error": self.last_error}

    # --- incoming ---
    def _on_message(self, body: dict) -> None:
        method = body.get("method")
        sn = ((body.get("expands") or {}).get("sn") or "")
        if sn:
            self._last_seen[sn] = time.monotonic()
            event = self._events.get(sn)
            if event is not None:
                event.set()
        if method in ("AppControlReply", "AppActionReply"):
            self._resolve_reply(body)
            return
        if method != "DeviceNotify":
            return
        notify = body.get("notifyId")
        payload = body.get("payload") or {}
        if notify == "DeviceProperty":
            state = self._device_state.setdefault(sn, {})
            state.update(payload)
            log.debug("device %s property: %s", sn[-6:], payload)
            return
        if notify == "EventThumb":
            # A motion event: the device sends a pre-signed JPEG of the moment.
            camera = self._camera_by_sn(payload.get("sn") or sn)
            if camera is None:
                log.debug("event for an unknown camera: %s", (payload.get("sn") or sn)[-6:])
                return
            asyncio.get_running_loop().create_task(self._store_event(camera, payload))

    def _camera_by_sn(self, sn: str) -> Camera | None:
        for camera in self.cameras.values():
            if camera.camera_sn == sn:
                return camera
        return None

    async def _store_event(self, camera: Camera, payload: dict) -> None:
        """Publish the event only when its own thumbnail is ready or has failed."""
        created = payload.get("thumb_create")
        at = (float(created) / 1000) if isinstance(created, (int, float)) else time.time()
        source_id = payload.get("thumb_path") or created
        event_id = (
            uuid5(self._motion_namespace, f"{camera.camera_sn}:{source_id}").hex
            if source_id is not None
            else uuid4().hex
        )
        events = self._motion.get(camera.camera_sn)
        if events is None:
            events = self._motion[camera.camera_sn] = OrderedDict()
        if event_id in events or event_id in self._pending_motion:
            return

        self._pending_motion.add(event_id)
        try:
            url = payload.get("thumb_url")
            image = await self._download(url) if url else None
        finally:
            self._pending_motion.remove(event_id)
        events[event_id] = ({
            "id": event_id,
            "at": at,
            "sn": camera.camera_sn,
            "channel": payload.get("channel"),
            "has_image": bool(image),
        }, image)
        if len(events) > MOTION_HISTORY_SIZE:
            events.popitem(last=False)
        log.info("motion event on %s at %.0f", camera.slug, at)

    async def _download(self, url: str) -> bytes | None:
        timeout = aiohttp.ClientTimeout(total=EVENT_TIMEOUT)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(url) as resp:
                    if resp.status >= 400:
                        log.warning("event thumbnail: HTTP %s", resp.status)
                        return None
                    try:
                        await resp.content.readexactly(MAX_THUMBNAIL_BYTES + 1)
                    except asyncio.IncompleteReadError as err:
                        return err.partial or None
                    log.warning("motion thumbnail exceeds %d bytes", MAX_THUMBNAIL_BYTES)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            log.warning("motion thumbnail download failed: %s", type(err).__name__)
        return None

    def motion_events(self, camera: Camera) -> list[dict]:
        """Return recent events in publication order, without image bytes."""
        events = self._motion.get(camera.camera_sn)
        return [event for event, _ in events.values()] if events else []

    def motion_image(self, camera: Camera, event_id: str | None) -> bytes | None:
        """Return only the requested event's image, never another event's image."""
        events = self._motion.get(camera.camera_sn)
        if not events:
            return None
        if event_id is None:
            return max(reversed(events.values()), key=lambda pair: pair[0]["at"])[1]
        if match := events.get(event_id):
            return match[1]
        return None

    def _resolve_reply(self, body: dict) -> None:
        seq = body.get("seq")
        try:
            future = self._pending.get(int(seq))
        except (TypeError, ValueError):
            future = None
        if future is not None and not future.done():
            future.set_result(body)
        else:
            log.debug("unsolicited reply seq=%s payload=%s", seq, body.get("payload"))

    # --- writing ---
    async def set(self, camera: Camera, spec: ControlSpec, value):
        """Apply one control and confirm it, returning the applied API value."""
        spec.validate(value)
        wanted = spec.normalize(value)
        state = self.device_state(camera)
        payload = spec.payload(value, state)
        async with self._lock:
            reply = await self._request(camera, payload, spec.action_id)
        result = reply.get("result", True)
        if result is False:
            raise ControlNotApplied(
                f"device rejected {spec.key}={wanted}: "
                f"code={reply.get('code')} {reply.get('msg') or ''}".strip())
        applied = reply.get("payload") or {}
        if applied:
            state.update(applied)
            got = spec.parse(applied)
            if got is not None and got != spec.denormalize(wanted):
                raise ControlNotApplied(
                    f"{spec.key} read back as {got!r}, wanted "
                    f"{spec.denormalize(wanted)!r}")
        else:
            # An empty reply means "accepted", but the device did not echo the
            # value; trust it only because the same message shape is verified.
            state.update(spec.payload(value, state))
        log.info("set %s=%s on %s", spec.key, wanted, camera.slug)
        return spec.denormalize(wanted)

    async def _request(self, camera: Camera, payload: dict,
                       action_id: str = "") -> dict:
        client = self._require_client()
        await self._wake(camera)
        seq = client.next_seq()
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[seq] = future
        try:
            if action_id:
                await asyncio.to_thread(
                    client.publish_action, action_id, camera.camera_sn, payload,
                    camera.product_id, seq)
            else:
                await asyncio.to_thread(
                    client.publish_control, camera.camera_sn, payload,
                    camera.product_id, "", seq)
            return await asyncio.wait_for(future, REPLY_TIMEOUT)
        except TimeoutError:
            raise ControlNotApplied(
                f"{camera.slug} did not answer within {REPLY_TIMEOUT:.0f}s"
            ) from None
        finally:
            self._pending.pop(seq, None)

    async def _wake(self, camera: Camera) -> None:
        """Send WatchDevice when the camera has been quiet for a while."""
        seen = self._last_seen.get(camera.camera_sn, 0.0)
        if time.monotonic() - seen < WAKE_FRESH:
            return
        if not camera.wake_key:
            return
        client = self._require_client()
        event = asyncio.Event()
        self._events[camera.camera_sn] = event
        try:
            await asyncio.to_thread(client.publish_wake, camera.camera_sn,
                                    camera.product_id, camera.wake_key)
            log.debug("woke %s", camera.slug)
            try:
                await asyncio.wait_for(event.wait(), WAKE_WAIT)
            except TimeoutError:
                log.debug("%s did not report after the wake; sending anyway",
                          camera.slug)
        finally:
            self._events.pop(camera.camera_sn, None)

    def _require_client(self) -> BaseusMqtt:
        if self.client is None or not self.client.connected.is_set():
            raise ControlUnavailable(
                self.last_error or "not connected to the Baseus MQTT broker")
        return self.client


__all__ = ["ControlNotApplied", "ControlService", "ControlUnavailable", "MqttError"]
