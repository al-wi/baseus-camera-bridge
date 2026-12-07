# Baseus Camera Bridge

Watch and control Baseus Security cameras from Home Assistant. The bridge app
provides local live video over RTSP, WebRTC, and HLS. The Home Assistant
integration adds camera entities, motion events, sensors, and controls such as
the camera power and motion detection switches.

Live video stays on your local network. Camera discovery and device controls
use the Baseus cloud.

## Compatibility

- **Cameras:** Tested with N1 Plus cameras connected to an H1 HomeStation. The
  bridge also handles standalone Baseus cameras, but not every model is verified.
- **Home Assistant:** The bridge app requires Supervisor and runs on 64-bit ARM
  (`aarch64`) or x86 (`amd64`). The integration requires Home Assistant
  2025.6.0 or later and is installed through HACS.
- **Account:** You need a Baseus Security account with access to the cameras.

## Install the app

1. In Home Assistant, go to **Settings → Apps → App store → ⋮ → Repositories**.
   Add `https://github.com/al-wi/baseus-camera-bridge`.
2. Install **Baseus Camera Bridge**.
3. Open its **Configuration** tab. Enter your Baseus account email and
   password. Leave the region on `AUTO` unless you need to select it manually.
4. Start the app.

If the Baseus phone app signs out, [share the cameras with a separate phone
account](baseus_camera_bridge/DOCS.md#use-two-accounts-to-avoid-phone-logouts)
so the bridge can keep using the owner account.

See the [app guide](baseus_camera_bridge/DOCS.md) for configuration options,
ports, and troubleshooting.

## Install the integration

1. In **HACS → ⋮ → Custom repositories**, add
   `https://github.com/al-wi/baseus-camera-bridge` as an **Integration**.
2. Install **Baseus Camera Bridge**, then restart Home Assistant.
3. Go to **Settings → Devices & services** and add the discovered
   **Baseus Camera Bridge** integration.

If Home Assistant does not discover the integration, set `api_token` in the
app's configuration and restart the app. Add the integration manually with
host `127.0.0.1`, port `8780`, and the same token.

## Check that it works

1. Open the bridge app's **Log** tab. Look for an `rtsp://<ip>:8554/<slug>`
   line for each camera.
2. In **Settings → Devices & services**, open a camera device under
   **Baseus Camera Bridge**. Open its camera entity and check that live video
   starts. An idle camera may take a moment to start streaming.

If a camera is missing or the stream does not start, see the
[app's debugging guide](baseus_camera_bridge/DOCS.md#debugging). For transport
details and the list of verified controls, see the
[protocol reference](docs/PROTOCOL.md).

If the siren or spotlight does not respond, check the
[motion prerequisites](baseus_camera_bridge/DOCS.md#siren-and-spotlight).

## Automation examples

- [Control motion detection from a door lock](#automation-example-control-motion-detection-from-a-door-lock)
- [Send a motion snapshot to your phone](#automation-example-send-a-motion-snapshot-to-your-phone)
- [Send a live snapshot when the doorbell rings](#automation-example-send-a-live-snapshot-when-the-doorbell-rings)
  - [Notify immediately, then add the snapshot](#advanced-notify-immediately-then-add-the-snapshot)
  - [Automatically delete old doorbell snapshots](#automatically-delete-old-doorbell-snapshots)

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
event and lock entities, and choose your Home Assistant Companion App
`notify.mobile_app_*` action. Set both dashboard paths to a view in your Home
Assistant, or remove them if you do not want the notification to open a dashboard.

Update both the bridge app and the integration. Use the event's `image_url`
instead of a fixed `/api/image_proxy/...` URL so each alert shows the right
event. If the bridge could not download the thumbnail, the alert is text only.
Thumbnails stay in the bridge's recent-event cache, not in a recordings folder.

The automation ignores motion events that are 60 seconds old or older and
only notifies while the door is locked. Remove the lock condition if you want
notifications regardless of lock state.

```yaml
alias: 'Camera: Motion notification'
description: Sends a motion alert with its own image when available
triggers:
  - trigger: state
    entity_id: event.backyard_motion
    attribute: event_id
conditions:
  - condition: template
    value_template: >
      {% set event = trigger.to_state %}
      {% set at = (event.attributes.get('at') if event else none) | as_datetime(default=none) %}
      {{ trigger.from_state is not none and at is not none
         and event.attributes.get('event_id') is not none
         and (now() - at).total_seconds() < 60 }}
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
      data: >-
        {% set notice = {'group': 'cameras', 'url': '/lovelace/cameras',
                         'clickAction': '/lovelace/cameras', 'channel': 'Motion'} %}
        {% set image = trigger.to_state.attributes.get('image_url') %}
        {{ dict(notice, image=image) if image else notice }}
mode: queued
max: 20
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

Protocol work builds on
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
