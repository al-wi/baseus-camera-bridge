"""Exercise the documented doorbell through Home Assistant and the real bridge API."""
from __future__ import annotations

import asyncio
import logging
import shlex
import socket
import sys
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from aiohttp import ClientSession
from custom_components.baseus_camera_bridge import camera
from custom_components.baseus_camera_bridge.api import BaseusBridgeClient
from custom_components.baseus_camera_bridge.const import DOMAIN
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.entity_platform import EntityPlatform, current_platform
from homeassistant.helpers.script import Script, async_validate_actions_config

from baseus_bridge.api import RUNTIME_KEY, Runtime, build_app
from baseus_bridge.cloud import Camera
from baseus_bridge.control import ControlService
from baseus_bridge.mediamtx import render
from baseus_bridge.mqtt import MqttError

SLUG = "front-door"
ENTITY_ID = "camera.front_door"
ACTION = "capture_live_snapshot"


@pytest.fixture
async def bridge(tmp_path, aiohttp_server):
    settings = SimpleNamespace(
        api_token="smoke-token", data_dir=tmp_path, rtsp_port=0,
        hls_port=0, webrtc_port=0, start_timeout=5, close_after=10,
        always_on=False, rtsp_username="viewer", rtsp_password="smoke-password",
    )
    cameras = [Camera(
        name="Front door", slug=SLUG, host="127.0.0.1", device_sn="CAM",
        p2p_password="", channel=0, camera_sn="CAM", station_sn=None,
        is_homebase_child=False,
    )]
    control = ControlService(settings, [], cameras)
    runtime = Runtime(settings, "smoke", cameras, [], control, None)
    yield settings, await aiohttp_server(build_app(runtime))


@pytest.fixture
async def home_assistant(tmp_path, bridge):
    settings, server = bridge
    hass = HomeAssistant(str(tmp_path))
    media = (tmp_path / "media").resolve()
    media.mkdir()
    hass.config.allowlist_external_dirs.add(str(media))
    try:
        async with ClientSession() as session:
            coordinator = SimpleNamespace(
                client=BaseusBridgeClient(session, server.host, server.port, settings.api_token),
                data={"cameras": [{"slug": SLUG}]},
                last_update_success=True,
                async_add_listener=lambda _: lambda: None,
            )
            entry = SimpleNamespace(runtime_data=coordinator, async_on_unload=lambda _: None)
            platform = EntityPlatform(
                hass=hass, logger=logging.getLogger(__name__), domain="camera",
                platform_name=DOMAIN, platform=camera, scan_interval=timedelta(seconds=30),
                entity_namespace=None,
            )
            token = current_platform.set(platform)
            try:
                entities = []
                await camera.async_setup_entry(hass, entry, entities.extend)
            finally:
                current_platform.reset(token)
            (entity,) = entities
            entity.hass = hass
            entity.entity_id = ENTITY_ID
            platform.domain_platform_entities[ENTITY_ID] = entity
            yield hass, media
    finally:
        await hass.async_stop(force=True)


@pytest.fixture
async def doorbell(home_assistant):
    hass, media = home_assistant
    readme = Path(__file__).resolve().parents[2] / "README.md"
    section = readme.read_text().split(
        "## Automation example: send a live snapshot when the doorbell rings", 1
    )[1]
    example = yaml.safe_load(section.split("```yaml\n", 1)[1].split("```", 1)[0])
    actions = example["actions"]
    capture = next(action for action in actions if action.get("action") == f"{DOMAIN}.{ACTION}")
    # Redirect the snapshot to the test's media directory, not the runner's /media.
    capture["data"]["filename"] = str(media / Path(capture["data"]["filename"]).name)
    notices = []

    async def notify(call):
        notices.append(dict(call.data))

    hass.services.async_register("notify", "mobile_app_your_phone", notify)
    hass.services.async_register("notify", "mobile_app_second_phone", notify)
    actions = await async_validate_actions_config(hass, cv.SCRIPT_SCHEMA(actions))
    script = Script(hass, actions, example["alias"], "automation")

    async def ring():
        notices.clear()
        await script.async_run(context=Context())
        assert len(notices) == 2
        return [notice["data"] for notice in notices]

    return ring


