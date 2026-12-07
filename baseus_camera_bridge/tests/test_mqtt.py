"""Tests for the MQTT control link: message shape, wake, replies, state."""
from __future__ import annotations

import asyncio
import json
import time
from dataclasses import asdict, replace
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.reasoncodes import ReasonCode

from baseus_bridge import control as control_mod
from baseus_bridge import mqtt as mqtt_mod
from baseus_bridge.api import Runtime, build_app
from baseus_bridge.cloud import BaseusCloud, Camera, Station
from baseus_bridge.config import Settings
from baseus_bridge.control import ControlNotApplied, ControlService
from baseus_bridge.controls import spec_for
from baseus_bridge.mqtt import MqttError, MqttParams, envelope, fetch_params, wake_envelope

CAMERA = Camera(
    name="Haustür", slug="haust-r", host="10.0.0.2", device_sn="BASE",
    p2p_password="pw", channel=0, camera_sn="CAM1", station_sn="BASE",
    is_homebase_child=True, product_id="QRTHWZRICN", wake_key="wk",
    info={"camera_on": 1, "light_status": 0, "PIR": {"pir_state": 1, "pir_sen": 78},
          "NightVisionMode": 0, "scene_mode": {"mode": 0, "status": 3, "plan": []},
          "alert_voice": 0},
)
STATION = Station(sn="BASE", name="Home", model="H1", host="10.0.0.2",
                  p2p_password="pw", product_id="OOSEKOCHQL", wake_key="wk")

PARAMS = MqttParams(host="broker", port=8883, username="u", password="p",
                    client_id="cid", publish="pub", subscribe="sub")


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


class FakeClient:
    """Records what would be published and answers like the device does."""

    def __init__(self, service: ControlService, loop, *, reply=True, applied=None,
                 result=True, code=0, msg=""):
        self.service = service
        self.loop = loop
        self.reply = reply
        self.applied = applied
        self.result = result
        self.code = code
        self.msg = msg
        self.published: list[dict] = []
        self.actions: list[dict] = []
        self.wakes: list[dict] = []
        self.connected = asyncio.Event()
        self.connected.set()
        self.last_error = None
        self._seq = 0

    def next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def publish_control(self, sn, payload, product_id="", wake_key="", seq=None):
        self.published.append({"sn": sn, "payload": payload, "product_id": product_id,
                               "wake_key": wake_key, "seq": seq})
        if self.reply:
            body = {
                "method": "AppControlReply", "seq": str(seq), "result": self.result,
                "code": self.code, "msg": self.msg,
                "payload": payload if self.applied is None else self.applied,
                "expands": {"sn": sn},
            }
            self.loop.call_soon_threadsafe(self.service._on_message, body)
        return seq

    def publish_action(self, action_id, sn, payload, product_id="", seq=None):
        self.actions.append({"action_id": action_id, "sn": sn,
                             "payload": payload, "seq": seq})
        if self.reply:
            body = {
                "method": "AppActionReply", "actionId": action_id, "seq": str(seq),
                "result": True, "code": 0, "msg": "success",
                "payload": payload if self.applied is None else self.applied,
                "expands": {"sn": sn},
            }
            self.loop.call_soon_threadsafe(self.service._on_message, body)
        return seq

    def publish_wake(self, sn, product_id, wake_key, seq=None):
        self.wakes.append({"sn": sn, "product_id": product_id, "wake_key": wake_key})
        return seq

    def stop(self):
        self.connected.clear()


@pytest.fixture
def service(monkeypatch):
    monkeypatch.setattr(control_mod, "WAKE_FRESH", 45.0)
    svc = ControlService(make_settings(), [STATION], [CAMERA])
    return svc


def attach(svc, monkeypatch, **kwargs) -> FakeClient:
    client = FakeClient(svc, asyncio.get_running_loop(), **kwargs)
    svc.client = client
    # The device just talked, so writes skip the wake wait; the wake test sets
    # an old timestamp explicitly.
    svc._last_seen[CAMERA.camera_sn] = time.monotonic()
    return client


# --- message shape ---------------------------------------------------------
def test_envelope_matches_the_app():
    body = envelope("SN1", {"camera_on": 1}, 7, timeout_ms=1000, product_id="P1")
    assert body["method"] == "AppControl"
    assert body["payload"] == {"camera_on": 1}
    assert body["seq"] == "7"
    assert body["expands"]["sn"] == "SN1"
    assert body["expands"]["productId"] == "P1"
    assert body["expands"]["expire"] > 0


