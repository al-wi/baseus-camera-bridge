# Baseus Camera Bridge

Live view and controls for Baseus Security cameras, straight from your own
network. The app logs in to the Baseus cloud once to fetch the cameras and their
local P2P credentials, then does everything else locally: it speaks the
HomeStation's P2P protocol, decrypts the stream, and republishes it as
RTSP/WebRTC/HLS through MediaMTX. A local HTTP API exposes the camera and
HomeStation controls that the Baseus app itself uses.

## Options

| Option | Default | Meaning |
|---|---|---|
| `account` | – | Baseus account e-mail. |
| `password` | – | Baseus account password. |
| `region` | `AUTO` | Login region; `AUTO` tries US, EU, AU. |
| `country_code` | `1` | Phone country code sent to the login endpoint. |
| `stream_quality` | `hd` | `hd` = main stream, `sd` = sub stream. |
| `always_on` | `false` | Keep every camera streaming from startup (mains-powered cameras). |
| `start_timeout` | `60` | Seconds MediaMTX waits for the first published frame. |
| `close_after` | `30` | Seconds a stream stays open after the last viewer leaves. |
| `rtsp_port` | `8554` | RTSP listen port. |
| `webrtc_port` | `8889` | WebRTC listen port. |
| `hls_port` | `8888` | HLS listen port. |
| `rtsp_username` / `rtsp_password` | empty | Optional read credentials for RTSP/HLS/WebRTC. |
| `api_token` | empty | Bearer token for the local API; generated into `/data/api_token` when empty. |
| `log_level` | `info` | `debug`, `info`, `warning`, `error`. |

## Ports

| Port | Protocol | Purpose |
|---|---|---|
| 8554 | tcp | RTSP |
| 8888 | tcp | HLS |
| 8889 | tcp | WebRTC (HTTP/WS signalling) |
| 8189 | udp | WebRTC media |
| 8780 | tcp | Local control API (also the container healthcheck) |

## The local API

`GET /api/health` is unauthenticated and is what the container healthcheck polls.
Every other route needs a bearer token.

The token is a secret and is never written to the log. Three ways to get it:

1. **Nothing to do** when Home Assistant discovered the app: Supervisor passes
   the token to the integration inside the discovery payload.
2. **Choose your own**: set the `api_token` option to any long random string,
   restart the app, and paste that value into the integration. This is the
   simplest path when discovery did not happen.
3. **Read the generated one**: when the option is empty the app creates a
   `/data/api_token` file (mode 600) on first start. From the
   *Advanced SSH & Web Terminal* app (protection mode off):

   ```sh
   docker ps | grep baseus                                   # addon_<hash>_baseus_camera_bridge
   docker exec addon_<hash>_baseus_camera_bridge cat /data/api_token
   ```

   The same command is used for `curl` from inside the HA host.

```sh
TOKEN=$(cat /data/api_token)   # or the api_token option you set
curl -s -H "Authorization: Bearer $TOKEN" http://<ha-host>:8780/api/state | jq
```

| Route | Method | Purpose |
|---|---|---|
| `/api/health` | GET | `{"status":"ok","version":…,"instance_id":…}` |
| `/api/state` | GET | Everything: RTSP settings, control specs, stations, cameras. |
| `/api/controls` | POST | `{"target":"<camera slug>","control":"<key>","value":…}` |
| `/api/cameras/<slug>/snapshot` | GET | Latest snapshot JPEG. |
| `/api/cameras/<slug>/snapshot` | POST | Capture a fresh JPEG over the live stream, starting it on demand. No request body or cached fallback. |
| `/api/cameras/<slug>/event.jpg` | GET | Thumbnail of the last motion event. |
| `/api/refresh` | POST | Force a cloud refresh and a control poll. |

Error codes: `401 unauthorized`, `404 unknown_target` / `unknown_control`,
`400 invalid_value`, `503 control_unavailable`, `502 not_applied` / `snapshot_failed`,
`504 snapshot_timeout`.

