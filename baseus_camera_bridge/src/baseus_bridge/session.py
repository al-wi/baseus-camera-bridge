"""One PPPP session to a HomeStation (or a standalone camera).

Used for both video (one process per camera, driven by MediaMTX) and for the
control service (one persistent session per station).

Reliability measures, all of them load-bearing:

  * DRW ACKs are sent straight from the socket callback. Queued ACKs make the
    HomeStation close the session after 13-150 s.
  * PPPP ``P2PAlive`` every 2 s instead of aiopppp's 10 s: the fixed 10 s
    cadence drops after 12-14 s on this platform.
  * XM heartbeat (cmd 2001) every 3 s on the command channel; without it live
    view ends after about 120 s.
"""
from __future__ import annotations

import asyncio
import datetime
import json
import logging
import time
from collections.abc import Callable

from aiopppp import find_device
from aiopppp.const import PacketType
from aiopppp.encrypt import ENC_METHODS
from aiopppp.packets import DrwPkt, make_drw_ack_pkt, make_p2palive_pkt, parse_packet
from aiopppp.session import BinarySession
from aiopppp.types import Channel

from . import protocol as P
from .redact import redact

log = logging.getLogger(__name__)

ALIVE_INTERVAL = 2.0
HEARTBEAT_INTERVAL = 3.0
LOGIN_TIMEOUT = 8.0
CONNECT_ATTEMPTS = 3


class SessionError(RuntimeError):
    """Session-level failure; ``timeout`` marks a request that never answered."""

    def __init__(self, message: str, *, timeout: bool = False):
        super().__init__(message)
        self.timeout = timeout


