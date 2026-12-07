# Changelog

## 0.4.4

* Replace the sample app icon and logo with original Camera Bridge artwork.
  The integration also ships matching artwork for Home Assistant and the
  Marketplace.

## 0.4.3

* Retry Baseus MQTT setup in the background when broker settings are temporarily
  unavailable. Local live view does not wait for MQTT.
* The HomeStation's **Control session** sensor follows the broker connection and
  subscription, so it shows outages and recovery without a bridge restart.

## 0.4.2

* The camera's **Siren on detection** switch is now named **Siren**. Existing
  entity IDs are unchanged. The app guide explains when the siren and spotlight
  can start.

## 0.4.1

* Motion alerts can attach the JPEG for the exact event. If the download fails,
  the notification example sends a text alert without reusing an older image.
* Home Assistant receives recent motion events individually, even if several
  arrive between polls. Update both the bridge app and the integration and use
  the updated motion notification example in the README.

## 0.4.0

* Cached camera snapshots now require an API token. The Home Assistant
  integration already sends it; direct API clients must send it too.
* Downloaded diagnostics no longer include RTSP usernames or passwords.
* **Capture live snapshot** action for Baseus camera entities. It starts
  the stream on demand and saves a new JPEG for doorbell notifications and
  other automations, without a shell command or a cached-image fallback.

## 0.3.3

* **Spotlight brightness** per camera as a `number` (1-100): `AppControl`
  `{"SpotlightBrightness": n}` (msgType 10042), the app's spotlight settings
  slider. It also reads the device's `spotlight_bri`, which the spotlight
  switch receives, so toggling the lamp keeps the number in sync.
* **Speaker volume** per camera as a `number` (0-100): `{"speaker_vol": n}`
  (msgType 10015), the app's audio settings slider. Seeded from the cloud
  device info, so the entity exists before the first write.
## 0.3.2

* The spotlight switch had no name: the integration was missing the
  translation for the new control, so Home Assistant fell back to the device
  name and created `switch.<device>`. It is named "Spotlight" now, i.e.
  `<device> Spotlight`. Existing installs keep their entity ID - rename it to
  `switch.<device>_spotlight` in Settings -> Entities if you automate on it.
## 0.3.1

* **Spotlight.** The camera's live-view spotlight is a `switch` now:
  `AppAction`/`VisualSwitch`, `vision_state` 5 = on, 6 = off, brightness 50
  (what the app sends). It is the first control that is not an `AppControl`, so
  the service also resolves `AppActionReply` by `seq`. Entities: one `switch`
  per camera. The switch reports off until the device first confirms, because
  the cloud device info does not carry `vision_state`.
* The bridge container image is unchanged apart from this release, so upgrading
  the integration and the app together is the whole step.
## 0.3.0

* **Motion events.** The device reports motion as a `DeviceNotify` with
  `notifyId: EventThumb`, carrying a pre-signed cloud JPEG of the moment. The
  app now keeps the last event per camera, downloads the thumbnail straight away
  (so it outlives the 30-minute URL), serves it at
  `/api/cameras/<slug>/event.jpg` and reports `last_event` in `/api/state`.
* The integration gains a `motion` **event entity** per camera (automate on it),
  a **Last motion** image entity, and uses the event thumbnail as the camera
  still while nothing is streaming.
* Camera entities now advertise `ON_OFF` and `motion_detection_enabled`, so
  `camera.turn_on`/`turn_off` and `camera.enable_motion_detection`/
  `disable_motion_detection` drive the controls that already existed.
* Diagnostics: *Download diagnostics* dumps the app state with the token masked.

## 0.2.7

* New `baseus-bridge listen [--seconds N]` command: prints every message the
  Baseus MQTT broker pushes for the account (property changes, online status,
  replies). It reuses the stored session, so it does not log the phone app out.

## 0.2.6

* **No more logging you out of the Baseus app.** Baseus allows one session per
  account, and the app logged in on every cloud refresh (every 5 minutes) and
  twice at startup, which ended the phone app's session each time. It now logs
  in once, stores the token in `/data/cloud_session.json` (mode 600) and reuses
  it across restarts and refreshes (15 minutes now). A rejected token triggers at
  most one new login per 15 minutes, so the app stops fighting the phone; live
  view and the MQTT control link keep working without the token.
* The synchronous `discover`/`dump`/`video` paths reuse the same stored session.

## 0.2.5

* The first control write after a long idle could time out: the camera needs
  more than 20 s to wake and answer from cold (measured). The wake window is
  now 15 s and the reply window 30 s, and the integration waits 60 s for a
  control call instead of 30 s.

## 0.2.4

* **Every camera gets a camera entity.** The integration linked a camera to its
  HomeStation with `DeviceInfo["via_device"]`, which Home Assistant 2026 treats
  as deprecated: the first entity only warned, the second raised
  `RuntimeError: ... deprecated via_device parameter` and was never added — so
  one of two cameras was silently missing. The link is gone; the devices are
  flat (one per station, one per camera).

## 0.2.3

* The integration logs what the app reports when it sets up: app version, the
  camera slugs it received, stations and control specs. That one line answers
  "did Home Assistant see this camera at all?" without digging through the
  entity registry.

## 0.2.2

* **Live view works on the second and every later session.** The ffmpeg command
  line was missing `-y`, so once `snapshots/<slug>.jpg` existed ffmpeg stopped
  with "File ... already exists" before it published anything — the stream
  never started and Home Assistant stayed on "Wird verbunden". Reproduced and
  fixed, with the command line now covered by a test.

## 0.2.1

* MediaMTX's MoQ protocol is disabled: it bound two extra ports (8892/8893) and
  generated a throwaway TLS certificate next to the working directory.
* `MEDIAMTX_BIN` can override the binary path for local runs, and a missing
  binary now fails with one clear line instead of a traceback.

## 0.2.0

* **Controls work.** Every setting is applied over Baseus's MQTT broker — the
  transport the Baseus app itself uses — after verifying all seven controls on
  real hardware: security mode, camera on/off, motion detection, motion
  sensitivity, status light, night vision and the alarm voice.
  See [../docs/PROTOCOL.md](../docs/PROTOCOL.md).
* Sleeping battery cameras are woken with a `WatchDevice` message before a write,
  and every write is confirmed against the device's own reply.
* The local P2P write commands are acknowledged but ignored by this firmware;
  they are no longer used (documented with the measurements in PROTOCOL.md).
* Wi-Fi signal is reported as a percentage again: these cameras send dBm
  (`-72`), which was previously clamped to `0`.
* Battery, charging and Wi-Fi come from the device's live MQTT notifications
  instead of only the cloud snapshot.
* API: `503 control_unavailable` replaces `503 station_unavailable`.

## 0.1.0

* First release: Baseus cloud discovery, local P2P bridge with the live-view
  timeout fixes (3 s XM heartbeat, 2 s PPPP ALIVE, immediate DRW ACKs, frame
  reordering, non-blocking frame writer), MediaMTX RTSP/WebRTC/HLS on
  8554/8889/8888, snapshots, and a local control API on 8780.
* Companion Home Assistant integration with Supervisor discovery: camera,
  battery, Wi-Fi, firmware, connectivity and control entities.
