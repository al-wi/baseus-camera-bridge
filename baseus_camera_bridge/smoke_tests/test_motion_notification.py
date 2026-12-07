"""Exercise the documented mobile motion alert through Home Assistant and the bridge."""
from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from pathlib import Path
from types import MappingProxyType, SimpleNamespace

import yaml
from aiohttp import web
from custom_components.baseus_camera_bridge import coordinator as coordinator_module
from custom_components.baseus_camera_bridge import event as event_platform
from custom_components.baseus_camera_bridge.const import DOMAIN
from custom_components.baseus_camera_bridge.motion import MotionImageView
from homeassistant import auth, loader
from homeassistant.auth.const import GROUP_ID_USER
from homeassistant.components.http import KEY_HASS
from homeassistant.components.http.auth import async_setup_auth
from homeassistant.config_entries import ConfigEntries, ConfigEntry, ConfigEntryState, current_entry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import frame, restore_state, trigger
from homeassistant.helpers.entity_platform import EntityPlatform
from homeassistant.helpers.script import Script, async_validate_actions_config
from homeassistant.util import dt as dt_util

from baseus_bridge.api import Runtime, build_app
from baseus_bridge.cloud import Camera
from baseus_bridge.control import MAX_THUMBNAIL_BYTES, ControlService


async def test_motion_burst_notifies_with_the_exact_image_or_text_only(
    tmp_path, aiohttp_client, monkeypatch,
):
    release_slow = asyncio.Event()
    started_slow = asyncio.Event()
    first_image = b"\xff\xd8first"
    second_image = b"\xff\xd8second"

    async def thumbnail(request):
        match request.match_info["name"]:
            case "slow":
                started_slow.set()
                await release_slow.wait()
                return web.Response(body=first_image)
            case "fast":
                return web.Response(body=second_image)
            case "oversized":
                return web.Response(body=b"\xff" * (MAX_THUMBNAIL_BYTES + 1))
        return web.Response(status=502)

    source = web.Application()
    source.router.add_get("/{name}", thumbnail)
    source_client = await aiohttp_client(source)
    camera = Camera(
        name="Backyard", slug="backyard", host="127.0.0.1", device_sn="CAM",
        p2p_password="", channel=0, camera_sn="CAM", station_sn=None,
        is_homebase_child=False,
    )
    settings = SimpleNamespace(rtsp_port=8554, rtsp_username="", rtsp_password="", api_token="tok")
    control = ControlService(settings, [], [camera])
    bridge = await aiohttp_client(build_app(Runtime(settings, "iid", [camera], [], control, None)))

    async def motion(name, at):
        await control._store_event(camera, {
            "thumb_create": int(at.timestamp() * 1000),
            "thumb_url": str(source_client.make_url(f"/{name}")),
        })

    readme = Path(__file__).resolve().parents[2] / "README.md"
    section = readme.read_text().split(
        "## Automation example: send a motion snapshot to your phone", 1,
    )[1]
    example = yaml.safe_load(section.split("```yaml\n", 1)[1].split("```", 1)[0])
    entity_id = example["triggers"][0]["entity_id"]
    lock_id = example["conditions"][1]["entity_id"]
    now = dt_util.utcnow()
    await motion("fast", now - timedelta(seconds=5))  # present before HA starts

    hass = HomeAssistant(str(tmp_path))
    loader.async_setup(hass)
    frame.async_setup(hass)
    dr.async_setup(hass)
    await dr.async_load(hass, load_empty=True)
    hass.config_entries = ConfigEntries(hass, {})
    await hass.config_entries.async_initialize()
    await er.async_load(hass, load_empty=True)
    hass.auth = await auth.auth_manager_from_config(hass, [], [])
    await restore_state.async_load(hass, load_empty=True)
    entry = ConfigEntry(
        data={"host": bridge.server.host, "port": bridge.server.port, "token": "tok"},
        discovery_keys=MappingProxyType({}), domain=DOMAIN, minor_version=1, options={},
        source="user", state=ConfigEntryState.LOADED, subentries_data=None,
        title="Baseus", unique_id="iid", version=1,
    )
    hass.config_entries._entries[entry.entry_id] = entry
    # The test bridge uses a loopback IP and needs no HA DNS discovery.
    monkeypatch.setattr(coordinator_module, "async_get_clientsession", lambda _: bridge.session)
    entry_context = current_entry.set(entry)
    try:
        coordinator = entry.runtime_data = coordinator_module.BaseusCoordinator(hass, entry)
    finally:
        current_entry.reset(entry_context)
    notices = []

    async def notify(call):
        notices.append(call.data["data"])

    hass.services.async_register("notify", "mobile_app_your_phone", notify)
    hass.states.async_set(lock_id, "locked")
    http = web.Application()
    http[KEY_HASS] = hass
    await async_setup_auth(hass, http)
    MotionImageView().register(hass, http, http.router)
    ha = await aiohttp_client(http)
    user = await hass.auth.async_create_user("Viewer", group_ids=[GROUP_ID_USER])
    refresh_token = await hass.auth.async_create_refresh_token(user, "http://localhost/")
    headers = {"Authorization": f"Bearer {hass.auth.async_create_access_token(refresh_token)}"}

    async def poll():
        await coordinator.async_refresh()
        await hass.async_block_till_done()

    async def on_motion(variables, context=None):
        await script.async_run(variables, context=context)

    try:
        actions = await async_validate_actions_config(hass, cv.SCRIPT_SCHEMA([
            *example["conditions"], *example["actions"],
        ]))
        script = Script(
            hass, actions, example["alias"], "automation",
            script_mode=example["mode"], max_runs=example["max"],
        )
        await trigger.async_setup(hass)
        triggers = await trigger.async_validate_trigger_config(
            hass, cv.TRIGGER_SCHEMA(example["triggers"]),
        )
        detach = await trigger.async_initialize_triggers(
            hass, triggers, on_motion, "automation", example["alias"], lambda *_: None,
        )
        assert detach is not None
        try:
            await poll()
            platform = EntityPlatform(
                hass=hass, logger=logging.getLogger(__name__), domain="event",
                platform_name=DOMAIN, platform=event_platform,
                scan_interval=timedelta(seconds=30), entity_namespace=None,
            )
            platform.config_entry = entry
            event = event_platform.BaseusMotionEvent(coordinator, camera.slug)
            event.entity_id = entity_id
            await platform.async_add_entities([event])
            assert hass.states.get(entity_id) is not None
            await poll()
            assert not notices

            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(motion("slow", now - timedelta(seconds=4)))
                await asyncio.wait_for(started_slow.wait(), 2)
                await motion("fast", now - timedelta(seconds=3))
                release_slow.set()
            await motion("broken", now - timedelta(seconds=2))
            await motion("oversized", now - timedelta(seconds=1))
            await poll()
            assert len(notices) == 4
            assert all("image" not in notice for notice in notices[2:])
            images = [notice["image"] for notice in notices[:2]]
            assert images[0] != images[1]
            for url, expected in zip(images, (second_image, first_image), strict=True):
                assert (await ha.get(url)).status == 401
                async with ha.get(url, headers=headers) as response:
                    assert response.status == 200
                    assert response.content_type == "image/jpeg"
                    assert await response.read() == expected

            await poll()
            assert len(notices) == 4
            await motion("fast", now - timedelta(seconds=61))
            await poll()
            hass.states.async_set(lock_id, "unlocked")
            await motion("fast", now)
            await poll()
            assert len(notices) == 4
        finally:
            detach()
    finally:
        await hass.async_stop(force=True)
