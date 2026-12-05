"""Tests for the control registry mechanics."""
from __future__ import annotations

import pytest

from baseus_bridge.cloud import Camera, Station
from baseus_bridge.controls import ControlSpec, set_accepted

CAMERA = Camera(
    name="Front door", slug="front-door", host="10.0.0.2", device_sn="BASE",
    p2p_password="pw", channel=1, camera_sn="CAM1", station_sn="BASE",
    is_homebase_child=True,
)
STATION = Station(sn="BASE", name="Home", model="H1", host="10.0.0.2", p2p_password="pw")

SWITCH = ControlSpec(key="status_led", level="camera", platform="switch",
                     set_cmd=329, get_cmd=328)
SELECT = ControlSpec(key="security_mode", level="station", platform="select",
                     set_cmd=16, get_cmd=15, options=("home", "away", "disarmed"))
NUMBER = ControlSpec(key="motion_sensitivity", level="camera", platform="number",
                     set_cmd=310, get_cmd=312, min=1, max=5, step=1)


def test_camera_body_uses_channel_and_camera_sn():
    assert SWITCH.get_body(CAMERA) == {"camera_sn": "CAM1", "channel": 1}
    assert SWITCH.set_body(CAMERA, True) == {
        "camera_sn": "CAM1", "channel": 1, "status_led": True}


def test_station_body_uses_sn_and_channel_zero():
    assert SELECT.get_body(STATION) == {"camera_sn": "BASE", "channel": 0}
    assert SELECT.set_body(STATION, "away") == {
        "camera_sn": "BASE", "channel": 0, "security_mode": "away"}


def test_switch_validation_and_normalization():
    SWITCH.validate(True)
    SWITCH.validate(False)
    with pytest.raises(ValueError):
        SWITCH.validate("yes")
    assert SWITCH.normalize(1) is True
    assert SWITCH.normalize(0) is False


def test_select_rejects_unknown_option():
    SELECT.validate("home")
    with pytest.raises(ValueError):
        SELECT.validate("vacation")
    assert SELECT.normalize("away") == "away"


def test_number_range_is_enforced():
    NUMBER.validate(1)
    NUMBER.validate(5)
    assert NUMBER.normalize(3) == 3
    for bad in (0, 6, "3", True):
        with pytest.raises(ValueError):
            NUMBER.validate(bad)


def test_parse_reads_the_control_key():
    assert SWITCH.parse({"status_led": 1, "result": "ok"}) == 1
    assert SWITCH.parse({"result": "ok"}) is None


def test_set_accepted_predicate():
    assert set_accepted({"result": "ok", "code": 0}) is True
    assert set_accepted({"result": "success"}) is True
    assert set_accepted({"code": 0}) is True
    assert set_accepted({"result": "fail", "code": 0}) is False
    assert set_accepted({"result": "ok", "code": -9999}) is False
    assert set_accepted({}) is False
    assert set_accepted("not a dict") is False


def test_spec_as_dict_is_json_ready():
    assert SELECT.as_dict() == {
        "key": "security_mode", "level": "station", "platform": "select",
        "options": ["home", "away", "disarmed"], "min": None, "max": None, "step": 1,
    }