def test_wake_envelope_matches_the_app():
    body = wake_envelope("SN1", "P1", "WK", 3)
    assert body["method"] == "Action"
    assert body["actionId"] == "WatchDevice"
    assert body["payload"]["mode"] == 1
    assert body["expands"] == {"productId": "P1", "sn": "SN1", "wake_key": "WK"}
    assert body["seq"] == "3"


def test_fetch_params_requires_every_field():
    class Cloud:
        def _xm_post(self, action, body):
            assert action == "GetUserMQTTS"
            return {"payload": {"host": "h", "port": 8883, "username": "u",
                                "password": "p", "client_id": "c",
                                "publish": "pub", "subscribe": "sub"}}

    params = fetch_params(Cloud())
    assert params.url == "ssl://h:8883"
    assert (params.publish, params.subscribe) == ("pub", "sub")

    class Bad(Cloud):
        def _xm_post(self, action, body):
            return {"payload": {"host": "h", "password": "do-not-log"}}

    with pytest.raises(MqttError) as exc:
        fetch_params(Bad())
    assert "do-not-log" not in str(exc.value)


@pytest.mark.parametrize("port", [65536, "bad-port"])
def test_fetch_params_rejects_unusable_ports(port):
    cloud = SimpleNamespace(_xm_post=lambda *_: {"payload": asdict(PARAMS) | {"port": port}})
    with pytest.raises(MqttError, match="invalid port"):
        fetch_params(cloud)


# --- writing ---------------------------------------------------------------
async def test_set_publishes_and_returns_the_applied_value(service, monkeypatch):
    client = attach(service, monkeypatch)
    value = await service.set(CAMERA, spec_for("status_led"), True)
    assert value is True
    assert client.published == [{
        "sn": "CAM1", "payload": {"light_status": 1}, "product_id": "QRTHWZRICN",
        "wake_key": "", "seq": 1,
    }]
    assert service.controls(CAMERA)["status_led"] is True


async def test_set_wakes_a_sleeping_camera_once(service, monkeypatch):
    client = attach(service, monkeypatch)
    # Quiet for an hour: the wake must not depend on the host's uptime.
    service._last_seen[CAMERA.camera_sn] = time.monotonic() - 3600
    await service.set(CAMERA, spec_for("camera_on"), False)
    assert client.wakes == [{"sn": "CAM1", "product_id": "QRTHWZRICN", "wake_key": "wk"}]
    # The reply marked the device as seen, so the next write skips the wake.
    await service.set(CAMERA, spec_for("camera_on"), True)
    assert len(client.wakes) == 1


async def test_set_reports_a_device_refusal(service, monkeypatch):
    attach(service, monkeypatch, result=False, code=200001, msg="do not support thing!",
           applied={})
    with pytest.raises(ControlNotApplied, match="200001"):
        await service.set(CAMERA, spec_for("security_mode"), "away")


async def test_set_reports_a_mismatched_read_back(service, monkeypatch):
    attach(service, monkeypatch, applied={"light_status": 1})
    with pytest.raises(ControlNotApplied, match="read back"):
        await service.set(CAMERA, spec_for("status_led"), False)


async def test_select_read_back_is_compared_as_api_values(service, monkeypatch):
    attach(service, monkeypatch, applied={"NightVisionMode": 1})
    assert await service.set(
        CAMERA, spec_for("night_vision"), "spotlight_night_vision"
    ) == "spotlight_night_vision"


async def test_empty_reply_is_accepted(service, monkeypatch):
    attach(service, monkeypatch, applied={})
    assert await service.set(CAMERA, spec_for("night_vision"), "turn_off") == "turn_off"
    assert service.controls(CAMERA)["night_vision"] == "turn_off"


async def test_silent_device_times_out(service, monkeypatch):
    attach(service, monkeypatch, reply=False)
    monkeypatch.setattr(control_mod, "REPLY_TIMEOUT", 0.2)
    with pytest.raises(ControlNotApplied, match="did not answer"):
        await service.set(CAMERA, spec_for("camera_on"), False)


