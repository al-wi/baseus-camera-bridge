"""Tests for the generated MediaMTX configuration."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from baseus_bridge.config import Settings
from baseus_bridge.mediamtx import render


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


def test_on_demand_by_default():
    cfg = render(make_settings(), [SimpleNamespace(slug="front-door")])
    assert "runOnDemand:" in cfg
    assert "--camera $MTX_PATH" in cfg
    assert "runOnDemandRestart: true" in cfg
    assert "runOnDemandStartTimeout: 60s" in cfg
    assert "runOnDemandCloseAfter: 30s" in cfg
    assert "runOnInit" not in cfg
    assert "rtmp: false" in cfg
    assert "srt: false" in cfg
    assert "moq: false" in cfg  # 1.22 would otherwise bind 8892/8893
    assert "rtspTransports: [tcp]" in cfg
    assert "rtspAddress: :8554" in cfg
    assert "webrtcAddress: :8889" in cfg
    assert "hlsAddress: :8888" in cfg


def test_always_on_uses_run_on_init():
    cfg = render(make_settings(always_on=True), [SimpleNamespace(slug="front-door")])
    assert "runOnInit:" in cfg
    assert "runOnInitRestart: true" in cfg
    assert "runOnDemand:" not in cfg


def test_localhost_may_publish_anyone_may_read_without_a_user():
    cfg = render(make_settings(), [SimpleNamespace(slug="cam")])
    assert '- user: any\n    ips: ["127.0.0.1", "::1"]' in cfg
    assert "permissions: [{action: publish}, {action: read}]" in cfg
    assert cfg.count("- user: any") == 2
    assert "pass:" not in cfg


def test_rtsp_user_is_read_only():
    cfg = render(make_settings(rtsp_username="viewer", rtsp_password="s3cret"),
                 [SimpleNamespace(slug="cam")])
    assert '- user: "viewer"' in cfg
    assert 'pass: "s3cret"' in cfg
    assert "permissions: [{action: read}]" in cfg
    assert cfg.count("- user: any") == 1
    assert "paths:" in cfg
