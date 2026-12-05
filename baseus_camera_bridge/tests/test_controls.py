"""Tests for the control registry: message payloads, parsing and validation.

Every expected value here was captured from the user's own HomeStation (see
docs/PROTOCOL.md): the ``state`` samples are the device's real ``child_info`` /
``DeviceProperty`` payloads, and the payloads are the messages the Baseus app
itself sends.
"""
from __future__ import annotations

import pytest

from baseus_bridge.controls import CONTROLS, ControlSpec, spec_for

# The device state as reported by the cloud and by DeviceProperty notifications.
STATE = {
    "camera_on": 1,
    "light_status": 0,
    "NightVisionMode": 2,
    "PIR": {"pir_state": 1, "pir_sen": 78},
    "scene_mode": {"mode": 2, "status": 3, "plan": []},
    "alert_voice": 0,
}


def test_registry_covers_the_verified_controls():
    assert [s.key for s in CONTROLS] == [
        "security_mode", "camera_on", "motion_detection", "motion_sensitivity",
        "status_led", "night_vision", "siren", "spotlight",
        "spotlight_brightness", "speaker_volume",
    ]
    assert all(s.level == "camera" for s in CONTROLS)


SPOTLIGHT_STATE = {**STATE, "vision_state": 5}


@pytest.mark.parametrize(("key", "state_value"), [
    ("security_mode", "disarmed"),
    ("camera_on", True),
    ("motion_detection", True),
    ("motion_sensitivity", 78),
    ("status_led", False),
    ("night_vision", "turn_off"),
    ("siren", False),
])
def test_parse_maps_device_state_to_api_value(key, state_value):
    assert spec_for(key).parse(STATE) == state_value


@pytest.mark.parametrize(("key", "value", "payload"), [
    ("security_mode", "away", {"scene_mode": {"mode": 1, "status": 3, "plan": []}}),
    ("camera_on", False, {"camera_on": 0}),
    ("motion_detection", False, {"PIR": {"pir_state": 0, "pir_sen": 78}}),
    ("motion_sensitivity", 55, {"PIR": {"pir_state": 1, "pir_sen": 55}}),
    ("status_led", True, {"light_status": 1}),
    ("night_vision", "spotlight_night_vision", {"NightVisionMode": 1}),
    ("siren", True, {"alert_voice": 1}),
])
def test_payload_matches_the_message_the_app_sends(key, value, payload):
    assert spec_for(key).payload(value, STATE) == payload


def test_payload_preserves_sibling_fields_of_a_shared_object():
    state = {"PIR": {"pir_state": 0, "pir_sen": 30}}
    assert spec_for("motion_sensitivity").payload(90, state) == {
        "PIR": {"pir_state": 0, "pir_sen": 90}}
    assert spec_for("motion_detection").payload(True, state) == {
        "PIR": {"pir_state": 1, "pir_sen": 30}}


def test_payload_without_previous_state_still_has_the_shared_object():
    assert spec_for("motion_detection").payload(True, {}) == {"PIR": {"pir_state": 1}}


def test_unknown_device_values_parse_as_none():
    assert spec_for("night_vision").parse({"NightVisionMode": 9}) is None
    assert spec_for("security_mode").parse({"scene_mode": {"mode": 7}}) is None
    assert spec_for("camera_on").parse({}) is None
    assert spec_for("motion_sensitivity").parse({"PIR": {"pir_sen": "?"}}) is None


def test_validate_rejects_wrong_types_and_ranges():
    with pytest.raises(ValueError):
        spec_for("status_led").validate("yes")
    with pytest.raises(ValueError):
        spec_for("night_vision").validate("night_vision")  # not an option
    with pytest.raises(ValueError):
        spec_for("security_mode").validate("vacation")
    with pytest.raises(ValueError):
        spec_for("motion_sensitivity").validate(101)
    with pytest.raises(ValueError):
        spec_for("motion_sensitivity").validate(-1)
    with pytest.raises(ValueError):
        spec_for("motion_sensitivity").validate(True)
    spec_for("motion_sensitivity").validate(0)
    spec_for("motion_sensitivity").validate(100)
    spec_for("night_vision").validate("b_w_night_vision")
    spec_for("status_led").validate(True)


def test_as_dict_is_json_ready():
    assert spec_for("night_vision").as_dict() == {
        "key": "night_vision", "level": "camera", "platform": "select",
        "options": ["b_w_night_vision", "spotlight_night_vision", "turn_off"],
        "min": None, "max": None, "step": 1,
    }


def test_number_bounds_come_from_the_device():
    spec: ControlSpec = spec_for("motion_sensitivity")
    assert (spec.min, spec.max, spec.step) == (0, 100, 1)
    assert spec.normalize(78) == 78


# --- spotlight: AppAction/VisualSwitch, 5 = on, 6 = off --------------------
def test_spotlight_is_an_app_action_with_brightness():
    spec = spec_for("spotlight")
    assert spec.action_id == "VisualSwitch"
    assert spec.payload(True, STATE) == {"vision_state": 5, "spotlight_bri": 50}
    assert spec.payload(False, SPOTLIGHT_STATE) == {"vision_state": 6,
                                                    "spotlight_bri": 50}


def test_spotlight_reads_vision_state():
    assert spec_for("spotlight").parse(SPOTLIGHT_STATE) is True
    assert spec_for("spotlight").parse(STATE) is None      # not reported yet
    assert spec_for("spotlight").parse({"vision_state": 9}) is None


def test_spotlight_defaults_to_off_before_the_device_reports():
    assert spec_for("spotlight").default is False


# --- number controls: spotlight brightness and speaker volume --------------
def test_spotlight_brightness_payload():
    spec = spec_for("spotlight_brightness")
    assert spec.platform == "number"
    assert spec.payload(70, STATE) == {"SpotlightBrightness": 70}
    assert (spec.min, spec.max, spec.step) == (1, 100, 1)


def test_spotlight_brightness_reads_both_spellings():
    spec = spec_for("spotlight_brightness")
    # The reply to the slider echoes the request key...
    assert spec.parse({"SpotlightBrightness": 60}) == 60
    # ...while DeviceProperty and the switch's AppActionReply use spotlight_bri.
    assert spec.parse({"spotlight_bri": 80}) == 80
    assert spec.parse(STATE) is None
    assert spec.default == 50


def test_speaker_volume_payload_and_parse():
    spec = spec_for("speaker_volume")
    assert spec.platform == "number"
    assert spec.payload(40, STATE) == {"speaker_vol": 40}
    assert spec.parse({"speaker_vol": 40}) == 40
    assert (spec.min, spec.max, spec.step) == (0, 100, 1)


@pytest.mark.parametrize(("key", "bad"), [
    ("spotlight_brightness", 0),
    ("spotlight_brightness", 101),
    ("spotlight_brightness", "high"),
    ("speaker_volume", -1),
    ("speaker_volume", 101),
])
def test_number_validation_rejects_out_of_range(key, bad):
    with pytest.raises(ValueError):
        spec_for(key).validate(bad)