@asynccontextmanager
async def synthetic_stream(tmp_path, settings):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        settings.rtsp_port = sock.getsockname()[1]
    port = settings.rtsp_port
    config = yaml.safe_load(render(settings, [SimpleNamespace(slug=SLUG)]))
    config.update(rtspAddress=f"127.0.0.1:{port}", hls=False, webrtc=False)
    starts = tmp_path / "publisher-starts"
    publisher = tmp_path / "publish.py"
    ffmpeg = [
        "ffmpeg", "-nostdin", "-loglevel", "error", "-re", "-f", "lavfi",
        "-i", "testsrc2=size=128x96:rate=10", "-t", "30", "-an", "-c:v", "libx264",
        "-preset", "ultrafast", "-tune", "zerolatency", "-g", "5",
        "-f", "rtsp", "-rtsp_transport", "tcp", f"rtsp://127.0.0.1:{port}/{SLUG}",
    ]
    publisher.write_text(
        "import os\nfrom pathlib import Path\n"
        f"with Path({str(starts)!r}).open('a') as log: log.write('start\\n')\n"
        f"os.execvp('ffmpeg', {ffmpeg!r})\n"
    )
    config["paths"][SLUG]["runOnDemand"] = shlex.join([sys.executable, str(publisher)])
    config_path = tmp_path / "mediamtx.yml"
    config_path.write_text(yaml.safe_dump(config))
    log_path = tmp_path / "mediamtx.log"
    with log_path.open("wb") as log:
        process = await asyncio.create_subprocess_exec(
            "mediamtx", str(config_path), stdout=log, stderr=asyncio.subprocess.STDOUT
        )
    try:
        async with asyncio.timeout(5):
            while process.returncode is None:
                try:
                    _, writer = await asyncio.open_connection("127.0.0.1", port)
                except ConnectionRefusedError:
                    await asyncio.sleep(0.05)
                else:
                    writer.close()
                    await writer.wait_closed()
                    break
            else:
                pytest.fail("MediaMTX stopped before opening its RTSP listener")
        yield starts
    except Exception:
        print(log_path.read_text())
        raise
    finally:
        if process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=5)
            except TimeoutError:
                process.kill()
                await process.wait()


async def test_doorbell_captures_fresh_images_on_cold_and_warm_streams_without_mqtt(
    tmp_path, bridge, home_assistant, doorbell, monkeypatch,
):
    settings, server = bridge
    control = server.app[RUNTIME_KEY].control
    loop = asyncio.get_running_loop()
    fetch_attempted = asyncio.Event()

    def offline():
        loop.call_soon_threadsafe(fetch_attempted.set)
        raise MqttError("MQTT settings API is offline")

    monkeypatch.setattr(control, "_fetch_params", offline)
    _, media = home_assistant
    control.start()
    try:
        await asyncio.wait_for(fetch_attempted.wait(), 2)
        async with synthetic_stream(tmp_path, settings) as starts:
            assert not starts.exists()
            async with asyncio.timeout(10):
                cold = await doorbell()
                warm = await doorbell()
            assert starts.read_text().splitlines() == ["start"]
        assert control.state()["control_session"] == "error"
    finally:
        await control.stop()

    images = []
    for first, second in (cold, warm):
        assert first == second
        url = first["image"]
        assert url.startswith("/media/local/doorbell_")
        image = (media / Path(url).name).read_bytes()
        assert image.startswith(b"\xff\xd8") and image.endswith(b"\xff\xd9")
        images.append(image)
    assert images[0] != images[1]


async def test_doorbell_notifies_without_an_image_when_live_stream_stalls(
    tmp_path, bridge, home_assistant, doorbell,
):
    settings, _ = bridge
    _, media = home_assistant
    cached = tmp_path / "snapshots" / f"{SLUG}.jpg"
    cached.parent.mkdir()
    cached.write_bytes(b"old snapshot")
    disconnected = asyncio.Event()

    async def stall(reader, writer):
        try:
            await reader.read()
        finally:
            writer.close()
            await writer.wait_closed()
            disconnected.set()

    async with await asyncio.start_server(stall, "127.0.0.1", 0) as server:
        settings.rtsp_port = server.sockets[0].getsockname()[1]
        settings.start_timeout = 1
        async with asyncio.timeout(15):
            assert await doorbell() == [{}, {}]
            await disconnected.wait()

    assert not list(media.iterdir())
    assert cached.read_bytes() == b"old snapshot"


async def test_native_snapshot_rejects_a_path_outside_the_media_directory(
    tmp_path, home_assistant,
):
    hass, _ = home_assistant
    forbidden = tmp_path / "outside.jpg"
    with pytest.raises(ServiceValidationError, match="Snapshot path is not allowed"):
        await hass.services.async_call(
            DOMAIN, ACTION, {"filename": str(forbidden)},
            target={"entity_id": ENTITY_ID}, blocking=True,
        )
    assert not forbidden.exists()