async def test_set_validates_before_publishing(service, monkeypatch):
    client = attach(service, monkeypatch)
    with pytest.raises(ValueError):
        await service.set(CAMERA, spec_for("night_vision"), "nope")
    assert client.published == []


async def test_set_without_a_link(service):
    with pytest.raises(control_mod.ControlUnavailable):
        await service.set(CAMERA, spec_for("camera_on"), False)


# --- state -----------------------------------------------------------------
async def test_device_property_updates_the_state(service, monkeypatch):
    attach(service, monkeypatch)
    service._on_message({
        "method": "DeviceNotify", "notifyId": "DeviceProperty",
        "payload": {"PIR": {"pir_state": 0, "pir_sen": 40}},
        "expands": {"sn": "CAM1"},
    })
    controls = service.controls(CAMERA)
    assert controls["motion_detection"] is False
    assert controls["motion_sensitivity"] == 40


def test_state_is_seeded_from_the_cloud(service):
    controls = service.controls(CAMERA)
    assert controls["camera_on"] is True
    assert controls["security_mode"] == "home"
    assert controls["night_vision"] == "b_w_night_vision"
    assert controls["motion_sensitivity"] == 78


def test_seed_keeps_live_values_and_fills_unknown_ones(service):
    service._on_message({"method": "DeviceNotify", "notifyId": "DeviceProperty",
                         "payload": {"camera_on": 0}, "expands": {"sn": "CAM1"}})
    service.seed([STATION], [CAMERA])
    controls = service.controls(CAMERA)
    assert controls["camera_on"] is False          # the live push wins
    assert controls["motion_sensitivity"] == 78    # the cloud fills the rest


def test_seed_fills_a_new_device_from_the_cloud(service):
    other = Camera(name="Garten", slug="garten", host="10.0.0.2", device_sn="BASE",
                   p2p_password="pw", channel=1, camera_sn="CAM2", station_sn="BASE",
                   info={"camera_on": 1, "NightVisionMode": 2})
    service.seed([STATION], [CAMERA, other])
    assert service.controls(other) == {"camera_on": True, "night_vision": "turn_off",
                                       "spotlight": False,
                                       "spotlight_brightness": 50}


async def test_mqtt_recovers_and_resumes_controls_and_motion(
    aiohttp_client, tmp_path, monkeypatch,
):
    settings = make_settings(data_dir=tmp_path)
    session_file = tmp_path / "session.json"
    session_file.write_text(json.dumps({"token": "stored", "host": "https://cloud"}))
    cloud = BaseusCloud("a", "p", session_path=session_file)
    loop = asyncio.get_running_loop()
    retry_started = asyncio.Event()
    allow_fetch = Event()
    tokens = []

    def fetch(url, *, headers, data, timeout):
        assert headers["Action"] == "GetUserMQTTS"
        tokens.append(headers["Authorization"])
        if len(tokens) == 1:
            raise requests.ConnectionError("Baseus API is temporarily down")
        loop.call_soon_threadsafe(retry_started.set)
        assert allow_fetch.wait(4)
        return SimpleNamespace(json=lambda: {"payload": asdict(PARAMS)})

    monkeypatch.setattr(cloud._session, "post", fetch)
    monkeypatch.setattr(control_mod, "MQTT_RETRY_MIN", 0.01)
    transport_started = asyncio.Event()
    paho = Mock()
    paho.subscribe.return_value = (0, 1)

    def start_transport():
        paho.on_connect_fail(paho, None)
        transport_started.set()

    def emit(body):
        paho.on_message(paho, None, SimpleNamespace(payload=json.dumps(body).encode()))

    def apply(topic, message, qos):
        body = json.loads(message)
        emit({"method": "AppControlReply", "seq": body["seq"], "result": True,
              "payload": body["payload"], "expands": {"sn": body["expands"]["sn"]}})
        return SimpleNamespace(rc=0)

    paho.loop_start.side_effect = start_transport
    paho.publish.side_effect = apply
    monkeypatch.setattr(mqtt_mod.mqtt, "Client", lambda **kwargs: paho)
    service = ControlService(settings, [STATION], [CAMERA], cloud=cloud)
    runtime = Runtime(settings, "iid", [CAMERA], [STATION], service, None)
    api = await aiohttp_client(build_app(runtime))
    auth = {"Authorization": "Bearer tok"}

    async def read_state():
        async with api.get("/api/state", headers=auth) as response:
            assert response.status == 200
            return await response.json()

    def connect():
        paho.on_connect(paho, None, None, 0)

    def acknowledge(code):
        paho.on_subscribe(paho, None, 1, [ReasonCode(PacketTypes.SUBACK, identifier=code)], None)

    service.start()
    try:
        async with asyncio.timeout(4):
            await retry_started.wait()
            state = (await read_state())["stations"][0]
            assert state["control_session"] == "error"
            assert "settings unavailable" in state["last_error"]
            allow_fetch.set()
            await transport_started.wait()
            state = (await read_state())["stations"][0]
            assert state["control_session"] == "error"
            assert "cannot connect" in state["last_error"]

            connect()
            assert (await read_state())["stations"][0]["control_session"] != "connected"
            acknowledge(128)
            assert "subscription refused" in (await read_state())["stations"][0]["last_error"]
            paho.on_disconnect(paho, None, None, "lost connection")
            connect()
            acknowledge(1)
            assert (await read_state())["stations"][0]["control_session"] == "connected"

            paho.on_disconnect(paho, None, None, "lost connection")
            state = (await read_state())["stations"][0]
            assert state["control_session"] == "error"
            assert "lost connection" in state["last_error"]
            control = {"target": CAMERA.slug, "control": "status_led", "value": True}
            async with api.post("/api/controls", json=control, headers=auth) as response:
                assert response.status == 503

            connect()
            acknowledge(1)
            emit({"method": "DeviceNotify", "notifyId": "EventThumb",
                  "payload": {"sn": CAMERA.camera_sn, "thumb_create": 1234000},
                  "expands": {"sn": CAMERA.camera_sn}})
            async with api.post("/api/controls", json=control, headers=auth) as response:
                assert response.status == 200
                assert (await response.json())["value"] is True
            state = await read_state()
            assert state["stations"][0]["control_session"] == "connected"
            assert state["stations"][0]["last_error"] is None
            assert state["cameras"][0]["last_event"]["at"] == 1234
            assert state["cameras"][0]["controls"]["status_led"] is True
            assert tokens == ["stored", "stored"]
    finally:
        allow_fetch.set()
        await service.stop()


