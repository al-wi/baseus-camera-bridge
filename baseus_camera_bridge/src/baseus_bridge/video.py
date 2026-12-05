"""Live Baseus camera -> RTSP bridge (one process per camera, started by MediaMTX).

Reached as ``python -m baseus_bridge.video --camera SLUG``. Connects to the
HomeStation/camera over PPPP, logs in with the cloud-provided credentials, opens
the live stream, reassembles + decrypts each frame, and pipes a clean Annex-B
elementary stream into ffmpeg, which publishes RTSP and refreshes the snapshot
JPEG.

``--output FILE --duration SEC`` writes the raw Annex-B stream to a file
instead, which is the local test mode (no ffmpeg, no MediaMTX).

Every log line goes to stderr, prefixed ``[video <slug>]``.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import queue
import shlex
import signal
import subprocess
import sys
import threading
from pathlib import Path

from . import protocol as P
from .cloud import SESSION_FILE, BaseusCloud, camera_record
from .config import Settings, load_settings
from .session import SessionError, XmSession, connect

STALL_SEC = 10
STALL_LIMIT = 3
WRITE_QUEUE_FRAMES = 90

_SLUG = "-"


def log(*a):
    print(f"[video {_SLUG}]", *a, file=sys.stderr, flush=True)


class FrameWriter:
    """Writes frames to a consumer (ffmpeg stdin or a file) on its own thread.

    A blocking pipe write (ffmpeg probing, slow consumer) must never stall the
    asyncio loop, because the same loop has to keep acknowledging PPPP packets;
    late ACKs make the HomeStation close the session. When the buffer is full we
    drop frames and resume at the next parameter set (keyframe), so the decoder
    never sees a broken reference chain.
    """

    def __init__(self, out, maxsize: int):
        self.out = out
        self.q: queue.Queue = queue.Queue(maxsize=maxsize)
        self.dropped = 0
        self.broken = False          # set when the consumer went away
        self._resync = False
        self._t = threading.Thread(target=self._run, name="frame-writer", daemon=True)
        self._t.start()

    def put(self, frame: bytes):
        if self._resync:
            if P.detect_param_set(frame) is None:
                self.dropped += 1
                return
            self._resync = False
        try:
            self.q.put_nowait(frame)
        except queue.Full:
            self.dropped += 1
            self._resync = True

    def _run(self):
        while True:
            frame = self.q.get()
            if frame is None:
                return
            try:
                self.out.write(frame)
                self.out.flush()
            except (BrokenPipeError, ValueError, OSError):
                self.broken = True
                return

    def close(self):
        try:
            self.q.put_nowait(None)
        except queue.Full:
            pass


def ffmpeg_argv(codec: str, settings: Settings, slug: str) -> list[str]:
    """The exact ffmpeg command line used to publish RTSP + the snapshot JPEG.

    ``-y`` is load bearing: the snapshot file survives between sessions, and
    without it ffmpeg stops with "File ... already exists" before it ever
    publishes, which kills the whole stream (not just the thumbnail).
    """
    snapshot = settings.data_dir / "snapshots" / f"{slug}.jpg"
    return [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-fflags", "+genpts", "-use_wallclock_as_timestamps", "1",
        "-analyzeduration", "1M", "-probesize", "1M",
        "-f", codec, "-skip_frame", "nokey", "-i", "pipe:0",
        "-map", "0:v:0", "-c:v", "copy",
        "-f", "rtsp", "-rtsp_transport", "tcp",
        f"rtsp://127.0.0.1:{settings.rtsp_port}/{slug}",
        "-map", "0:v:0", "-vf", "scale=640:-2", "-q:v", "5",
        "-update", "1", "-atomic_writing", "1", "-f", "image2", str(snapshot),
    ]


class VideoSession(XmSession):
    """XmSession that reassembles video frames and feeds a consumer."""

    def __init__(self, creds: dict, dev, settings: Settings, slug: str,
                 on_disconnect=None):
        super().__init__(creds, dev, on_disconnect=on_disconnect)
        self.settings = settings
        self.slug = slug
        self.reorder = P.DrwReorder()
        self.reasm = P.VideoReassembler(self.key)
        self.writer: FrameWriter | None = None
        self.ffmpeg: subprocess.Popen | None = None
        self.failure: str | None = None
        self.out_path: str | None = None
        self._closing = False
        self._consumer_file = None

    # --- video path ---
    def on_video_chunk(self, idx: int, data: bytes) -> None:
        for chunk in self.reorder.feed(idx, data):
            for frame in self.reasm.feed(chunk):
                self._emit(frame)

    def _emit(self, frame: bytes) -> None:
        if self.writer is None:
            self._start_consumer()
        self.writer.put(frame)
        if self.reasm.emitted == 1:
            log(f"codec={self.reasm.codec}")
        if self.writer.broken and self.failure is None:
            self.failure = "output closed (ffmpeg gone)"
            self.dead.set()

    def _start_consumer(self) -> None:
        codec = self.reasm.codec or "h264"
        if self.out_path is not None:
            self._consumer_file = open(self.out_path, "wb")
            self.writer = FrameWriter(self._consumer_file, WRITE_QUEUE_FRAMES)
            return
        (self.settings.data_dir / "snapshots").mkdir(parents=True, exist_ok=True)
        argv = ffmpeg_argv(codec, self.settings, self.slug)
        log("spawning:", shlex.join(argv))
        self.ffmpeg = subprocess.Popen(argv, stdin=subprocess.PIPE)
        self.writer = FrameWriter(self.ffmpeg.stdin, WRITE_QUEUE_FRAMES)

    # --- stream control ---
    async def open_video(self) -> None:
        ch, sn = self.creds["channel"], self.creds["camera_sn"]
        stream_type = 0 if self.settings.stream_quality == "hd" else 1
        if self.creds.get("is_homebase_child", True):
            await self.send_cmd(P.CMD_HOMEBASE_LIVE_ENABLE, {
                "channel": ch, "list": [{"sn": sn, "streamType": stream_type}],
                "videoKeepAlive_2": 0,
            })
            await asyncio.sleep(1)
        await self.send_cmd(P.CMD_OPENVIDEO, {
            "channel": ch, "camera_sn": sn, "streamType": stream_type,
            "videoKeepAlive_2": 0,
        })

    async def close_video(self) -> None:
        try:
            await self.send_cmd(P.CMD_CLOSEVIDEO, {
                "channel": self.creds["channel"], "camera_sn": self.creds["camera_sn"],
            })
            await asyncio.sleep(0.2)
            await self.send_close_pkt()
        except Exception as err:  # noqa: BLE001 - best effort on shutdown
            log(f"close failed: {err}")

    async def _stall_watchdog(self) -> None:
        last = self.reasm.emitted
        stalls = 0
        while not self.dead.is_set():
            await asyncio.sleep(STALL_SEC)
            if self.dead.is_set():
                return
            if self.reasm.emitted == last:
                stalls += 1
                log(f"stall #{stalls}; re-opening (dups={self.reorder.dups}, "
                    f"gaps={self.reorder.gaps})")
                await self.open_video()
                if stalls >= STALL_LIMIT:
                    log(">>> persistent stall; exiting")
                    self.failure = "persistent stall"
                    self.dead.set()
            else:
                stalls = 0
            last = self.reasm.emitted

    async def _ffmpeg_watchdog(self) -> None:
        proc = self.ffmpeg
        if proc is None:
            return
        rc = await asyncio.get_running_loop().run_in_executor(None, proc.wait)
        if not self._closing and not self.dead.is_set():
            self.failure = f"ffmpeg exited rc={rc}"
            self.dead.set()

    async def run(self) -> None:
        await self.open_video()
        asyncio.create_task(self._stall_watchdog())
        if self.out_path is None:
            # ffmpeg only exists once the first frame arrives; watch for it.
            asyncio.create_task(self._ffmpeg_later())
        await self.dead.wait()

    async def _ffmpeg_later(self) -> None:
        while self.ffmpeg is None and not self.dead.is_set():
            await asyncio.sleep(0.2)
        if self.ffmpeg is not None:
            await self._ffmpeg_watchdog()

    async def shutdown(self) -> None:
        """SIGTERM/SIGINT path: close the video command, then PPPP, then exit 0."""
        self._closing = True
        await self.close_video()
        self.failure = None
        self.dead.set()


def resolve_camera(slug: str, settings: Settings) -> dict:
    """Camera record from the runtime file, else straight from the cloud."""
    path = settings.runtime_dir / "cameras.json"
    if path.exists():
        for rec in json.loads(path.read_text()):
            if rec.get("slug") == slug:
                return rec
        raise SystemExit(f"camera slug {slug!r} not found in {path}")
    log(f"{path} missing; discovering from the cloud")
    cloud = BaseusCloud(settings.account, settings.password, settings.region,
                        settings.country_code,
                        session_path=settings.data_dir / SESSION_FILE)
    _, cams = cloud.discover()
    for cam in cams:
        if cam.slug == slug:
            return camera_record(cam)
    raise SystemExit(f"camera slug {slug!r} not found in the cloud device list")


async def _run(args, settings: Settings) -> int:
    rec = resolve_camera(args.camera, settings)
    rec.setdefault("is_homebase_child", rec["camera_sn"] != rec["device_sn"])
    log(f"discovering {rec['host']} ...")

    def factory(creds, dev, on_disconnect):
        session = VideoSession(creds, dev, settings, rec["slug"],
                               on_disconnect=on_disconnect)
        session.out_path = args.output
        return session

    def on_disconnect(_dev):
        log("device lost")

    try:
        session = await connect(rec, on_disconnect=on_disconnect, factory=factory)
    except SessionError as err:
        log(f"connect failed: {err}")
        return 1
    log(f"login ok; opening video (stream_quality={settings.stream_quality})")

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, lambda: asyncio.create_task(session.shutdown()))

    timer = None
    if args.duration:
        timer = loop.call_later(args.duration, session.dead.set)

    code = 0
    try:
        await session.run()
        if session.failure:
            log(f">>> {session.failure}")
            code = 1
    finally:
        if timer is not None:
            timer.cancel()
        writer = session.writer
        if writer is not None:
            writer.close()
        if session.ffmpeg is not None:
            try:
                session.ffmpeg.stdin.close()
            except OSError:
                pass
            try:
                session.ffmpeg.wait(timeout=5)
            except subprocess.TimeoutExpired:
                session.ffmpeg.kill()
        if session._consumer_file is not None:
            session._consumer_file.close()
        session.close()
        log(f"session ended (frames={session.reasm.emitted}, "
            f"dups={session.reorder.dups}, gaps={session.reorder.gaps})")
    return code


def main(argv=None) -> int:
    global _SLUG
    ap = argparse.ArgumentParser(description="Baseus camera -> RTSP/H.264 bridge")
    ap.add_argument("--camera", required=True, help="camera slug from the runtime file")
    ap.add_argument("--output", help="write raw Annex-B here instead of running ffmpeg")
    ap.add_argument("--duration", type=float, help="stop after this many seconds")
    args = ap.parse_args(argv)
    _SLUG = args.camera
    settings = load_settings()
    logging.basicConfig(level=getattr(logging, settings.log_level.upper(), logging.INFO),
                        stream=sys.stderr,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    if args.output:
        Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    try:
        code = asyncio.run(_run(args, settings))
    except KeyboardInterrupt:
        code = 0
    return code


if __name__ == "__main__":
    sys.exit(main())
