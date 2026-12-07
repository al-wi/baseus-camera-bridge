"""Wiring test for the `listen` subcommand (no network, no account login)."""
from __future__ import annotations

from pathlib import Path

import pytest

from baseus_bridge import __main__ as cli
from baseus_bridge.config import Settings
from baseus_bridge.mqtt import MqttParams


def make_settings() -> Settings:
    return Settings(
        account="a", password="p", region="AUTO", country_code="1",
        stream_quality="hd", always_on=False, start_timeout=60, close_after=30,
        rtsp_port=8554, webrtc_port=8889, hls_port=8888, rtsp_username="",
        rtsp_password="", api_token="tok", log_level="info",
        data_dir=Path("/data"), runtime_dir=Path("/run"),
    )


async def test_listen_prints_what_the_broker_pushes(monkeypatch, capsys):
    params = MqttParams(host="h", port=8883, username="u", password="p",
                        client_id="c", publish="pub", subscribe="sub")
    started: list[MqttParams] = []

    class FakeCloud:
        token = "stored-token"          # a stored session: no login

        def login(self):  # pragma: no cover - must not be called
            raise AssertionError("listen must not log in when a token exists")

    class FakeClient:
        def __init__(self, params, loop=None, on_message=None):
            self.params = params
            self.on_message = on_message
            started.append(params)

        def start(self) -> None:
            return None

        def wait_connected(self, timeout: float = 20.0) -> bool:
            self.on_message({"method": "DeviceNotify", "notifyId": "DeviceProperty",
                             "payload": {"PIR": {"pir_state": 1, "pir_sen": 40}},
                             "expands": {"sn": "CAM1"}})
            return True

        def stop(self) -> None:
            return None

    monkeypatch.setattr(cli, "_cloud", lambda settings: FakeCloud())
    monkeypatch.setattr(cli, "fetch_params", lambda cloud: params)
    monkeypatch.setattr(cli, "BaseusMqtt", FakeClient)

    assert await cli._listen(make_settings(), 0.01) == 0
    out = capsys.readouterr().out
    assert started and started[0].subscribe == "sub"
    assert "DeviceProperty" in out
    assert "pir_sen" in out


async def test_listen_fails_when_the_broker_refuses(monkeypatch):
    params = MqttParams(host="h", port=8883, username="u", password="p",
                        client_id="c", publish="pub", subscribe="sub")
    stopped = False

    class FakeCloud:
        token = "t"

    class FakeClient:
        def __init__(self, params, loop=None, on_message=None):
            pass

        def start(self) -> None:
            return None

        def wait_connected(self, timeout: float = 20.0) -> bool:
            return False

        def stop(self) -> None:
            nonlocal stopped
            stopped = True

    monkeypatch.setattr(cli, "_cloud", lambda settings: FakeCloud())
    monkeypatch.setattr(cli, "fetch_params", lambda cloud: params)
    monkeypatch.setattr(cli, "BaseusMqtt", FakeClient)

    with pytest.raises(SystemExit):
        await cli._listen(make_settings(), 0.01)
    assert stopped