def test_unknown_reply_is_ignored(service):
    service._on_message({"method": "AppControlReply", "seq": "999", "payload": {}})
    service._on_message({"method": "AppControlReply", "seq": "not-a-number"})


async def test_json_round_trip_of_a_published_body(service, monkeypatch):
    client = attach(service, monkeypatch)
    await service.set(CAMERA, spec_for("motion_sensitivity"), 55)
    body = json.loads(json.dumps(client.published[0]["payload"]))
    assert body == {"PIR": {"pir_state": 1, "pir_sen": 55}}


# --- motion events ---------------------------------------------------------
async def test_motion_event_stores_the_thumbnail(service, monkeypatch):
    attach(service, monkeypatch)
    monkeypatch.setattr(service, "_download",
                        lambda url: asyncio.sleep(0, result=b"\xff\xd8thumb"))

    service._on_message({
        "method": "DeviceNotify", "notifyId": "EventThumb",
        "payload": {"sn": "CAM1", "thumb_url": "https://x/y.jpg",
                    "thumb_path": "eu-ipc-s3/iv/QRTHWZRICN/CAM1/1796507077866.jpg",
                    "thumb_create": 1796507104677, "channel": 0},
        "expands": {"sn": "CAM1"},
    })
    await asyncio.sleep(0.05)

    event, = service.motion_events(CAMERA)
    assert event["at"] == 1796507104.677
    assert event["has_image"] is True
    assert service.motion_image(CAMERA, event["id"]) == b"\xff\xd8thumb"


async def test_motion_event_matches_by_sn_not_channel(service, monkeypatch):
    attach(service, monkeypatch)
    monkeypatch.setattr(service, "_download",
                        lambda url: asyncio.sleep(0, result=b"\xff\xd8thumb"))
    # The device reports channel 0 for this camera, while we know it as channel 1.
    service._on_message({"method": "DeviceNotify", "notifyId": "EventThumb",
                         "payload": {"sn": "CAM1", "thumb_url": "https://x/y.jpg",
                                     "thumb_create": 1796507104677, "channel": 0}})
    await asyncio.sleep(0.05)
    event, = service.motion_events(CAMERA)
    assert event["sn"] == CAMERA.camera_sn


