"""Control writes over Baseus's MQTT broker -- the transport the app itself uses.

The H1 HomeStation accepts the XM P2P write commands and then ignores them; the
Baseus app never calls them either. Every setting the app changes travels as a
JSON envelope over MQTT through Baseus's own broker:

    POST <xm-host>  Action: GetUserMQTTS   ->  host/port/user/password/topics
    ssl://<host>:<port>  client_id, clean session, keepalive 60

Published to the account's ``publish`` topic (``sys/sdk/publish/<id>``):

    {"method": "AppControl",
     "expands": {"sn": "<device sn>", "expire": <ms>},
     "payload": {"camera_on": 1},
     "seq": "<n>"}

The device answers on the ``subscribe`` topic, and also reports state changes
there, which is what the cloud's ``child_info`` mirrors.

This link needs the Baseus cloud (internet); live view stays fully local.
"""
from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

import paho.mqtt.client as mqtt

log = logging.getLogger(__name__)

ACTION = "GetUserMQTTS"
METHOD = "AppControl"
WATCH_ACTION = "WatchDevice"
DEFAULT_TIMEOUT_MS = 20000
CONNECT_TIMEOUT = 20.0


class MqttError(RuntimeError):
    pass


@dataclass
class MqttParams:
    host: str
    port: int
    username: str
    password: str
    client_id: str
    publish: str
    subscribe: str

    @property
    def url(self) -> str:
        return f"ssl://{self.host}:{self.port}"


def fetch_params(cloud) -> MqttParams:
    """Ask the XM cloud for this account's broker endpoint and credentials."""
    resp = cloud._xm_post(ACTION, {})
    payload = resp.get("payload") if isinstance(resp, dict) else None
    if not isinstance(payload, dict):
        raise MqttError("GetUserMQTTS returned no broker settings")
    missing = [k for k in ("host", "port", "username", "password", "client_id",
                           "publish", "subscribe") if not payload.get(k)]
    if missing:
        raise MqttError(f"GetUserMQTTS returned no {', '.join(missing)}")
    try:
        port = int(payload["port"])
    except (ValueError, TypeError) as err:
        raise MqttError("GetUserMQTTS returned an invalid port") from err
    if not 1 <= port <= 65535:
        raise MqttError("GetUserMQTTS returned an invalid port")
    return MqttParams(
        host=str(payload["host"]), port=port,
        username=str(payload["username"]), password=str(payload["password"]),
        client_id=str(payload["client_id"]), publish=str(payload["publish"]),
        subscribe=str(payload["subscribe"]),
    )


def envelope(sn: str, payload: dict, seq: int,
             timeout_ms: int = DEFAULT_TIMEOUT_MS, product_id: str = "",
             wake_key: str = "") -> dict:
    """One AppControl message, exactly as the app builds it."""
    expands: dict = {"sn": sn}
    if product_id:
        expands["productId"] = product_id
    if wake_key:
        expands["wake_key"] = wake_key
    expands["expire"] = int(time.time() * 1000) + timeout_ms
    return {"method": METHOD, "expands": expands, "payload": payload, "seq": str(seq)}


def action_envelope(action_id: str, sn: str, payload: dict, seq: int,
                    timeout_ms: int = DEFAULT_TIMEOUT_MS,
                    product_id: str = "") -> dict:
    """One AppAction message (the spotlight switch uses this, not AppControl)."""
    expands: dict = {"sn": sn}
    if product_id:
        expands["productId"] = product_id
    expands["expire"] = int(time.time() * 1000) + timeout_ms
    return {"method": "AppAction", "actionId": action_id, "expands": expands,
            "payload": payload, "seq": str(seq)}


def wake_envelope(sn: str, product_id: str, wake_key: str, seq: int,
                  mode: int = 1) -> dict:
    """WatchDevice: wake a sleeping (battery) camera before talking to it."""
    return {
        "method": "Action",
        "actionId": WATCH_ACTION,
        "expands": {"productId": product_id, "sn": sn, "wake_key": wake_key},
        "payload": {"timestamp": int(time.time() * 1000), "mode": mode},
        "seq": str(seq),
    }


