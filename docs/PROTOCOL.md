# Baseus Security: transports and verified controls

Everything below was established two ways:

1. **Static**: the Baseus Android app `com.baseus.security.ipc` **1.15.0** was
   decompiled with jadx (`com/xm/sdk/struct/APPToDevS.java`,
   `com/xm/sdk/apis/XMStreamComCtrl.java`, `com/xm/xm_mqtt/*`,
   `com/baseus/*`). Only facts are recorded here; no decompiled code is
   redistributed.
2. **Live**: every message shape in the control table was published to a real
   **H1 HomeStation (`S1UA00`)** with two **N1 Plus (`S0ST00`)** cameras, and the
   device's answer plus the cloud's own state were checked.

## 1. Transports

| Transport | Used for | Endpoint |
|---|---|---|
| Baseus auth-gw | account login → token | `https://baseus-<region>-auth-gw.baseussecurity.com` |
| XM open platform | device list, MQTT parameters | host from `https://root.xmitech.net/v1/api/app/host` |
| PPPP (UDP) | live video, XM command channel | HomeStation LAN IP, port 32108 for discovery |
| MQTT over TLS | **all device controls** | host from `Action: GetUserMQTTS`, port 8883 |

### 1.1 Cloud

* `POST /api/auth/account/login` — RSA(PKCS#1 v1.5) password, `sign =
  "ipc#CElYvAkK#" + sha1(SIGN_SALT + md5(body).upper() + ts)`.
* `Action: GetUserDeviceList` → devices, `child_list`, `p2p_password`,
  `lan`, `child_info` (the device state the cloud last saw).
* `Action: GetUserMQTTS` → `{host, port, username, password, client_id, publish,
  subscribe}`; `publish`/`subscribe` are `sys/sdk/{publish,subscribe}/<account>`.
  `Action: GetMQTTWakeSDK` returns the same shape for a wake-only client.
* The cloud is **read-only for this device family**: writes are rejected with
  `code -9999`. It is used only for discovery and telemetry.

### 1.2 PPPP + XM command channel (live video)

* 24-byte little-endian XM header, magic `0x55AA55AA` (app→device) /
  `0x55BB55BB` (device→app); payload AES-ECB with `md5(p2p_password+"xmitech")`.
* Login is command 1 with `auth = md5(sn:random:p2p_password)`.
* Live view on a HomeStation child: command 390 (select the channel), then
  command 2 (open video); `streamType` 0 = HD, 1 = SD.

The bridge uses the following measures to keep live view running:

* Send XM heartbeat command 2001 every 3 s. Without it, the HomeStation
  closes live view after about 120 s.
* Send PPPP `P2PAlive` every 2 s instead of every 10 s.
* Send DRW ACKs from the socket callback so they do not wait for video
  reassembly or decryption.
* Use `DrwReorder` to handle retransmissions and out-of-order packets before
  reassembly.
* Use `FrameWriter` to write on a separate thread. If its queue fills, it
  drops frames and resumes at the next keyframe instead of blocking the event
  loop.
* Pass `-use_wallclock_as_timestamps 1` and `-fflags +genpts` to FFmpeg.

### 1.3 MQTT (controls)

```
ssl://<host>:8883, client_id from GetUserMQTTS, clean session, keepalive 60
subscribe: sys/sdk/subscribe/<account>
publish:   sys/sdk/publish/<account>          qos 1
```

Control message (this is the app's own `p.a(null, "AppControl", expands, payload)`):

```json
{"method": "AppControl",
 "expands": {"sn": "<camera sn>", "productId": "<child_product_id>", "expire": <now_ms + 20000>},
 "payload": {"camera_on": 0},
 "seq": "7"}
```

Wake message (the app's `wakeupMode`; required before a battery camera answers):

```json
{"method": "Action", "actionId": "WatchDevice",
 "expands": {"productId": "<child_product_id>", "sn": "<camera sn>", "wake_key": "<base wake_key>"},
 "payload": {"timestamp": <now_ms>, "mode": 1},
 "seq": "3"}
```

Answers arrive on the subscribe topic:

```json
{"method": "AppControlReply", "seq": "7", "result": true, "code": 0,
 "payload": {"camera_on": 0},
 "expands": {"sn": "<camera sn>", "product": "QRTHWZRICN", "tenant": "..."},
 "timestamp": 1796492840581}
```

and the device also pushes state changes:

```json
{"method": "DeviceNotify", "notifyId": "DeviceProperty",
 "payload": {"PIR": {"pir_state": 0, "pir_sen": 78}},
 "expands": {"sn": "<camera sn>", "product": "QRTHWZRICN"}}
```

Other notify ids seen: `OnlineStatus`
(`{"online_status": 1, "last_status_time": …}`).

Rejection looks like `{"result": false, "code": 200001, "msg": "do not support
thing!"}` — that is what the HomeStation answers when a *camera* message is
addressed to the base.

## 2. Verified controls

These controls are **camera level**: the message is addressed to the camera's
SN and its `child_product_id` (`QRTHWZRICN` for the N1 Plus). `PIR` and
`scene_mode` are objects, so a write sends the whole object with the sibling
fields preserved.

| Key | Platform | Message payload | Values | Read-back |
|---|---|---|---|---|
| `security_mode` | `alarm_control_panel` | `{"scene_mode": {"mode": m, "status": s, "plan": [...]}}` | `0` home, `1` away, `2` disarmed | reply echoes the object |
| `camera_on` | `switch` | `{"camera_on": 0\|1}` | bool | reply echoes `camera_on` |
| `motion_detection` | `switch` | `{"PIR": {"pir_state": 0\|1, "pir_sen": n}}` | bool | reply echoes `PIR` |
| `motion_sensitivity` | `number` | `{"PIR": {"pir_sen": n, "pir_state": s}}` | `0`–`100`, step 1 | reply echoes `PIR` |
| `status_led` | `switch` | `{"light_status": 0\|1}` | bool | reply echoes `light_status` |
| `night_vision` | `select` | `{"NightVisionMode": n}` | `0` B&W, `1` spotlight, `2` off | reply echoes `NightVisionMode` |
| `siren` | `switch` | `{"alert_voice": 0\|1}` | bool | reply echoes `alert_voice` |
| `spotlight` | `switch` | `{"vision_state": 5\|6, "spotlight_bri": 50}` | bool | reply echoes `vision_state` |
| `spotlight_brightness` | `number` | `{"SpotlightBrightness": n}` | `1`–`100`, step 1 | reply echoes `SpotlightBrightness` |
| `speaker_volume` | `number` | `{"speaker_vol": n}` | `0`–`100`, step 1 | reply echoes `speaker_vol` |

Notes and evidence:

* `mode` values come from the app: `SecurityModeSettingsFragment` labels `0` as
  "Home" and `1` as "Away"; `Q.java` labels `2` as "Disarmed" and `3` as a
  schedule ("Schedule mode"); `NightVisionType` is `BW_MODE(0)`,
  `SPOTLIGHT_MODE(1)`, `TURNOFF(2)`, and the app's dialog strings are "B&W Night
  Vision", "Spotlight Night Vision", "Turn Off".
* `status` and `plan` are copied from the device's current `scene_mode`
  (`{"mode":0,"plan":[],"status":3}`) — the app does the same
  (`SceneModeParameter` from the cloud bean). Mode `3` (schedule) is **not**
  shipped: it needs a schedule plan and was not verified.
* `siren` is `alert_voice`, the live view's alarm toggle
  (`LiveViewModel.y()` → `sendAppControl(expands, 90005, {"alert_voice": i})`).
  Earlier tests verified the write and read-back, not the sound. In a user
  test on an N1 Plus behind an H1 HomeStation, opening the Baseus live view
  made the switch appear in Home Assistant. Starting the siren in the app
  sounded it and changed the Home Assistant switch state. Both siren and
  spotlight required motion detection to be enabled and a motion event to
  occur before they could start. The activation window is unmeasured.
* `spotlight` is the only control that is **not** an `AppControl`: the app's
  live-view button sends `AppAction` / `actionId: "VisualSwitch"` / msgType
  `90004` with `{"vision_state": z ? 5 : 6, "spotlight_bri": 50}`
  (`C0597k0.java:147`). `5` = on, `6` = off; the app's only live sender
  hardcodes `spotlight_bri: 50` (`XmMqttManager.sendVisualSwitch` is dead code).
  The captured reply still reported `spotlight_bri: 80` — the device answers
  with **its own stored brightness**, not an echo — so the read-back only
  checks `vision_state` and toggling from HA leaves the camera's brightness
  alone. The reply is an `AppActionReply`, which the service correlates by
  `seq` like any control reply. The app's brightness slider uses a separate
  `AppControl` path (`sendVision` → `{"vision": {spotlight_bri, vision_state}}`)
  that is not shipped. Unlike every other control, `vision_state` is absent
  from the cloud `child_info`, so the switch starts as off until the device
  reports or a write is confirmed. **Verified on the user's N1 Plus,
  2026-12-06:** turning the switch on lights the lamp.
* `spotlight_brightness` is the spotlight settings slider
  (`SpotlightSettingsFragment` → `setSpotlightBrightness`, msgType `10042`). The
  device reports the same setting as `spotlight_bri` in `DeviceProperty` and in
  the `AppActionReply` of the spotlight switch, so the spec reads
  `SpotlightBrightness` first and falls back to `spotlight_bri` - a spotlight
  toggle therefore keeps the number in sync. ***Verified on the user's
  N1 Plus, 2026-12-06:** the slider applies and reads back.
* `speaker_volume` is the audio settings slider
  (`AudioSettingFragment:292` → `setSpeaker_volProc`, msgType `10015`); the
  cloud device info carries `speaker_vol`, so the number is seeded at discovery.
  ***Verified on the user's N1 Plus, 2026-12-06:** the slider applies and reads
  back. The effect on sound level is still unmeasured.
* Wake behaviour: after a few minutes idle a battery camera stops answering. The
  service sends `WatchDevice` first and waits up to 6 s; without it a write gets
  no reply at all. A write is only re-woken when the device has been quiet for
  45 s.
* Latency: 1–3 s warm, up to ~8 s for the first write after a wake.
* Read-back: the `AppControlReply` payload is authoritative. When it is empty
  (`{}`) the write is accepted but not echoed; when it is non-empty the value is
  compared against the request and a mismatch raises `not_applied`.

## 3. PPPP command catalog (reference)

Constants from `com/xm/sdk/struct/APPToDevS.java` (id ≥ 15), with the bodies from
`XMStreamComCtrl`:

| Command | ID | Body |
|---|---|---|
| `GET/SET_SCENE_MODE` | 15 / 16 | `{camera_sn, channel}` / `+ {scene_mode, camera_scene:[{camera_sn, record_state, push_state, camera_alarm_state, base_alarm_state}]}` |
| `SET_CAMERA_ON` / `GET_CAMERA_OFF` | 17 / 18 | `+ {camera_on: 0\|1}` |
| `GET/SET_CAMERA_WORK_MODE` | 24 / 25 | `+ {work_mode}` |
| `SET_CAMERA_SPOTLIGHT_CTRL` / `SET_CAMERA_SPOTLIGHT` | 27 / 28 | `+ {ctrl, spotlight_bri?}` |
| `CTRL_MQTT` | 29 | `{camera_sn, channel}` |
| `GET/SET_MDETECTPARAM` | 105 / 304 | `+ {width, hight, startx, starty, endx, endy, sensitivity, enable}` |
| `GET_ARMINGINFO` / `GET_ARMINGSTATUS` / `SET_ARMING` | 107 / 108 / 311 | `+ {type, arminglist}` |
| `GET/SET_IRMODE` | 110 / 308 | `+ {irmode[, starttime, endtime]}` |
| `GET/SET_PIRCTRL` | 111 / 309 | `+ {ctrl}` |
| `GET/SET_PIRSENSITIVITY` | 112 / 310 | `+ {sensitivity}` |
| `GET/SET_LEDCTRL` | 328 / 329 | `+ {ctrl}` |
| `GET/SET_SADTHR` | 336 / 337 | `+ {sadthr}` |
| `GET/SET_LIGHTSTATUS` | 351 / 350 | `+ {ctrl}` |
| `GET/SET_ALARMSOUNDSTATUS` | 352 / 353 | `+ {ctrl, alarmno[, play_time]}` |
| `GET/SET_DEVICE_SOUND_STATUS` | 361 / 362 | `+ {ctrl}` |
| `HOMEBASE_LIVE_ENABLE` | 390 | `{channel, list:[{sn, streamType}], videoKeepAlive_2}` |
| `HEART_BEATS` | 2001 | empty |

### Why the app does not use them

**Every PPPP write command is acknowledged and then ignored by this firmware.**
Measured on the H1 + N1 Plus, with the camera awake and even while it was
streaming video:

| Command | Answer | Effect |
|---|---|---|
| `SET 308 irmode=0` | `{"result":"ok","channel":0}` | `GET 110` still `irmode:1`; cloud unchanged |
| `SET 308 irmode=3` | `{"result":"fail","errno":2,"errinfo":"The value of the json node is not in scope"}` | value *is* validated, so the command exists |
| `SET 309 ctrl=0` | `{"result":"ok"}` | `GET 111` still `ctrl:1` |
| `SET 17 camera_on=0` | `{"result":"ok"}` | live view still delivered 285 frames; cloud `camera_on` stayed `1` |
| `GET 18`, `GET/SET 328/329`, `GET 336`, `GET 357`, `GET 361` | `{"result":"fail","errno":9999,"errinfo":"This feature is not supported"}` | not implemented |
| `GET 110` / `GET 111` / `GET 352` | `{"irmode":1}` / `{"ctrl":1}` / `{"status":1}` | read-only, and identical for every camera |

The app agrees: none of the P2P control callbacks
(`onGetIRModeProcResult`, `onSetPIRSensitivityProcResult`, …) are implemented
anywhere in `com.baseus`; all settings travel over MQTT. The P2P layer is used
for live video only.

## 3.1 Security modes (`scene_mode`)

`scene_mode` is the arm/disarm profile of a camera, not a camera on/off switch.
The P2P form of the same command (cmd 16) shows what a mode resolves to, per
camera:

```json
{"scene_mode": 1,
 "camera_scene": [{"camera_sn": "...", "record_state": 1, "push_state": 1,
                   "camera_alarm_state": 1, "base_alarm_state": 1}]}
```

`record_state` = record, `push_state` = notifications, `camera_alarm_state` =
the camera's own alarm voice (`alert_voice`), `base_alarm_state` = the
HomeStation's siren.

The app only ever sends the selector `{"scene_mode":{"mode":m,"status":s,"plan":[]}}`:
in 1.15.0 `CameraSceneInfo` is unused dead code and there is no caller of
`setDeviceSceneMode`, so the **device** resolves the mode into those four flags.
That is why the four flags cannot be read back over MQTT.

Mode values and what Baseus says about them (verbatim from the app's strings):

| Mode | Label | Description (app string) |
|---|---|---|
| `0` | Home Mode | "The camera is in operation and will record. Notifications will be sent, but the alarm will not sound. You can set this mode when you are at home. If you don't want to receive notifications when you're at home, please disable them on your device in settings." |
| `1` | Away Mode | "The camera is in operation and will record and send notifications, but no alarm will sound. You can set this mode when you are away from home." |
| `2` | Disarmed | "All detection features are disabled and no alerts are sent. Rules in this mode cannot be edited." / "Disable all device triggers." |
| `3` | Schedule | "Enable as scheduled." / "The security mode will automatically switch according to the schedule." |
| `4`–`6` | Custom | "Add Security Mode": per-mode rules, including alarm on/off, notification on/off and an alarm delay ("Armed Away", "Delayed alarm at home"). |

Home vs Away — what actually differs? On the **camera** side, nothing that
Baseus documents: both "record and send notifications, but no alarm will sound".
The two only diverge in their stated intent and in the HomeStation layer:

* `away_mode_desc`: "activate all devices when no one is at home";
  `away_mode_remark`: "Enable when you leave home".
* `home_mode_desc`: "You can enable this mode when people are home".
* the scene payload carries `base_alarm_state` next to `camera_alarm_state`, and
  custom modes can set an alarm delay per situation ("Armed Away" vs "Delayed
  alarm at home", "Entry Delay") — that base-alarm layer is the only place a
  Home/Away difference can live.

Measured: armed Away for 10 s, then Home again — mode changed, `status` stayed
`3`, `plan` stayed `[]`, and every other `child_info` field was identical. So the
difference is **not observable from the API, the cloud or the camera state**; it
can only show up when an armed HomeStation actually alarms. Treat Home and Away
as "same camera behaviour, different escalation intent"; the mode with a
materially different effect is Disarmed.

Cross-cutting: "You can select from the following security modes: Away, Home,
Schedule or Customize. In each mode, you can choose whether the device sounds an
alarm or sends alarm alert notifications when triggered."

So the mode gates the **alarm pathway** (HomeStation siren, camera alarm voice,
and the paid escalation — police platform, SMS/voice to emergency contacts) and,
in custom modes, also recording and notifications. Baseus' own blog words it
plainly: modes "allow you to quickly arm or disarm alerts with a single tap".

Measured on the H1 + N1 Plus (`mode 0 -> 1 -> 0`):

* the camera echoes the new mode in `AppControlReply` and pushes a
  `DeviceProperty` with it;
* Baseus' cloud holds the new mode within ~3 s and keeps it, i.e. the device
  adopted it (not just an echo);
* `status` stayed `3` and `plan` stayed `[]` in every mode, and no other
  `child_info` field moved (`record_auto_stop`, `detection_type`, `PIR`,
  `camera_on` unchanged) — consistent with the device, not the cloud, holding
  the per-mode rules.

What is still unproven: that an actual event while armed sounds the HomeStation
siren / suppresses alerts. That needs a trigger, and the four flags are not
exposed over MQTT, so it can only be observed by walking past an armed camera.

## 4. Cloud telemetry paths (pinned)

Camera (`child_info`):

| Field | Path |
|---|---|
| battery % | `battery` (95) |
| charging | `charge_state` (0) |
| Wi-Fi | `wifi_signal` in **dBm** (`-72`) → mapped to 0–100 with `2*(dbm+100)` |
| temperature | `temperature` |
| controls | `camera_on`, `light_status`, `NightVisionMode`, `alert_voice`, `PIR.pir_state`, `PIR.pir_sen`, `scene_mode.mode` |

HomeStation (`device_info`):

| Field | Path |
|---|---|
| SD total / free (MB) | `Storage.total` / `Storage.free` |
| SD present | `Storage.card_state` (1) |
| status LED | `led_status` |
| Wi-Fi SSID | `cur_ssid` |

Firmware: no `sw_version`/`firmware` field is present on either device, so the
firmware sensors stay unavailable.

## 5. Unverified / not shipped

* PPPP write commands (`308`, `309`, `17`, `16`, `353`, `329`, …): the device
  ACKs but does not apply them. Not used, not exposed.
* HomeStation `led_status`: present in the cloud, but no working write path was
  found (`SET 329` is unsupported on both the base and the camera).
* `night_vision` value `3`: rejected (`errno 2`); only `0`, `1`, `2` exist.
* `security_mode` `custom` (mode `3`): requires a schedule plan; not shipped.
* Audible siren activation from a Home Assistant switch action: not verified
  independently of the Baseus live-view test.
* Motion sensitivity is a 0–100 number; the app's slider produces arbitrary
  values (`40`, `55`, `70`, `78`, `92` were observed), so no fixed step ladder
  is assumed.