async def test_motion_event_for_an_unknown_camera_is_ignored(service, monkeypatch):
    attach(service, monkeypatch)
    service._on_message({"method": "DeviceNotify", "notifyId": "EventThumb",
                         "payload": {"sn": "OTHER", "thumb_url": "https://x/y.jpg",
                                     "thumb_create": 1, "channel": 0}})
    await asyncio.sleep(0.05)
    assert not service.motion_events(CAMERA)


async def test_motion_event_without_a_url_still_records_time(service, monkeypatch):
    attach(service, monkeypatch)
    service._on_message({"method": "DeviceNotify", "notifyId": "EventThumb",
                         "payload": {"sn": "CAM1", "thumb_create": 1796507104677}})
    await asyncio.sleep(0.05)
    event, = service.motion_events(CAMERA)
    assert event["at"] == 1796507104.677
    assert event["has_image"] is False


async def test_motion_history_evicts_old_attachments_without_aliasing(service, monkeypatch):
    async def download(url):
        return url.encode()

    monkeypatch.setattr(service, "_download", download)
    await service._store_event(CAMERA, {"thumb_create": 0, "thumb_url": "oldest"})
    first, = service.motion_events(CAMERA)
    limit = control_mod.MOTION_HISTORY_SIZE
    for i in range(1, limit + 1):
        await service._store_event(CAMERA, {"thumb_create": i, "thumb_url": str(i)})
    await service._store_event(CAMERA, {"thumb_create": limit, "thumb_url": "duplicate"})

    events = service.motion_events(CAMERA)
    assert [event["at"] for event in events] == [i / 1000 for i in range(1, limit + 1)]
    assert service.motion_image(CAMERA, first["id"]) is None
    assert service.motion_image(CAMERA, events[-1]["id"]) == str(limit).encode()


# --- spotlight goes out as an AppAction ------------------------------------
async def test_spotlight_switch_uses_the_app_action(service, monkeypatch):
    client = attach(service, monkeypatch)
    assert await service.set(CAMERA, spec_for("spotlight"), True) is True
    assert client.actions == [{
        "action_id": "VisualSwitch", "sn": "CAM1",
        "payload": {"vision_state": 5, "spotlight_bri": 50}, "seq": 1,
    }]
    assert client.published == []
    assert service.controls(CAMERA)["spotlight"] is True


async def test_spotlight_appears_before_the_device_reports(service):
    assert service.controls(CAMERA)["spotlight"] is False


async def test_action_reply_is_correlated_by_seq(service, monkeypatch):
    attach(service, monkeypatch, applied={"vision_state": 6, "spotlight_bri": 50,
                                          "result": 0})
    assert await service.set(CAMERA, spec_for("spotlight"), False) is False


def test_action_envelope_matches_the_app():
    from baseus_bridge.mqtt import action_envelope

    body = action_envelope("VisualSwitch", "SN1",
                           {"vision_state": 5, "spotlight_bri": 50}, 9,
                           product_id="P1")
    assert body["method"] == "AppAction"
    assert body["actionId"] == "VisualSwitch"
    assert body["payload"] == {"vision_state": 5, "spotlight_bri": 50}
    assert body["seq"] == "9"
    assert body["expands"]["productId"] == "P1"


# --- number controls go out as AppControl ----------------------------------
def test_speaker_volume_seeds_from_the_cloud():
    camera = replace(CAMERA, info={**CAMERA.info, "speaker_vol": 70})
    svc = ControlService(make_settings(), [STATION], [camera])
    assert svc.controls(camera)["speaker_volume"] == 70


async def test_speaker_volume_is_an_app_control(service, monkeypatch):
    client = attach(service, monkeypatch)
    spec = spec_for("speaker_volume")
    assert await service.set(CAMERA, spec, 40) == 40
    assert client.published == [{"sn": "CAM1", "payload": {"speaker_vol": 40},
                                 "product_id": "QRTHWZRICN", "wake_key": "",
                                 "seq": 1}]
    assert client.actions == []


async def test_spotlight_brightness_is_an_app_control(service, monkeypatch):
    client = attach(service, monkeypatch)
    spec = spec_for("spotlight_brightness")
    assert await service.set(CAMERA, spec, 70) == 70
    assert client.published[0]["payload"] == {"SpotlightBrightness": 70}
