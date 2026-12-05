# Baseus Camera Bridge (app)

This app is the server half of
[Baseus Camera Bridge](https://github.com/al-wi/baseus-camera-bridge): it logs in
to the Baseus cloud once, bridges the cameras' local P2P stream to
RTSP/WebRTC/HLS with MediaMTX, and serves a local control API on port 8780.

Install it through the app store after adding
`https://github.com/al-wi/baseus-camera-bridge` as a repository, then pair it
with the companion Home Assistant integration.

See [DOCS.md](DOCS.md) for the options, ports and API, and
[../docs/PROTOCOL.md](../docs/PROTOCOL.md) for the verified device protocol and
control catalog.
