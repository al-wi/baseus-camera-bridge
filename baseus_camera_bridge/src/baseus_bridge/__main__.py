"""Command line entry point: ``baseus-bridge <subcommand>``.

  serve           run everything (default): MediaMTX + control sessions + API
  discover        print the redacted stations and cameras from the cloud
  dump            print the redacted raw cloud device list
  cmd             send one XM command to a station/camera (the research tool)
  monitor         print every command-channel push from a station
  listen          print every Baseus MQTT message (events, property pushes)
  decode-capture  decode XM commands out of a pcap of your own network
  video           the per-camera bridge, normally started by MediaMTX
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import socket
import stat
import sys
import time

from aiohttp import web

from . import __version__
from .api import API_PORT, Runtime, build_app
from .capture import decode_capture
from .cloud import SESSION_FILE, BaseusCloud, CloudError, camera_record
from .config import Settings, instance_id, load_settings
from .control import ControlService
from .discovery import send_discovery
from .mediamtx import MediaMtx, write_config
from .mqtt import BaseusMqtt, fetch_params
from .redact import redact
from .session import connect

log = logging.getLogger("baseus_bridge")

DISCOVERY_ATTEMPTS = 5
REFRESH_SEC = 900


def _setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO), stream=sys.stderr,
        format="%(asctime)s %(levelname)s %(name)s %(message)s")


def _cloud(settings: Settings) -> BaseusCloud:
    return BaseusCloud(settings.account, settings.password, settings.region,
                       settings.country_code,
                       session_path=settings.data_dir / SESSION_FILE)


def _discover(settings: Settings, cloud: BaseusCloud | None = None):
    """Read the device list, reusing the stored account session when possible."""
    cloud = cloud or _cloud(settings)
    if not cloud.token:
        cloud.login()
    stations, cameras = cloud.discover()
    log.info("cloud session via %s; %d station(s), %d camera(s)",
             cloud.resolved_region, len(stations), len(cameras))
    return stations, cameras


def _write_cameras(settings: Settings, cameras) -> None:
    path = settings.runtime_dir / "cameras.json"
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps([camera_record(c) for c in cameras]))
    os.chmod(tmp, stat.S_IRUSR | stat.S_IWUSR)  # 600
    os.replace(tmp, path)


def _lan_ip() -> str:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))  # sends nothing
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


def _log_urls(settings: Settings, cameras) -> None:
    ip = _lan_ip()
    for cam in cameras:
        status = "online" if cam.online else "OFFLINE"
        log.info("rtsp://%s:%d/%s  %s [%s]", ip, settings.rtsp_port, cam.slug,
                 cam.name, status)


# --- serve -----------------------------------------------------------------
async def _refresh_loop(settings: Settings, runtime: Runtime, mtx: MediaMtx,
                         cloud: BaseusCloud) -> None:
    while True:
        await asyncio.sleep(REFRESH_SEC)
        try:
            stations, cameras = await asyncio.to_thread(_discover, settings, cloud)
        except Exception as err:  # noqa: BLE001 - keep serving the old list
            log.warning("cloud refresh failed: %s", err)
            continue
        old = [c.slug for c in runtime.cameras]
        new = [c.slug for c in cameras]
        _write_cameras(settings, cameras)
        runtime.cameras = cameras
        runtime.stations = stations
        runtime.control.seed(stations, cameras)
        if new != old:
            log.info("camera set changed (%s -> %s); restarting MediaMTX", old, new)
            write_config(settings, cameras)
            await mtx.restart()


async def _serve() -> int:
    settings = load_settings()
    _setup_logging(settings.log_level)

    cloud = _cloud(settings)
    stations = cameras = None
    last_err = None
    for attempt in range(1, DISCOVERY_ATTEMPTS + 1):
        try:
            stations, cameras = await asyncio.to_thread(_discover, settings, cloud)
            break
        except Exception as err:  # noqa: BLE001 - report and retry
            last_err = err
            wait = min(30, 5 * attempt)
            log.warning("discovery attempt %d/%d failed: %s; retrying in %ds",
                        attempt, DISCOVERY_ATTEMPTS, err, wait)
            await asyncio.sleep(wait)
    if cameras is None:
        raise SystemExit(f"discovery failed after retries: {last_err}")
    if not cameras:
        raise SystemExit("no cameras discovered (nothing to serve)")

    _write_cameras(settings, cameras)
    config_path = write_config(settings, cameras)
    log.info("wrote %d path(s) to %s", len(cameras), config_path)

    mtx = MediaMtx(config_path)
    try:
        await mtx.start()
    except FileNotFoundError as err:
        raise SystemExit(f"cannot start MediaMTX: {err}") from err

    control = ControlService(settings, stations, cameras, cloud=cloud)
    await control.start()

    iid = instance_id(settings.data_dir)

    async def refresh() -> None:
        stations_, cameras_ = await asyncio.to_thread(_discover, settings, cloud)
        _write_cameras(settings, cameras_)
        runtime.cameras = cameras_
        runtime.stations = stations_
        control.seed(stations_, cameras_)

    runtime = Runtime(settings, iid, cameras, stations, control, refresh)

    app = build_app(runtime)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", API_PORT).start()
    log.info("API listening on 0.0.0.0:%d (Bearer token required)", API_PORT)

    await send_discovery(settings, iid)
    _log_urls(settings, cameras)

    refresher = asyncio.create_task(_refresh_loop(settings, runtime, mtx, cloud))
    try:
        rc = await mtx.wait()
        log.error("MediaMTX exited rc=%s", rc)
        return 1
    finally:
        refresher.cancel()
        await control.stop()
        await runner.cleanup()


# --- research subcommands --------------------------------------------------
def _resolve_target(settings: Settings, target: str) -> tuple[dict, str, int]:
    """Station SN or camera slug -> (PPP credentials, camera_sn, channel)."""
    stations, cameras = _discover(settings)
    for station in stations:
        if station.sn == target:
            return {
                "host": station.host, "device_sn": station.sn,
                "p2p_password": station.p2p_password, "channel": 0,
                "camera_sn": station.sn, "is_homebase_child": False,
            }, station.sn, 0
    for cam in cameras:
        if cam.slug == target:
            return {
                "host": cam.host, "device_sn": cam.device_sn,
                "p2p_password": cam.p2p_password, "channel": cam.channel,
                "camera_sn": cam.camera_sn,
                "is_homebase_child": cam.is_homebase_child,
            }, cam.camera_sn, cam.channel
    raise SystemExit(f"unknown target {target!r} (use a station SN or a camera slug)")


async def _cmd(settings: Settings, target: str, cmd: int, body: dict, timeout: float) -> int:
    creds, camera_sn, channel = _resolve_target(settings, target)
    session = await connect(creds)
    session.on_push = lambda c, obj: log.info("push cmd=%s %s", c,
                                              json.dumps(redact(obj), ensure_ascii=False))
    try:
        payload = {"camera_sn": camera_sn, "channel": channel} | body
        log.info("cmd %d -> %s", cmd, json.dumps(redact(payload), ensure_ascii=False))
        started = time.monotonic()
        resp = await session.request(cmd, payload, timeout=timeout)
        elapsed = (time.monotonic() - started) * 1000
        print(f"{elapsed:.0f} ms")
        print(json.dumps(redact(resp), indent=2, ensure_ascii=False))
    finally:
        session.close()
    return 0


async def _monitor(settings: Settings, target: str) -> int:
    creds, _camera_sn, _channel = _resolve_target(settings, target)

    def on_push(cmd: int, obj: dict) -> None:
        print(json.dumps({"cmd": cmd, "json": redact(obj)}, ensure_ascii=False), flush=True)

    session = await connect(creds)
    session.on_push = on_push
    log.info("monitoring %s; toggle a setting in the Baseus app (Ctrl-C to stop)", target)
    try:
        await session.dead.wait()
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        session.close()
    return 0


async def _listen(settings: Settings, seconds: float) -> int:
    """Print every message on the account's Baseus MQTT topic.

    Reuses the stored account session, so it does not log the phone app out.
    Useful for finding out what the device pushes for events (motion, alarm).
    """
    cloud = _cloud(settings)
    if not cloud.token:
        cloud.login()
    params = await asyncio.to_thread(fetch_params, cloud)
    print(f"listening on {params.subscribe} for {seconds:.0f}s (Ctrl-C to stop)",
          flush=True)

    def on_message(body: dict) -> None:
        body = {"t": time.strftime("%H:%M:%S"), **redact(body)}
        print(json.dumps(body, ensure_ascii=False), flush=True)

    client = BaseusMqtt(params, loop=asyncio.get_running_loop(), on_message=on_message)
    client.start()
    if not await asyncio.to_thread(client.wait_connected):
        raise SystemExit("cannot connect to the Baseus MQTT broker")
    try:
        await asyncio.sleep(seconds)
    finally:
        await asyncio.to_thread(client.stop)
    return 0


# --- argument parsing ------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="baseus-bridge",
                                 description="Baseus Security camera bridge")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="command")

    sub.add_parser("serve", help="run MediaMTX, the control sessions, and the API")
    sub.add_parser("discover", help="print the discovered stations and cameras")
    sub.add_parser("dump", help="print the redacted raw cloud device list")

    cmd = sub.add_parser("cmd", help="send one XM command (research tool)")
    cmd.add_argument("--target", required=True, help="station SN or camera slug")
    cmd.add_argument("--cmd", type=int, required=True, dest="cmd_id")
    cmd.add_argument("--body", default="", help="JSON merged into the default body")
    cmd.add_argument("--timeout", type=float, default=8.0)

    listen = sub.add_parser("listen", help="print every Baseus MQTT message")
    listen.add_argument("--seconds", type=float, default=120.0)

    mon = sub.add_parser("monitor", help="print command-channel pushes from a target")
    mon.add_argument("--target", required=True)

    dec = sub.add_parser("decode-capture", help="decode XM commands from a pcap")
    dec.add_argument("pcap")

    sub.add_parser("video", help="per-camera bridge (normally run by MediaMTX)")

    return ap


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "video":
        from .video import main as video_main

        return video_main(argv[1:])

    args = build_parser().parse_args(argv)
    command = args.command or "serve"

    settings = load_settings()
    _setup_logging(settings.log_level)

    if command == "serve":
        return asyncio.run(_serve())
    if command == "discover":
        stations, cameras = _discover(settings)
        print(json.dumps({
            "stations": [s.redacted() for s in stations],
            "cameras": [c.redacted() for c in cameras],
        }, indent=2, ensure_ascii=False))
        return 0
    if command == "dump":
        cloud = _cloud(settings)
        if not cloud.token:
            cloud.login()
        print(json.dumps(redact(cloud.raw_device_list()), indent=2, ensure_ascii=False))
        return 0
    if command == "cmd":
        try:
            body = json.loads(args.body) if args.body else {}
        except ValueError as err:
            raise SystemExit(f"--body is not JSON: {err}") from err
        try:
            return asyncio.run(_cmd(settings, args.target, args.cmd_id, body, args.timeout))
        except CloudError as err:
            raise SystemExit(str(err)) from err
    if command == "listen":
        return asyncio.run(_listen(settings, args.seconds))
    if command == "monitor":
        return asyncio.run(_monitor(settings, args.target))
    if command == "decode-capture":
        decode_capture(args.pcap, settings)
        return 0
    raise SystemExit(f"unknown command {command!r}")


if __name__ == "__main__":
    sys.exit(main())
