"""Baseus cloud client: log in and discover cameras + their P2P credentials.

Flow reverse-engineered from the Baseus Security app (com.baseus /
com.xmitech.xmapi):

  1. Baseus native login -> auth token
     POST https://baseus-<region>-auth-gw.baseussecurity.com/api/auth/account/login
  2. XMitech GetUserDeviceList (same token) -> devices, cameras, p2p_password, LAN IP

The cloud is read-only for this device family: every write we found is rejected
with ``code -9999``. Controls go over the local P2P protocol instead.

No credentials are stored on disk by this module; callers pass them in.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import stat
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock

import requests
from Crypto.Cipher import PKCS1_v1_5
from Crypto.PublicKey import RSA

# --- constants recovered from the decompiled app ---
RSA_PUB = """-----BEGIN PUBLIC KEY-----
MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDACE9CZ0ZLsrlF0/QRxnhqufc
bAR2Y8CJXKVgGBHL8XyPuSPcUhqJGCO9UE7FlDsq1BFyuqx9iLs786SEAg5Bskk
Am6BttV5uXQSIFOxFjuz6PRueq++TiP9KCuPOspvWhVuZFJrajeyTVJ65sViiwm
njOUTt/60qJr8Gk4ZqCPwIDAQAB
-----END PUBLIC KEY-----"""

SIGN_SALT = "GSiPpcmX"
SIGN_PREFIX = "ipc#CElYvAkK#"
XM_APP_KEY = "YGnzWsirKf55MxrjG5"
XM_APP_SECRET = "Teyi6OmXJZxVDiZY4k"
XM_SERVICE_VERSION = "3.0"

AUTH_HOSTS = {
    "US": "https://baseus-us-auth-gw.baseussecurity.com",
    "EU": "https://baseus-eu-auth-gw.baseussecurity.com",
    "AU": "https://baseus-au-auth-gw.baseussecurity.com",
}
XM_HOST_BOOTSTRAP = "https://root.xmitech.net/v1/api/app/host"
REGION_CODE = {"US": 1, "EU": 44, "AU": 61}
XM_HOST_FALLBACK = {
    "US": "https://ipc-bu-us-gw-2.baseussecurity.com",
    "EU": "https://ipc-bu-eu-gw.baseussecurity.com",
    "AU": "https://ipc-bu-us-gw-2.baseussecurity.com",
}


log = logging.getLogger(__name__)

# Baseus keeps one session per account: every login logs the phone app out, so
# the token is persisted and reused, and a rejected token may only trigger one
# new login per cooldown window.
SESSION_FILE = "cloud_session.json"
RELOGIN_COOLDOWN = 900.0


class CloudError(RuntimeError):
    pass


def _md5hex(b: bytes) -> str:
    return hashlib.md5(b).hexdigest()


def _sha1hex(b: bytes) -> str:
    return hashlib.sha1(b).hexdigest()


def slugify(name: str, fallback: str = "cam") -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (name or "").strip().lower()).strip("-")
    return s or fallback


@dataclass
class Camera:
    """A single streamable camera on a device."""
    name: str
    slug: str
    host: str            # LAN IP of the device/base to reach over PPPP
    device_sn: str       # PPPP login username (base or standalone device SN)
    p2p_password: str    # PPPP password + AES key material
    channel: int         # camera channel on the base (0 for standalone)
    camera_sn: str       # SN of the actual camera
    station_sn: str = "" # SN of the HomeStation that owns it (== device_sn)
    device_did: str = ""
    model: str = ""
    online: bool = True
    is_homebase_child: bool = False
    product_id: str = ""  # device product code, needed to address MQTT messages
    wake_key: str = ""    # wake key of the base, used to wake a sleeping camera
    info: dict = field(default_factory=dict)

    def redacted(self) -> dict:
        d = self.__dict__.copy()
        d["p2p_password"] = "***"
        return d


@dataclass
class Station:
    """A HomeStation base (or a standalone camera, which is its own station)."""
    sn: str
    name: str
    model: str
    host: str
    p2p_password: str
    did: str = ""
    online: bool = True
    product_id: str = ""
    wake_key: str = ""
    info: dict = field(default_factory=dict)

    def redacted(self) -> dict:
        d = self.__dict__.copy()
        d["p2p_password"] = "***"
        return d


def camera_record(cam: Camera) -> dict:
    """Plain dict for the runtime cameras file (contains secrets; mode 600)."""
    return dict(cam.__dict__)


class BaseusCloud:
    def __init__(self, account: str, password: str, region: str = "AUTO",
                 country_code: str = "1", timeout: int = 25,
                 session_path: Path | None = None):
        if not account or not password:
            raise CloudError("account and password are required")
        self.account = account
        self.password = password
        self.region = (region or "AUTO").upper()
        self.country_code = str(country_code)
        self.timeout = timeout
        self.token: str | None = None
        self.resolved_region: str | None = None
        self._host: str | None = None
        self._session = requests.Session()
        # Discovery and MQTT setup share one session across worker threads.
        self._request_lock = Lock()
        self.session_path = session_path
        self._last_relogin = 0.0
        self._load_session()

    # --- session persistence ---
    def _load_session(self) -> None:
        """Reuse the token from a previous run instead of logging in again."""
        if self.session_path is None:
            return
        try:
            raw = json.loads(self.session_path.read_text())
        except (OSError, ValueError):
            return
        self.token = raw.get("token") or None
        self._host = raw.get("host") or None
        self.resolved_region = raw.get("region") or None

    def _save_session(self) -> None:
        if self.session_path is None or not self.token:
            return
        payload = {"token": self.token, "host": self._host,
                   "region": self.resolved_region}
        try:
            self.session_path.parent.mkdir(parents=True, exist_ok=True)
            self.session_path.write_text(json.dumps(payload))
            os.chmod(self.session_path, stat.S_IRUSR | stat.S_IWUSR)
        except OSError as err:
            log.debug("cannot persist the cloud session: %s", err)

    # --- auth ---
    def _rsa_pw(self) -> str:
        key = RSA.import_key(RSA_PUB)
        return base64.b64encode(PKCS1_v1_5.new(key).encrypt(self.password.encode())).decode()

    def _login_once(self, region: str):
        url = f"{AUTH_HOSTS[region]}/api/auth/account/login"
        body = json.dumps(
            {"type": 0, "account": self.account, "password": self._rsa_pw()},
            separators=(",", ":"),
        ).encode()
        ts = str(int(time.time() * 1000))
        sign = SIGN_PREFIX + _sha1hex((SIGN_SALT + _md5hex(body).upper() + ts).encode())
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "platform": "1", "auth": "", "region": region, "appType": "40",
            "lang": "en", "appVersion": "1.11.0", "versionCode": "52",
            "brand": "Google", "model": "Pixel", "osVersion": "14",
            "channel": "google", "sign": sign, "timestamp": ts,
        }
        r = self._session.post(url, params={"countryCode": self.country_code},
                               data=body, headers=headers, timeout=self.timeout)
        try:
            data = r.json()
        except ValueError:
            snippet = (r.text or "").strip().replace("\n", " ")[:200]
            raise CloudError(
                f"login endpoint returned non-JSON (HTTP {r.status_code}) "
                f"from {region}: {snippet!r} -- check the account is a real "
                "Baseus login (not the placeholder) and the region."
            ) from None
        return (data.get("data") or {}).get("auth"), data

    def login(self) -> str:
        regions = [self.region] if self.region in AUTH_HOSTS else list(AUTH_HOSTS)
        last = None
        last_err = None
        for reg in regions:
            try:
                token, data = self._login_once(reg)
            except CloudError as err:
                last_err = err
                continue
            if token:
                self.token = token
                self.resolved_region = reg
                self._save_session()
                log.info("logged in via %s (new account session)", reg)
                return token
            last = data
            msg = data.get("message") or data.get("msg")
            if data.get("code") in (100209,) or (msg and "password" in str(msg).lower()):
                break
        if last is None and last_err is not None:
            raise last_err
        msg = (last or {}).get("message") or (last or {}).get("msg") or "unknown error"
        raise CloudError(f"login failed: {msg} (check account/password/region)")

    # --- device data ---
    def _xm_headers(self, action: str | None) -> dict:
        ts = str(int(time.time() * 1000))
        h = {
            "User-Agent": "okhttp/4", "Timestamp": ts, "Version": XM_SERVICE_VERSION,
            "SecretId": XM_APP_KEY,
            "Signature": _md5hex((ts + XM_APP_KEY + XM_APP_SECRET).encode()),
            "Lang": "en", "RequestId": str(uuid.uuid4()), "Authorization": self.token,
            "Content-Type": "application/json; charset=utf-8",
        }
        if action:
            h["Action"] = action
        return h

    def _resolve_host(self) -> str:
        region = self.resolved_region or "US"
        code = REGION_CODE.get(region, 1)
        ts = int(time.time() * 1000)
        body = json.dumps(
            {"code": code, "app_key": XM_APP_KEY,
             "sign": _md5hex((str(ts) + XM_APP_KEY + XM_APP_SECRET).encode()),
             "sign_ts": ts},
            separators=(",", ":"),
        ).encode()
        try:
            r = self._session.post(XM_HOST_BOOTSTRAP, headers=self._xm_headers(None),
                                   data=body, timeout=self.timeout)
            host = (r.json().get("payload") or {}).get("host")
            if host:
                self._host = host
                self._save_session()
                return host
        except Exception:
            pass
        return XM_HOST_FALLBACK.get(region, XM_HOST_FALLBACK["US"])

    def raw_device_list(self) -> dict:
        """GetUserDeviceList, re-logging in once if the token went stale."""
        with self._request_lock:
            if not self.token:
                self.login()
            if not self._host:
                self._host = self._resolve_host()
            resp = self._fetch_device_list()
            if (resp.get("payload") or {}).get("device_list") is None:
                code = resp.get("code")
                msg = resp.get("msg") or resp.get("message")
                self._relogin(code, msg)
                resp = self._fetch_device_list()
                if (resp.get("payload") or {}).get("device_list") is None:
                    raise CloudError(f"device list failed: code={code} msg={msg}")
            return resp

    def _relogin(self, code, msg) -> None:
        """Log in again, at most once per cooldown window.

        A login takes the account's single session away from the phone app, so a
        token that keeps being rejected must not become a login loop: back off
        and let the other client keep the session.
        """
        now = time.monotonic()
        if self._last_relogin and now - self._last_relogin < RELOGIN_COOLDOWN:
            remaining = int(RELOGIN_COOLDOWN - (now - self._last_relogin))
            raise CloudError(
                f"cloud session rejected (code={code} msg={msg}); another client "
                f"(the phone app) holds the session, so this app will not log in "
                f"again for {remaining}s")
        self._last_relogin = now
        log.warning("cloud session rejected (code=%s msg=%s); logging in again, "
                    "which ends the phone app's session", code, msg)
        self.login()

    def _fetch_device_list(self) -> dict:
        r = self._session.post(self._host, headers=self._xm_headers("GetUserDeviceList"),
                               data=b"{}", timeout=self.timeout)
        try:
            return r.json()
        except ValueError:
            return {"result": False, "code": -1, "_http": r.status_code,
                    "_text": (r.text or "")[:200]}

    def _xm_post(self, action: str, body_obj: dict) -> dict:
        """Signed XM request for an arbitrary Action (same envelope as reads)."""
        with self._request_lock:
            if not self.token:
                self.login()
            if not self._host:
                self._host = self._resolve_host()
            data = json.dumps(body_obj, separators=(",", ":")).encode()
            r = self._session.post(self._host, headers=self._xm_headers(action),
                                   data=data, timeout=self.timeout)
            try:
                return r.json()
            except ValueError:
                return {"result": False, "code": -1,
                        "_http": r.status_code, "_text": (r.text or "")[:200]}

    # --- high-level discovery ---
    def discover(self) -> tuple[list[Station], list[Camera]]:
        """Return ``(stations, cameras)`` from the cloud device list."""
        resp = self.raw_device_list()
        devices = ((resp.get("payload") or {}).get("device_list")) or []
        stations: list[Station] = []
        cams: list[Camera] = []
        used: set[str] = set()

        def uniq(slug: str) -> str:
            base = slug
            i = 2
            while slug in used:
                slug = f"{base}-{i}"
                i += 1
            used.add(slug)
            return slug

        for dev in devices:
            info = dev.get("device_info") or {}
            plat = ((dev.get("device_extend") or {}).get("platform")) or {}
            host = info.get("lan") or ""
            device_sn = dev.get("device_sn") or ""
            p2p_password = plat.get("p2p_password") or ""
            device_did = plat.get("device_did") or ""
            channels = info.get("CameraChannel") or []
            children = {c.get("child_sn"): c for c in (dev.get("child_list") or [])}
            dev_name = dev.get("device_name") or device_sn

            stations.append(Station(
                sn=device_sn, name=dev_name, model=dev.get("device_model") or "",
                host=host, p2p_password=p2p_password, did=device_did,
                online=bool(dev.get("online_status", 1)),
                product_id=dev.get("product_id") or "",
                wake_key=plat.get("wake_key") or "", info=info,
            ))

            if channels:  # HomeStation with paired cameras
                for ch in channels:
                    cam_sn = ch.get("sn") or ""
                    child = children.get(cam_sn, {})
                    name = child.get("child_name") or f"{dev_name}-{ch.get('channel')}"
                    online = bool(child.get("child_online_status", 1))
                    cams.append(Camera(
                        name=name, slug=uniq(slugify(name, cam_sn or "cam")),
                        host=host, device_sn=device_sn, p2p_password=p2p_password,
                        channel=int(ch.get("channel", 0)), camera_sn=cam_sn,
                        station_sn=device_sn, device_did=device_did,
                        model=ch.get("model") or "",
                        online=online, is_homebase_child=True,
                        product_id=child.get("child_product_id") or "",
                        wake_key=plat.get("wake_key") or "",
                        info=(child.get("child_info") or {})
                        | (child.get("child_extend") or {}),
                    ))
            else:  # standalone camera == the device itself
                cams.append(Camera(
                    name=dev_name, slug=uniq(slugify(dev_name, device_sn or "cam")),
                    host=host, device_sn=device_sn, p2p_password=p2p_password,
                    channel=0, camera_sn=device_sn, station_sn=device_sn,
                    device_did=device_did, model=dev.get("device_model") or "",
                    online=bool(dev.get("online_status", 1)), is_homebase_child=False,
                    product_id=dev.get("product_id") or "",
                    wake_key=plat.get("wake_key") or "", info=info,
                ))
        return stations, cams


# --- telemetry -------------------------------------------------------------
def _flatten(obj, out: dict) -> dict:
    """Collect all scalar leaf values keyed by lowercased field name."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, (dict, list)):
                _flatten(v, out)
            else:
                out[str(k).lower()] = v
    elif isinstance(obj, list):
        for v in obj:
            _flatten(v, out)
    return out


