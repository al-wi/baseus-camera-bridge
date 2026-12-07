"""Tests for cloud telemetry mapping (battery, Wi-Fi, firmware, storage)."""
from __future__ import annotations

from baseus_bridge.cloud import station_telemetry, telemetry

# Real child_info from the user's N1 Plus (S0ST00) behind an H1 HomeStation.
CAMERA_INFO = {
    "battery": 95,
    "charge_state": 0,
    "wifi_signal": -72,
    "temperature": 3,
    "alert_voice": 0,
    "camera_on": 1,
    "light_status": 0,
    "NightVisionMode": 2,
    "PIR": {"pir_state": 1, "pir_sen": 78},
    "scene_mode": {"mode": 0, "status": 3, "plan": []},
}


def test_camera_telemetry_from_real_fields():
    assert telemetry(CAMERA_INFO) == {
        "battery": 95, "wifi_signal": 56, "firmware": None, "charging": False,
    }


def test_wifi_dbm_is_mapped_to_percent():
    assert telemetry({"wifi_signal": -50})["wifi_signal"] == 100
    assert telemetry({"wifi_signal": -100})["wifi_signal"] == 0
    assert telemetry({"wifi_signal": -120})["wifi_signal"] == 0
    assert telemetry({"wifi_strength": 70})["wifi_signal"] == 70


def test_absent_fields_are_none():
    assert telemetry({}) == {
        "battery": None, "wifi_signal": None, "firmware": None, "charging": None,
    }
    assert telemetry({"battery": "not a number"})["battery"] is None


def test_battery_is_clamped_and_firmware_is_a_string():
    assert telemetry({"electricity": 120})["battery"] == 100
    assert telemetry({"quantity": -5})["battery"] == 0
    assert telemetry({"sw_version": 1234})["firmware"] == "1234"


def test_station_telemetry_from_real_storage():
    info = {"Storage": {"total": 29809, "used": 0, "free": 29809, "card_state": 1},
            "led_status": 1, "cur_ssid": "home"}
    assert station_telemetry(info) == {
        "firmware": None, "storage_total_mb": 29809, "storage_free_mb": 29809,
        "sd_card_ok": True,
    }


def test_station_telemetry_handles_missing_storage():
    assert station_telemetry({}) == {
        "firmware": None, "storage_total_mb": None, "storage_free_mb": None,
        "sd_card_ok": None,
    }


def test_station_storage_accepts_text_sizes():
    assert station_telemetry({"Storage": {"total": "32GB", "free": "1024"}})[
        "storage_total_mb"] == 32768


# --- account session -------------------------------------------------------
import json  # noqa: E402

import pytest  # noqa: E402

from baseus_bridge import cloud as cloud_mod  # noqa: E402
from baseus_bridge.cloud import BaseusCloud, CloudError  # noqa: E402


def _client(tmp_path) -> BaseusCloud:
    return BaseusCloud("a", "p", "EU", "1", session_path=tmp_path / "session.json")


def _store(tmp_path, token="tok") -> None:
    (tmp_path / "session.json").write_text(
        json.dumps({"token": token, "host": "https://h", "region": "EU"}))


def test_login_persists_the_session(tmp_path, monkeypatch):
    client = _client(tmp_path)
    monkeypatch.setattr(client, "_login_once",
                        lambda region: ("tok", {"data": {"auth": "tok"}}))
    assert client.login() == "tok"
    raw = json.loads((tmp_path / "session.json").read_text())
    assert raw == {"token": "tok", "host": None, "region": "EU"}
    assert _client(tmp_path).token == "tok"


def test_stored_session_is_reused_without_logging_in(tmp_path, monkeypatch):
    _store(tmp_path)
    client = _client(tmp_path)
    assert (client.token, client._host, client.resolved_region) == ("tok", "https://h", "EU")
    logins = []
    monkeypatch.setattr(client, "login", lambda: logins.append(1) or "new")
    monkeypatch.setattr(client, "_fetch_device_list",
                        lambda: {"payload": {"device_list": [{"device_sn": "x"}]}})
    assert client.raw_device_list()["payload"]["device_list"]
    assert logins == []


def test_rejected_session_logs_in_once_then_backs_off(tmp_path, monkeypatch):
    _store(tmp_path, "stale")
    client = _client(tmp_path)
    logins = []

    def fake_login():
        logins.append(1)
        client.token = "fresh"
        return "fresh"

    monkeypatch.setattr(client, "login", fake_login)
    monkeypatch.setattr(client, "_fetch_device_list",
                        lambda: {"code": 4011, "msg": "no auth"})

    with pytest.raises(CloudError, match="device list failed"):
        client.raw_device_list()
    assert len(logins) == 1

    # Second rejection inside the cooldown: no login, and the message says why.
    with pytest.raises(CloudError, match="will not log in again"):
        client.raw_device_list()
    assert len(logins) == 1

    client._last_relogin -= cloud_mod.RELOGIN_COOLDOWN + 1
    with pytest.raises(CloudError, match="device list failed"):
        client.raw_device_list()
    assert len(logins) == 2


def test_failed_relogin_does_not_make_mqtt_setup_bypass_the_cooldown(tmp_path, monkeypatch):
    _store(tmp_path, "stale")
    client = _client(tmp_path)
    logins = []
    tokens = []

    def fail_login():
        logins.append(1)
        raise CloudError("login endpoint down")

    class Response:
        def json(self):
            return {"code": 4011}

    def post(url, *, headers, data, timeout):
        tokens.append(headers["Authorization"])
        return Response()

    monkeypatch.setattr(client, "login", fail_login)
    monkeypatch.setattr(client._session, "post", post)
    with pytest.raises(CloudError, match="login endpoint down"):
        client.raw_device_list()
    assert client._xm_post("GetUserMQTTS", {}) == {"code": 4011}
    with pytest.raises(CloudError, match="will not log in again"):
        client.raw_device_list()
    assert logins == [1]
    assert tokens == ["stale", "stale", "stale"]


def test_session_file_is_private(tmp_path, monkeypatch):
    import stat

    client = _client(tmp_path)
    monkeypatch.setattr(client, "_login_once",
                        lambda region: ("tok", {"data": {"auth": "tok"}}))
    client.login()
    mode = stat.S_IMODE((tmp_path / "session.json").stat().st_mode)
    assert mode == 0o600
