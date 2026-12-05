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
