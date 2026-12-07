# Baseus Camera Bridge

Home Assistant **app** + companion **integration** for Baseus Security cameras
(N1 Plus behind an H1 HomeStation, and standalone Baseus cameras).

The app talks to the HomeStation/camera over the local P2P protocol, decrypts
the live stream, and republishes it as **RTSP / WebRTC / HLS** through MediaMTX.
It also runs a small local HTTP API that exposes the device controls the Baseus
app itself uses (security mode, camera on/off, motion detection, motion
sensitivity, status LED, night vision, siren, spotlight, spotlight
brightness, speaker volume).

The integration turns all of that into native Home Assistant entities and is
auto-discovered by Supervisor.

## What it is

| Piece | What it does |
|---|---|
| `baseus_camera_bridge/` | Home Assistant app (Supervisor). Cloud discovery, P2P bridge, MediaMTX, local control API on port 8780. |
| `custom_components/baseus_camera_bridge/` | HACS integration. Cameras, battery/Wi-Fi/firmware sensors, connectivity, and the control entities. |
| `docs/PROTOCOL.md` | The verified device protocol and control catalog (message shapes, values, evidence). |

Live view fixes over earlier bridges:

* XM heartbeat (cmd 2001) every 3 s — without it the HomeStation ends live view
  after ~120 s.
* PPPP `ALIVE` every 2 s instead of 10 s.
* DRW ACKs sent straight from the socket callback, so they never queue behind
  reassembly/decryption.
* `DrwReorder` repairs retransmits/reordering before reassembly.
* `FrameWriter` drops to the next keyframe instead of blocking the event loop.
* `-use_wallclock_as_timestamps 1` + `-fflags +genpts` for ffmpeg.

Controls — security mode, camera on/off, motion detection, motion sensitivity,
status light, night vision, the alarm voice and the spotlight — go over **Baseus's MQTT broker**,
which is the transport the Baseus app itself uses; the local P2P write commands
are acknowledged and then ignored by the HomeStation (measured, see
[docs/PROTOCOL.md](docs/PROTOCOL.md)). Controls therefore need the Baseus cloud,
while live view stays fully local.

## Install the app

1. Settings → Apps → App store → ⋮ → Repositories → add
   `https://github.com/al-wi/baseus-camera-bridge`.
2. Install **Baseus Camera Bridge**.
3. Open the app's **Configuration** tab, enter your Baseus account e-mail and
   password (region `AUTO` is fine), and start the app.
4. The log prints one `rtsp://<ip>:8554/<slug>` line per camera.

