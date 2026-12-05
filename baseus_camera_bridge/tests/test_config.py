"""Tests for settings loading in both Home Assistant and dev mode."""
from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest

from baseus_bridge import config as C

OPTIONS = {
    "account": "user@example.com",
    "password": "hunter2",
    "region": "EU",
    "country_code": "44",
    "stream_quality": "sd",
    "always_on": True,
    "start_timeout": 90,
    "close_after": 120,
    "rtsp_port": 8554,
    "webrtc_port": 8889,
    "hls_port": 8888,
    "rtsp_username": "viewer",
    "rtsp_password": "s3cret",
    "api_token": "",
    "log_level": "debug",
}


@pytest.fixture
def ha_mode(tmp_path, monkeypatch):
    options = tmp_path / "options.json"
    options.write_text(json.dumps(OPTIONS))
    monkeypatch.setattr(C, "OPTIONS_FILE", options)
    monkeypatch.setattr(C, "HA_DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(C, "HA_RUNTIME_DIR", tmp_path / "run")
    return tmp_path


def test_options_json_maps_to_settings(ha_mode):
    settings = C.load_settings()
    assert settings.account == "user@example.com"
    assert settings.password == "hunter2"
    assert settings.region == "EU"
    assert settings.country_code == "44"
    assert settings.stream_quality == "sd"
    assert settings.always_on is True
    assert settings.start_timeout == 90
    assert settings.close_after == 120
    assert settings.rtsp_username == "viewer"
    assert settings.log_level == "debug"
    assert settings.data_dir == ha_mode / "data"
    assert settings.runtime_dir == ha_mode / "run"
    assert settings.data_dir.is_dir() and settings.runtime_dir.is_dir()


def test_api_token_is_generated_once_and_reused(ha_mode):
    first = C.load_settings()
    assert first.api_token
    token_file = ha_mode / "data" / "api_token"
    assert token_file.read_text() == first.api_token
    assert stat.S_IMODE(token_file.stat().st_mode) == 0o600
    assert C.load_settings().api_token == first.api_token


def test_configured_api_token_wins(ha_mode):
    (ha_mode / "options.json").write_text(json.dumps(OPTIONS | {"api_token": "chosen"}))
    settings = C.load_settings()
    assert settings.api_token == "chosen"
    assert not (ha_mode / "data" / "api_token").exists()


def test_instance_id_is_stable(ha_mode):
    data_dir = ha_mode / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    assert C.instance_id(data_dir) == C.instance_id(data_dir)


def test_empty_account_exits(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "OPTIONS_FILE", tmp_path / "missing-options.json")
    monkeypatch.setattr(C, "ENV_FILE", tmp_path / "missing.env")
    monkeypatch.setenv("BASEUS_ACCOUNT", "")
    monkeypatch.setenv("BASEUS_PASSWORD", "")
    monkeypatch.setenv("BASEUS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("BASEUS_RUNTIME_DIR", str(tmp_path / "run"))
    with pytest.raises(SystemExit):
        C.load_settings()


def test_dev_mode_env(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "OPTIONS_FILE", tmp_path / "missing-options.json")
    monkeypatch.setattr(C, "ENV_FILE", tmp_path / "missing.env")
    monkeypatch.setenv("BASEUS_ACCOUNT", "dev@example.com")
    monkeypatch.setenv("BASEUS_PASSWORD", "pw")
    monkeypatch.setenv("BASEUS_REGION", "AU")
    monkeypatch.setenv("BASEUS_STREAM_QUALITY", "sd")
    monkeypatch.setenv("BASEUS_ALWAYS_ON", "true")
    monkeypatch.setenv("BASEUS_CLOSE_AFTER", "45")
    monkeypatch.setenv("BASEUS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("BASEUS_RUNTIME_DIR", str(tmp_path / "run"))
    settings = C.load_settings()
    assert settings.region == "AU"
    assert settings.stream_quality == "sd"
    assert settings.always_on is True
    assert settings.close_after == 45
    assert settings.data_dir == Path(tmp_path / "data")