def _leaf(info: dict, keys: tuple[str, ...]):
    flat = _flatten(info or {}, {})
    for key in keys:
        if key in flat and flat[key] not in (None, ""):
            return flat[key]
    return None


def _as_int(info: dict, keys: tuple[str, ...], lo: int | None = None,
            hi: int | None = None) -> int | None:
    val = _leaf(info, keys)
    try:
        num = int(float(val))
    except (TypeError, ValueError):
        return None
    if lo is not None:
        num = max(lo, num)
    if hi is not None:
        num = min(hi, num)
    return num


def _as_str(info: dict, keys: tuple[str, ...]) -> str | None:
    val = _leaf(info, keys)
    return None if val in (None, "") else str(val)


def _as_bool(info: dict, keys: tuple[str, ...]) -> bool | None:
    val = _leaf(info, keys)
    if val is None:
        return None
    if isinstance(val, str):
        return val.strip().lower() not in ("", "0", "false", "no", "off")
    return bool(val)


def _wifi_percent(info: dict) -> int | None:
    """Wi-Fi quality as 0-100.

    These cameras report ``wifi_signal`` in dBm (``-72``), while the older
    firmware reported a percentage; accept both, mapping dBm with the usual
    -50 dBm = 100% / -100 dBm = 0% scale.
    """
    val = _leaf(info, ("wifi_signal", "wifi_strength", "wifi_quality",
                       "signal_level", "wifi_level"))
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if num <= 0:
        return int(max(0.0, min(100.0, round(2 * (num + 100)))))
    return int(max(0.0, min(100.0, round(num))))