If the Baseus phone app signs out, [share the cameras with a separate phone
account](baseus_camera_bridge/DOCS.md#use-two-accounts-to-avoid-phone-logouts)
so the bridge can keep using the owner account.

Ports used: `8554/tcp` (RTSP), `8888/tcp` (HLS), `8889/tcp` + `8189/udp`
(WebRTC), `8780/tcp` (local API).

## Install the integration

1. HACS → ⋮ → Custom repositories → add
   `https://github.com/al-wi/baseus-camera-bridge`, type **Integration**.
2. Install **Baseus Camera Bridge**, then restart Home Assistant.
3. Settings → Devices & services → the discovered **Baseus Camera Bridge**
   entry appears automatically. Accept it.

If discovery does not appear, set the app option `api_token` to a value of your
choice, restart the app, and add the integration manually with host
`127.0.0.1`, port `8780` and that token.

## Automation example: control motion detection from a door lock

In Home Assistant, create an automation, choose **Edit in YAML**, and paste
the configuration below. Replace `lock.front_door` and the switches in
`motion_switches` with your own entity IDs. Select each camera's **Motion
Detection** switch, not its camera power switch.

```yaml
alias: 'Cameras: Set motion detection from front door lock'
triggers:
  - trigger: state
    entity_id: lock.front_door
    to:
      - locked
      - unlocked
actions:
  - variables:
      motion_switches:
        - switch.front_door_motion_detection
        - switch.backyard_motion_detection

  - choose:
      - conditions:
          - condition: state
            entity_id: lock.front_door
            state: locked
        sequence:
          - action: switch.turn_on
            target:
              entity_id: "{{ motion_switches }}"
      - conditions:
          - condition: state
            entity_id: lock.front_door
            state: unlocked
        sequence:
          - action: switch.turn_off
            target:
              entity_id: "{{ motion_switches }}"
mode: restart
```

Locking enables motion detection; unlocking disables it without turning the
cameras off. This can stop motion-triggered recordings as well as alerts.
Other lock states leave motion detection unchanged. Use this automation in
place of a lock-to-security-mode automation if you want to control detection
directly.

## Automation example: send a motion snapshot to your phone

Paste this into **Edit in YAML** for a new automation. Replace the motion
event, lock, and last-motion image entities with your own, and choose your
Home Assistant Companion App `notify.mobile_app_*` action.
Set both dashboard paths to a view in your Home Assistant, or remove them
if you do not want the notification to open a dashboard.

The automation ignores motion events that are 60 seconds old or older and
only notifies while the door is locked. Remove the lock condition if you want
notifications regardless of lock state.

```yaml
alias: 'Camera: Motion notification'
description: Sends the last motion image to your phone
triggers:
  - trigger: state
    entity_id: event.backyard_motion
    not_to:
      - unknown
      - unavailable
conditions:
  - condition: template
    value_template: >
      {% set at = trigger.to_state.attributes.get('at') | as_datetime(default=none) %}
      {{ at is not none and (now() - at).total_seconds() < 60 }}
  - condition: state
    entity_id: lock.front_door
    state: locked
actions:
  - action: notify.mobile_app_your_phone
    data:
      title: 'Motion: Backyard'
      message: >
        Motion at {{ trigger.to_state.attributes.at | as_timestamp(default=none)
        | timestamp_custom('%H:%M:%S', default='?') }}
      data:
        image: /api/image_proxy/image.backyard_last_motion
        tag: backyard_motion
        group: cameras
        url: /lovelace/cameras
        clickAction: /lovelace/cameras
        channel: Motion
mode: queued
max: 10
max_exceeded: silent
```

## Automation example: send a live snapshot when the doorbell rings

Use your doorbell's MQTT message as the trigger, not the camera's motion
event. The **Capture live snapshot** action opens the selected Baseus
camera's stream on demand and saves one fresh frame. It never uses a cached
JPEG or motion thumbnail. If the camera is idle, the notification waits
for the stream to start. Update both the bridge app and the integration
to use this action; no shell command or RTSP credentials are needed.

Paste the automation into **Edit in YAML**. Replace the MQTT topic and
payload with your doorbell's topic and code, select your Baseus camera
entity, and set the Companion App notification actions. This example
expects an MQTT JSON message such as `{"value": 1234567}`.

```yaml
alias: 'Doorbell: Live snapshot notification'
triggers:
  - trigger: mqtt
    topic: home/rf_gateway/doorbell
    payload: '1234567'
    value_template: "{{ (value_json | default({})).value | default('') }}"
actions:
  - variables:
      snapshot: "doorbell_{{ now().strftime('%Y%m%d_%H%M%S_%f') }}.jpg"
  - action: baseus_camera_bridge.capture_live_snapshot
    target:
      entity_id: camera.front_door
    data:
      filename: "/media/{{ snapshot }}"
    response_variable: capture
    continue_on_error: true
  - variables:
      attachment: >-
        {{ {'image': '/media/local/' ~ snapshot}
           if capture is defined and capture
           else {} }}
  - parallel:
      - action: notify.mobile_app_your_phone
        data:
          message: Someone rang the doorbell.
          data: "{{ attachment }}"
      - action: notify.mobile_app_second_phone
        data:
          message: Someone rang the doorbell.
          data: "{{ attachment }}"
mode: single
```

If capture fails, both phones still get a text notification. To test on-demand
startup, close any live views, let the stream go idle, and ring the doorbell.

### Advanced: notify immediately, then add the snapshot

Use this instead of the basic automation if you want the alert before the
camera wakes up. Tapping the notification opens the camera's live view.
Once the snapshot is ready, the automation updates the alert using the
same notification tag. If capture fails, the original text alert stays.

Set `camera_entity` and `phones` to your own camera and Companion App
actions, and replace the example MQTT topic and payload as above.

```yaml
alias: 'Doorbell: Instant alert with snapshot update'
triggers:
  - trigger: mqtt
    topic: home/rf_gateway/doorbell
    payload: '1234567'
    value_template: "{{ (value_json | default({})).value | default('') }}"
actions:
  - variables:
      snapshot: "doorbell_{{ now().strftime('%Y%m%d_%H%M%S_%f') }}.jpg"
      camera_entity: camera.front_door
      camera_link: "/?more-info-entity-id={{ camera_entity }}"
      phones:
        - notify.mobile_app_your_phone
        - notify.mobile_app_second_phone

  - repeat:
      for_each: "{{ phones }}"
      sequence:
        - action: "{{ repeat.item }}"
          continue_on_error: true
          data:
            title: Doorbell
            message: Someone rang the doorbell.
            data:
              tag: "{{ snapshot }}"
              url: "{{ camera_link }}"
              clickAction: "{{ camera_link }}"

  - action: baseus_camera_bridge.capture_live_snapshot
    target:
      entity_id: "{{ camera_entity }}"
    data:
      filename: "/media/{{ snapshot }}"
    response_variable: capture
    continue_on_error: true

  - condition: template
    value_template: >-
      {{ capture is defined and capture is mapping
         and camera_entity in capture }}

  - repeat:
      for_each: "{{ phones }}"
      sequence:
        - action: "{{ repeat.item }}"
          continue_on_error: true
          data:
            title: Doorbell
            message: Someone rang the doorbell.
            data:
              tag: "{{ snapshot }}"
              url: "{{ camera_link }}"
              clickAction: "{{ camera_link }}"
              image: "/media/local/{{ snapshot }}"
              alert_once: true
              push:
                interruption-level: passive

mode: single
```

### Automatically delete old doorbell snapshots

The doorbell automation saves each JPEG in `/media` and does not delete old
files. This optional cleanup runs daily and removes only timestamped
`doorbell_` JPEGs in that directory that are more than seven days old.
Older notifications may no longer be able to reload their attachments.

If you use `shell_command: !include_dir_named shell/`, save this as
`shell/cleanup_doorbell_snapshots.yaml`. Otherwise, add the same command as
`cleanup_doorbell_snapshots` under `shell_command:` in `configuration.yaml`.

```yaml
>-
  find /media -maxdepth 1 -type f
  -name 'doorbell_????????_??????_??????.jpg'
  -mmin +10080 -delete
```

Before enabling cleanup, replace `-delete` with `-print`, reload Shell
Command, and run `shell_command.cleanup_doorbell_snapshots` in
**Developer Tools → Actions** to preview the files it would remove.
Then restore `-delete` and reload Shell Command again.

Add this as a separate automation:

```yaml
alias: 'Doorbell: Delete old snapshots'
triggers:
  - trigger: time
    at: '03:15:00'
actions:
  - action: shell_command.cleanup_doorbell_snapshots
mode: single
```

## Migrating from pickeld

The slugs are unchanged, so existing `rtsp://<host>:8554/<slug>` URLs keep
working.

1. Stop and uninstall the **Baseus Cam Bridge** app.
2. Remove the `baseus_security` integration (Settings → Devices & services →
   Baseus Security → Delete).
3. Install this app and integration as above.

## Credits

Protocol work stands on the shoulders of
[pickeld/baseus-cam-bridge](https://github.com/pickeld/baseus-cam-bridge) and
[pickeld/baseus-home-assistant](https://github.com/pickeld/baseus-home-assistant)
(MIT), the timeout fixes from
[saschaweiss/baseus-cam-bridge](https://github.com/saschaweiss/baseus-cam-bridge)
and
[beavis108/baseus-cam-bridge-fork](https://github.com/beavis108/baseus-cam-bridge-fork)
(MIT), and the ALIVE cadence finding from
[meowgoober/soliom-home-camera-ha](https://github.com/meowgoober/soliom-home-camera-ha).

## License

MIT — see [LICENSE](LICENSE). Third-party copyright notices are in
[NOTICE](NOTICE).