class BaseusMqtt:
    """Blocking paho client on its own thread, bridged back into asyncio."""

    def __init__(self, params: MqttParams, loop: asyncio.AbstractEventLoop | None = None,
                 on_message: Callable[[dict], None] | None = None):
        self.params = params
        self.loop = loop
        self.on_message = on_message
        self.connected = threading.Event()
        self.last_error: str | None = None
        self.seq = 0
        self._lock = threading.Lock()
        self._client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=params.client_id, clean_session=True)
        self._client.username_pw_set(params.username, params.password)
        self._client.tls_set()
        self._client.reconnect_delay_set(min_delay=1, max_delay=60)
        self._client.on_connect = self._on_connect
        self._client.on_connect_fail = self._on_connect_fail
        self._client.on_subscribe = self._on_subscribe
        self._client.on_disconnect = self._on_disconnect
        self._client.on_message = self._on_message

    # --- lifecycle ---
    def start(self) -> None:
        self._client.connect_async(self.params.host, self.params.port, keepalive=60)
        self._client.loop_start()

    def stop(self) -> None:
        try:
            self._client.disconnect()
        except Exception:  # noqa: BLE001 - best effort on shutdown
            pass
        self._client.loop_stop()
        self.connected.clear()

    def wait_connected(self, timeout: float = CONNECT_TIMEOUT) -> bool:
        return self.connected.wait(timeout)

    # --- sending ---
    def next_seq(self) -> int:
        with self._lock:
            self.seq += 1
            return self.seq

    def publish_control(self, sn: str, payload: dict, product_id: str = "",
                        wake_key: str = "", seq: int | None = None) -> int:
        """Publish one AppControl message; returns its sequence number."""
        if seq is None:
            seq = self.next_seq()
        body = envelope(sn, payload, seq, product_id=product_id, wake_key=wake_key)
        self.publish_body(body)
        return seq

    def publish_action(self, action_id: str, sn: str, payload: dict,
                       product_id: str = "", seq: int | None = None) -> int:
        """Publish one AppAction message; returns its sequence number."""
        if seq is None:
            seq = self.next_seq()
        self.publish_body(action_envelope(action_id, sn, payload, seq,
                                         product_id=product_id))
        return seq

    def publish_wake(self, sn: str, product_id: str, wake_key: str,
                     seq: int | None = None) -> int:
        """Publish a WatchDevice wake for one device."""
        if seq is None:
            seq = self.next_seq()
        self.publish_body(wake_envelope(sn, product_id, wake_key, seq))
        return seq

    def publish_body(self, body: dict) -> None:
        if not self.connected.is_set():
            raise MqttError("not connected to the Baseus MQTT broker")
        log.debug("mqtt publish %s -> %s", body, self.params.publish)
        info = self._client.publish(self.params.publish, json.dumps(body), qos=1)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            raise MqttError(f"publish failed rc={info.rc}")

    # --- callbacks (paho thread) ---
    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        if reason_code != 0:
            self.last_error = f"MQTT connection refused: {reason_code}"
            log.warning("%s", self.last_error)
            return
        result, _ = client.subscribe(self.params.subscribe, qos=1)
        if result != mqtt.MQTT_ERR_SUCCESS:
            self.last_error = f"MQTT subscribe failed: {mqtt.error_string(result)}"
            log.warning("%s", self.last_error)

    def _on_connect_fail(self, client, userdata):
        self.last_error = f"cannot connect to {self.params.url}"

    def _on_subscribe(self, client, userdata, mid, reason_codes, properties):
        if reason_codes[0].is_failure:
            self.last_error = f"MQTT subscription refused: {reason_codes[0]}"
            log.warning("%s", self.last_error)
            return
        self.last_error = None
        self.connected.set()
        log.info("MQTT subscribed via %s", self.params.url)

    def _on_disconnect(self, client, userdata, flags, reason_code, properties=None):
        self.last_error = f"MQTT disconnected: {reason_code}"
        self.connected.clear()
        log.warning("%s", self.last_error)

    def _on_message(self, client, userdata, message):
        try:
            body = json.loads(message.payload.decode("utf-8", "replace"))
        except ValueError:
            log.debug("mqtt non-JSON message on %s", message.topic)
            return
        if self.on_message is None:
            log.debug("mqtt message on %s: %s", message.topic, body)
            return
        if self.loop is not None and self.loop.is_running():
            self.loop.call_soon_threadsafe(self.on_message, body)
        else:
            self.on_message(body)