Other applications can use this API directly instead of the integration.

## Controls

The seven controls (security mode, camera on/off, motion detection, motion
sensitivity, status light, night vision, alarm voice, spotlight, spotlight brightness,
speaker volume) are applied over **Baseus's
MQTT broker** — the same transport the Baseus app uses. This is not the local P2P
protocol: the HomeStation acknowledges the local write commands and then ignores
them, which is measured and documented in
[../docs/PROTOCOL.md](../docs/PROTOCOL.md).

Consequences:

* Controls need the Baseus cloud (internet). **Live view stays fully local** and
  keeps working when the cloud or your internet is down; only `/api/controls`
  then answers `503 control_unavailable`.
* Battery cameras sleep. The app sends a `WatchDevice` wake before a write, so
  the first change after an idle period takes a few seconds.
* Every write is confirmed against the device's own `AppControlReply`; a
  mismatch is reported as `502 not_applied` instead of silently succeeding.
* `/api/state` also carries live battery, charging and Wi-Fi values from the
  device's MQTT notifications.

## One account, one session

Baseus allows **one session per account**: logging in from anywhere ends the
session everywhere else. That is why the phone app logged out while the app was
running — every cloud refresh used to log in again.

From 0.2.6 the app:

* logs in **once** (first start, or when the stored token is rejected),
* persists the account token to `/data/cloud_session.json` (mode 600) and reuses
  it across restarts, cloud refreshes (now every 15 minutes) and the
  `GetUserMQTTS` call,
* backs off for 15 minutes when the token is rejected instead of logging in
  again — so if the phone app takes the session, Home Assistant stops fighting
  for it.

Live view and the control link do not need the token once they are up: video is
local P2P, and the MQTT broker session is independent of the HTTP token. What
needs a valid token is only reading the device list and fetching MQTT
parameters, so a taken-over session shows up as stale cloud telemetry, not as
broken cameras or controls.

Trade-off to be aware of: whoever logs in last owns the session. Expect the
phone to be logged out once after the first start of this version, and again
after the app re-logs in (at most once per 15 minutes of rejected tokens). If you
want the phone to win, just log in there — Home Assistant backs off and keeps
serving video and controls. Delete `/data/cloud_session.json` to force a fresh
login.

## Debugging

`listen` prints every message Baseus's MQTT broker pushes for your account:
property changes, online status, replies. It reuses the stored account session,
so it does **not** log the phone app out:

```sh
docker exec -it addon_<hash>_baseus_camera_bridge baseus-bridge listen --seconds 120
```

Run it while something happens in front of a camera (or while you change a
setting in the phone app) to see what the device reports. `discover`, `dump`,
`cmd` and `monitor` are the other research commands; they all reuse the same
session.

## Tuning

* **Mains-powered cameras**: set `always_on: true` so a stream is up before the
  first viewer arrives. Battery cameras should stay on-demand.
* **HD is HEVC and the browser shows black**: set `stream_quality: sd`.
* **Home Assistant gives up before a battery camera wakes**: raise
  `close_after` (e.g. `120`) and consider `always_on` for mains-powered cameras.
* **Snapshots**: the app writes `snapshots/<slug>.jpg` in `/data` while a stream
  is running, so the camera card thumbnail only appears after a session.

## Migration from the pickeld app

The camera slugs are identical, so `rtsp://<host>:8554/<slug>` URLs keep
working:

1. Stop and uninstall the **Baseus Cam Bridge** app.
2. Remove the `baseus_security` integration in Home Assistant.
3. Add this repository, install **Baseus Camera Bridge**, enter your account and
   start it.
4. Install the companion integration (HACS custom repository, type
   Integration) and accept the discovered entry.

## Discovery in Home Assistant

The app announces itself to Supervisor, so the integration shows up under
Settings → Devices & services. If it does not, set the `api_token` option to a
value of your choice, restart the app, and add the integration manually with
host `127.0.0.1`, port `8780` and that token.