class XmSession(BinarySession):
    """Binary PPPP session speaking the XM command layer."""

    def __init__(self, creds: dict, dev, on_disconnect: Callable | None = None):
        super().__init__(dev, on_disconnect, login="admin", password="admin")
        self.creds = creds
        self.key = P.aes_key(creds["p2p_password"])
        self.dead = asyncio.Event()
        self.stats = {"rx": 0, "acks": 0, "unknown": {}}
        self._last_alive = 0.0
        self._lock = asyncio.Lock()
        self._pending: dict[int, asyncio.Future] = {}
        self._heartbeat_task: asyncio.Task | None = None

    # --- socket ---
    def on_receive(self, data):
        """ACK DRW packets immediately, then queue them for the packet loop."""
        enc = ENC_METHODS[self.dev.encryption]
        try:
            pkt = parse_packet(enc[0](data))
        except ValueError:
            # PPPP types aiopppp does not enumerate (e.g. 0x43); count them.
            typ = f"0x{data[1]:02x}" if len(data) > 1 else "?"
            unk = self.stats["unknown"]
            unk[typ] = unk.get(typ, 0) + 1
            return
        self.stats["rx"] += 1
        if pkt.type == PacketType.Drw:
            try:
                ack = make_drw_ack_pkt(pkt)
                self.transport.sendto(enc[1](bytes(ack)), (self.dev.addr, self.dev.port))
                self.stats["acks"] += 1
            except Exception as err:  # noqa: BLE001 - never kill the callback
                log.warning("immediate ack failed: %s", err)
        self.packet_queue.put_nowait(pkt)

    async def loop_step(self):
        """Keep the PPPP transport alive at 2 s instead of aiopppp's 10 s."""
        now = time.monotonic()
        if now - self._last_alive >= ALIVE_INTERVAL:
            self._last_alive = now
            self.last_alive_pkt_at = datetime.datetime.now()
            await self.send(make_p2palive_pkt())

    # --- session lifecycle ---
    async def setup_device(self):
        self.device_is_ready.set()

    async def handle_close(self, pkt):
        log.info("station requested close; %s", self.stats_line())
        self.dead.set()

    def stats_line(self) -> str:
        st = self.stats
        return (f"rx={st['rx']} acks={st['acks']} unknown={st['unknown']} "
                f"queue={self.packet_queue.qsize()}")

    # --- DRW handling ---
    async def handle_drw(self, pkt):
        raw = bytes(pkt.get_drw_payload())  # ACK was already sent in on_receive()
        if pkt._channel == Channel.Video:
            self.on_video_chunk(pkt._cmd_idx, raw)
            return
        if pkt._channel == Channel.Audio:
            return
        parsed = P.parse_command_response(raw)
        if not parsed:
            return
        cmd, entype, body = parsed
        data = P.aes_decrypt(self.key, body) if entype else body
        if data[:1] != b"{":
            log.debug("cmd %s: non-JSON body (%d bytes)", cmd, len(data))
            return
        try:
            obj = json.loads(data.decode("utf-8", "replace"))
        except ValueError:
            log.debug("cmd %s: undecodable body", cmd)
            return
        self._dispatch(cmd, obj)

    def on_video_chunk(self, idx: int, data: bytes) -> None:
        """Hook: one raw DRW video payload with its 16-bit index."""

    def _dispatch(self, cmd: int, obj):
        fut = self._pending.get(cmd)
        if fut is not None and not fut.done():
            fut.set_result(obj)
            return
        self.on_push(cmd, obj)

    def on_push(self, cmd: int, obj: dict) -> None:
        """Hook: unsolicited command-channel frame from the device."""
        log.debug("push cmd=%s %s", cmd, redact(obj))

    # --- commands ---
    def _next_idx(self) -> int:
        idx = self.outgoing_command_idx
        self.outgoing_command_idx += 1
        return idx

    async def request(self, cmd: int, body: dict, timeout: float = 8.0) -> dict:
        """Send a command and wait for its response, retrying once on timeout."""
        async with self._lock:
            for attempt in (1, 2):
                fut: asyncio.Future = asyncio.get_running_loop().create_future()
                self._pending[cmd] = fut
                try:
                    await self.send(DrwPkt(Channel.Command.value, self._next_idx(),
                                           P.command_json(cmd, body)))
                    return await asyncio.wait_for(fut, timeout)
                except TimeoutError:
                    if attempt == 2:
                        raise SessionError(f"cmd {cmd} timeout", timeout=True) from None
                    log.debug("cmd %s timeout; resending", cmd)
                finally:
                    self._pending.pop(cmd, None)
        raise SessionError(f"cmd {cmd} timeout", timeout=True)  # pragma: no cover

    async def send_cmd(self, cmd: int, body: dict) -> None:
        """Send a command without waiting for a response."""
        await self.send(DrwPkt(Channel.Command.value, self._next_idx(),
                               P.command_json(cmd, body)))

    async def login(self) -> None:
        await asyncio.sleep(0.5)
        user = self.creds["device_sn"]
        pw = self.creds["p2p_password"]
        rnd = "".join(str((int(time.time() * 1000) >> (i * 3)) % 10) for i in range(6))
        body = {
            "username": user, "timestamp": int(time.time() * 1000), "random": rnd,
            "user_id": "", "auth": P.login_auth(user, rnd, pw),
            "video": 0, "mic": 0, "res": 1,
        }
        try:
            resp = await self.request(P.CMD_LOGIN, body, timeout=LOGIN_TIMEOUT)
        except SessionError as err:
            self.dead.set()
            raise SessionError("login timeout") from err
        if str(resp.get("result", "")).lower() not in ("ok", "success"):
            self.dead.set()
            raise SessionError("login rejected")

    # --- heartbeat ---
    def start_heartbeat(self) -> None:
        if self._heartbeat_task is None:
            self._heartbeat_task = asyncio.create_task(self.heartbeat_task())

    async def heartbeat_task(self) -> None:
        while not self.dead.is_set():
            try:
                await self.send(DrwPkt(Channel.Command.value, self._next_idx(),
                                       P.build_heartbeat()))
            except Exception as err:  # noqa: BLE001 - never kill the stream for this
                log.debug("heartbeat send failed: %s", err)
                return
            await asyncio.sleep(HEARTBEAT_INTERVAL)

    def close(self) -> None:
        """Cancel background tasks and drop the UDP transport, never raising."""
        if self._heartbeat_task is not None:
            self._heartbeat_task.cancel()
            self._heartbeat_task = None
        try:
            self.stop()
        except (RuntimeError, AttributeError):
            pass


async def connect(creds: dict, on_disconnect: Callable | None = None,
                  factory: Callable | None = None) -> XmSession:
    """Discover the device on the LAN, start a session, and log in."""
    device = None
    for attempt in range(1, CONNECT_ATTEMPTS + 1):
        try:
            device = await find_device(creds["host"], timeout=10)
            break
        except Exception as err:  # noqa: BLE001 - report and retry
            log.warning("discovery attempt %d/%d failed: %s", attempt, CONNECT_ATTEMPTS, err)
            await asyncio.sleep(1)
    if device is None:
        raise SessionError("device discovery failed")
    make = factory or XmSession
    session = make(creds, device, on_disconnect=on_disconnect)
    session.start()
    await session.device_is_ready.wait()
    await session.login()
    session.start_heartbeat()
    return session
