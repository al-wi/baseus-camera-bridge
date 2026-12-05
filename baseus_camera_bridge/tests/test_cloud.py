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