def telemetry(info: dict) -> dict:
    """Battery / Wi-Fi / firmware / charging from a camera's cloud ``info``."""
    return {
        "battery": _as_int(info, ("electricity", "battery", "battery_percent",
                                  "power", "elec", "quantity"), 0, 100),
        "wifi_signal": _wifi_percent(info),
        "firmware": _as_str(info, ("sw_version", "firmware", "fw_version",
                                   "version", "soft_version")),
        "charging": _as_bool(info, ("charge_state",)),
    }


def _storage_mb(value) -> int | None:
    """Storage fields may be MB ints or strings like '32GB'/'1024'."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    s = str(value).strip().lower()
    try:
        if s.endswith("gb"):
            return int(float(s[:-2]) * 1024)
        if s.endswith("mb"):
            return int(float(s[:-2]))
        return int(float(s))
    except ValueError:
        return None


def station_telemetry(info: dict) -> dict:
    """Firmware + SD-card storage from a HomeStation's cloud ``info``."""
    storage = (info or {}).get("Storage") or {}
    if not isinstance(storage, dict):
        storage = {}
    card_state = storage.get("card_state")
    return {
        "firmware": _as_str(info, ("sw_version", "firmware", "fw_version",
                                   "version", "soft_version")),
        "storage_total_mb": _storage_mb(storage.get("total")),
        "storage_free_mb": _storage_mb(storage.get("free")),
        "sd_card_ok": None if card_state is None else bool(card_state),
    }
