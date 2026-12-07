"""HTTP client for the Baseus Camera Bridge app's local API."""
from __future__ import annotations

import asyncio
from typing import Any

import aiohttp

from .const import SET_CONTROL_TIMEOUT

# The app allows up to 180 seconds for stream startup, plus decoding time.
LIVE_SNAPSHOT_TIMEOUT = 200


class BaseusBridgeError(Exception):
    """Base class for client errors."""


class CannotConnect(BaseusBridgeError):
    """The app is not reachable."""


class InvalidAuth(BaseusBridgeError):
    """The API token was rejected."""


class ControlError(BaseusBridgeError):
    """The app refused a control write."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code
        self.message = message


class BaseusBridgeClient:
    """Thin wrapper around ``http://<host>:<port>/api``."""

    def __init__(self, session: aiohttp.ClientSession, host: str, port: int,
                 token: str) -> None:
        self._session = session
        self.host = host
        self.port = port
        self.token = token

    def _url(self, path: str) -> str:
        return f"http://{self.host}:{self.port}{path}"

    @property
    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    async def _get(self, path: str, timeout: float) -> aiohttp.ClientResponse:
        try:
            return await self._session.get(
                self._url(path), headers=self._headers,
                timeout=aiohttp.ClientTimeout(total=timeout))
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise CannotConnect(str(err)) from err

    async def _get_json(self, path: str, timeout: float = 10) -> Any:
        resp = await self._get(path, timeout)
        async with resp:
            if resp.status == 401:
                raise InvalidAuth("the API token was rejected")
            if resp.status >= 400:
                raise CannotConnect(f"HTTP {resp.status} for {path}")
            return await resp.json()

    async def async_health(self) -> dict:
        """``GET /api/health`` -- no token needed."""
        try:
            resp = await self._session.get(
                self._url("/api/health"),
                timeout=aiohttp.ClientTimeout(total=10))
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise CannotConnect(str(err)) from err
        async with resp:
            if resp.status >= 400:
                raise CannotConnect(f"HTTP {resp.status} for /api/health")
            return await resp.json()

    async def async_state(self) -> dict:
        """``GET /api/state`` -- the full entity state."""
        return await self._get_json("/api/state")

    async def async_set_control(self, target: str, control: str, value) -> dict:
        """``POST /api/controls``; slow, because it may wake a camera."""
        payload = {"target": target, "control": control, "value": value}
        try:
            resp = await self._session.post(
                self._url("/api/controls"), json=payload, headers=self._headers,
                timeout=aiohttp.ClientTimeout(total=SET_CONTROL_TIMEOUT))
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise CannotConnect(str(err)) from err
        async with resp:
            if resp.status == 401:
                raise InvalidAuth("the API token was rejected")
            if resp.status >= 400:
                try:
                    body = await resp.json()
                except (aiohttp.ContentTypeError, ValueError):
                    body = {}
                raise ControlError(body.get("error", f"HTTP {resp.status}"),
                                   body.get("message", ""))
            return await resp.json()

    async def async_event_image(self, slug: str, *, event_id: str | None = None) -> bytes | None:
        """Fetch a motion thumbnail, optionally for a specific event."""
        path = f"/api/cameras/{slug}/event.jpg"
        if event_id is not None:
            path = f"{path}?id={event_id}"
        resp = await self._get(path, 10)
        async with resp:
            if resp.status == 404:
                return None
            if resp.status == 401:
                raise InvalidAuth("the API token was rejected")
            if resp.status >= 400:
                raise CannotConnect(f"HTTP {resp.status} for the event image of {slug}")
            return await resp.read()

    async def async_snapshot(self, slug: str) -> bytes | None:
        """``GET /api/cameras/<slug>/snapshot``; ``None`` when there is none."""
        resp = await self._get(f"/api/cameras/{slug}/snapshot", 10)
        async with resp:
            if resp.status == 404:
                return None
            if resp.status == 401:
                raise InvalidAuth("the API token was rejected")
            if resp.status >= 400:
                raise CannotConnect(f"HTTP {resp.status} for snapshot {slug}")
            return await resp.read()

    async def async_capture_live_snapshot(self, slug: str) -> bytes:
        """Request a fresh JPEG from the live RTSP stream."""
        try:
            async with self._session.post(
                self._url(f"/api/cameras/{slug}/snapshot"),
                headers=self._headers,
                timeout=aiohttp.ClientTimeout(total=LIVE_SNAPSHOT_TIMEOUT),
            ) as resp:
                if resp.status == 401:
                    raise InvalidAuth("the API token was rejected")
                if resp.status == 405:
                    raise BaseusBridgeError(
                        "Update the Baseus Camera Bridge app to capture live snapshots"
                    )
                if resp.status >= 400:
                    try:
                        body = await resp.json()
                    except (aiohttp.ContentTypeError, ValueError):
                        body = {}
                    raise BaseusBridgeError(
                        body.get("message") or f"Live capture failed (HTTP {resp.status})"
                    )
                return await resp.read()
        except TimeoutError as err:
            raise CannotConnect(
                "Timed out waiting for the Baseus app to capture a live frame"
            ) from err
        except aiohttp.ClientError as err:
            raise CannotConnect(str(err)) from err
