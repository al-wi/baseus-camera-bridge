"""Capture a JPEG from MediaMTX without using the bridge's still-image cache."""
from __future__ import annotations

import asyncio
from contextlib import suppress

from .config import Settings


class SnapshotError(Exception):
    """The live stream did not produce a JPEG."""


async def capture_live_snapshot(settings: Settings, slug: str) -> bytes:
    """Open a local RTSP reader, starting the publisher on demand if needed."""
    try:
        process = await asyncio.create_subprocess_exec(
            "ffmpeg", "-nostdin", "-loglevel", "error",
            "-rtsp_transport", "tcp", "-i", f"rtsp://127.0.0.1:{settings.rtsp_port}/{slug}",
            "-map", "0:v:0", "-frames:v", "1", "-c:v", "mjpeg", "-q:v", "2",
            "-f", "image2pipe", "pipe:1",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
    except OSError as err:
        raise SnapshotError(f"Could not start FFmpeg: {err}") from err

    try:
        # Allow MediaMTX its configured startup window, plus time to decode.
        async with asyncio.timeout(settings.start_timeout + 10):
            jpeg, stderr = await process.communicate()
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
            await process.communicate()

    if process.returncode or not jpeg:
        raise SnapshotError(stderr.decode(errors="replace").strip() or "No video frame received")
    return jpeg
