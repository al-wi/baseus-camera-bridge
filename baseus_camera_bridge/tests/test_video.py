"""Tests for the per-camera ffmpeg command line and the frame writer."""
from __future__ import annotations

from pathlib import Path

from baseus_bridge import protocol as P
from baseus_bridge.config import Settings
from baseus_bridge.video import FrameWriter, ffmpeg_argv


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


def test_ffmpeg_overwrites_the_previous_snapshot():
    argv = ffmpeg_argv("h264", make_settings(), "haust-r")
    assert argv[0] == "ffmpeg"
    # Without -y, ffmpeg stops with "File ... already exists" on the second
    # session and never publishes RTSP.
    assert "-y" in argv
    assert argv.index("-y") < argv.index("-f", argv.index("-i"))


def test_ffmpeg_publishes_rtsp_and_the_snapshot():
    argv = ffmpeg_argv("hevc", make_settings(rtsp_port=8555), "garten")
    joined = " ".join(argv)
    assert "-f hevc" in joined
    assert "rtsp://127.0.0.1:8555/garten" in joined
    assert "-rtsp_transport tcp" in joined
    assert "-use_wallclock_as_timestamps 1" in joined
    assert argv[-1] == "/data/snapshots/garten.jpg"
    assert "scale=640:-2" in joined


def test_frame_writer_drops_until_the_next_parameter_set():
    class Out:
        def __init__(self):
            self.chunks: list[bytes] = []

        def write(self, data):
            self.chunks.append(data)

        def flush(self):
            pass

    out = Out()
    writer = FrameWriter(out, 1)  # one slot, so the second put overflows
    sps = b"\x00\x00\x00\x01\x67\x42\x00\x1e"
    p_frame = b"\x00\x00\x00\x01\x21\x9a\x00"
    writer.put(sps)                       # fills the queue
    writer.put(p_frame)                   # queue full -> drop, resync
    writer.put(p_frame)                   # still resyncing: dropped
    assert writer.dropped == 2
    writer.put(sps)                       # parameter set ends the resync
    writer.close()
    writer._t.join(timeout=2)
    assert out.chunks and out.chunks[0] == sps
    assert P.detect_param_set(out.chunks[0]) == "h264"
