"""Settings for both Home Assistant (``/data/options.json``) and dev (.env) mode."""
from __future__ import annotations

import json
import os
import secrets
import stat
import uuid
from dataclasses import dataclass
from pathlib import Path

OPTIONS_FILE = Path("/data/options.json")
ENV_FILE = Path(".env")
# Home Assistant mode: the app's own /data and a tmpfs runtime dir.
HA_DATA_DIR = Path("/data")
HA_RUNTIME_DIR = Path("/tmp/baseus")

# Dev-mode defaults, matching the app's ``options`` block in config.yaml.
ENV_DEFAULTS = {
    "BASEUS_REGION": "AUTO",
    "BASEUS_COUNTRYCODE": "1",
    "BASEUS_STREAM_QUALITY": "hd",
    "BASEUS_ALWAYS_ON": "false",
    "BASEUS_START_TIMEOUT": "60",
    "BASEUS_CLOSE_AFTER": "30",
    "BASEUS_RTSP_PORT": "8554",
    "BASEUS_WEBRTC_PORT": "8889",
    "BASEUS_HLS_PORT": "8888",
    "BASEUS_RTSP_USERNAME": "",
    "BASEUS_RTSP_PASSWORD": "",
    "BASEUS_API_TOKEN": "",
    "BASEUS_LOG_LEVEL": "info",
}

_TRUE = ("1", "true", "yes", "on")


@dataclass
class Settings:
    account: str
    password: str
    region: str
    country_code: str
    stream_quality: str
    always_on: bool
    start_timeout: int
    close_after: int
    rtsp_port: int
    webrtc_port: int
    hls_port: int
    rtsp_username: str
    rtsp_password: str
    api_token: str
    log_level: str
    data_dir: Path
    runtime_dir: Path


def _load_env_file(path: Path) -> None:
    """Read a simple KEY=VALUE file without overriding the real environment."""
    try:
        text = path.read_text()
    except OSError:
        return
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _as_bool(value) -> bool:
    return str(value).strip().lower() in _TRUE


def _read_api_token(data_dir: Path, configured: str) -> str:
    """Return the configured token, else a token persisted in ``data_dir``."""
    if configured:
        return configured
    path = data_dir / "api_token"
    try:
        token = path.read_text().strip()
    except OSError:
        token = ""
    if token:
        return token
    token = secrets.token_urlsafe(32)
    data_dir.mkdir(parents=True, exist_ok=True)
    path.write_text(token)
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    return token


def instance_id(data_dir: Path) -> str:
    """Stable per-installation id, used to de-duplicate HA discovery."""
    path = data_dir / "instance_id"
    try:
        value = path.read_text().strip()
    except OSError:
        value = ""
    if value:
        return value
    value = uuid.uuid4().hex
    data_dir.mkdir(parents=True, exist_ok=True)
    path.write_text(value)
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    return value


def load_settings() -> Settings:
    if OPTIONS_FILE.exists():
        raw = json.loads(OPTIONS_FILE.read_text())
        data_dir = HA_DATA_DIR
        runtime_dir = HA_RUNTIME_DIR
    else:
        _load_env_file(ENV_FILE)
        raw = {
            "account": os.environ.get("BASEUS_ACCOUNT", ""),
            "password": os.environ.get("BASEUS_PASSWORD", ""),
        }
        for key, default in ENV_DEFAULTS.items():
            raw[key.removeprefix("BASEUS_").lower()] = os.environ.get(key, default)
        raw["country_code"] = raw.pop("countrycode")
        raw["always_on"] = _as_bool(raw["always_on"])
        data_dir = Path(os.environ.get("BASEUS_DATA_DIR", "data"))
        runtime_dir = Path(os.environ.get("BASEUS_RUNTIME_DIR", "run"))

    account = str(raw.get("account") or "")
    password = str(raw.get("password") or "")
    if not account or not password:
        raise SystemExit(
            "Set your Baseus account and password (app Configuration tab or .env)"
        )

    data_dir.mkdir(parents=True, exist_ok=True)
    runtime_dir.mkdir(parents=True, exist_ok=True)

    return Settings(
        account=account,
        password=password,
        region=str(raw.get("region") or "AUTO"),
        country_code=str(raw.get("country_code") or "1"),
        stream_quality=str(raw.get("stream_quality") or "hd").lower(),
        always_on=_as_bool(raw.get("always_on", False)),
        start_timeout=int(raw.get("start_timeout") or 60),
        close_after=int(raw.get("close_after") or 30),
        rtsp_port=int(raw.get("rtsp_port") or 8554),
        webrtc_port=int(raw.get("webrtc_port") or 8889),
        hls_port=int(raw.get("hls_port") or 8888),
        rtsp_username=str(raw.get("rtsp_username") or ""),
        rtsp_password=str(raw.get("rtsp_password") or ""),
        api_token=_read_api_token(data_dir, str(raw.get("api_token") or "")),
        log_level=str(raw.get("log_level") or "info").lower(),
        data_dir=data_dir,
        runtime_dir=runtime_dir,
    )
