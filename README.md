# Panasonic HC-X2 / HC-X20 Remote Control (HC-ROP / P2Control)

A dependency-free Python client for remotely controlling **Panasonic HC-X2 and
HC-X20** camcorders over the network, using the same **HC-ROP / P2Control**
protocol as Panasonic's official HC ROP app.

Control white balance, R/B gain, iris, focus, zoom, gain, shutter, recording,
tally, audio and menu over TCP, and read live telemetry (iris / focus / zoom /
lens model / gamma / color temp / recording events) pushed over UDP.

> **Why this exists:** the HC-X consumer/prosumer camcorder line uses HC-ROP
> (binary XML over TCP 49152 + UDP 49153), **not** the AW PTZ CGI protocol that
> most existing tools speak. There was a 3.5-year-old
> [open request](https://github.com/bitfocus/companion-module-requests/issues/1001)
> for exactly this with no public protocol implementation. This repo documents
> the protocol and ships a working client.

Tested on real **HC-X2** and **HC-X20** bodies. The protocol is shared across
much of the HC-X / AG-CX family, so HC-X1500 / HC-X2000 / AG-CX10 etc. are
likely compatible (untested here, reports welcome).

## Features

- **Zero dependencies** - pure Python standard library (`socket`, `hashlib`,
  `struct`, `threading`). Works on Python 3.8+.
- **Single-handshake auth** - HTTP Digest-style login, then the auth token and
  session ID are reused so every command is a single round-trip.
- **Live UDP telemetry** - background listener decodes the `0x06` optical and
  `0x0A` camera-status packets into a merged state dict (iris, focus in metres,
  zoom in mm, lens model, gamma, ND, color temp, WB channel, R/B gain, pedestal).
- **Recording events** - decodes `0x00` event packets (RecordingBegin/End,
  clip/card updates) and `0x01` timecode, so you get push notifications instead
  of polling.
- **Keep-alive + auto-reconnect** - handles the 12-20s session timeout window.
- High-level wrappers for WB / gain / pedestal / iris / focus / zoom / shutter /
  gamma / recording / tally / audio / menu, plus a raw `cam_ctl()` escape hatch
  for any of the ~260 documented `$Cmd` commands.
- Measured **iris internal-value to F-stop quantum table** for the HC-X2 lens.

See [PROTOCOL.md](PROTOCOL.md) for the full command reference and
reverse-engineering notes.

## Quick start

```bash
git clone https://github.com/magichao326/panasonic-hc-x2-control.git
cd panasonic-hc-x2-control
# no pip install needed - standard library only
python3 hcrop_client.py <CAMERA_IP> <USERNAME> <PASSWORD>
```

On the camera, enable **NETWORK > IP REMOTE**, set **HC ROP PORT** (default
49152) and create a **USER ACCOUNT** (username <= 31 chars, password 8-15 chars).
Use those credentials, not any admin default.

```python
from hcrop_client import HCROPClient

cam = HCROPClient("192.168.1.50", "your_user", "your_password")
cam.connect()

print(cam.device_info)          # {'model': 'HC-X2', 'serial': ..., 'udp_port': 49153}
print(cam.get_full_state())     # live telemetry from UDP push

# White balance / color
cam.trigger_awb()               # auto white balance (point a white card first)
cam.set_wb_preset("A")
cam.set_red_gain(30)            # -200..200 (auto-switches WB to Ach/Bch if needed)
cam.set_blue_gain(-15)

# Exposure
cam.set_iris(4000)             # internal 2970 (F1.8) .. 8174 (closed)
cam.set_auto_iris(False)
cam.gain_step(+1)              # master gain is step-only, roughly +3 dB
cam.set_shutter_mode("FIX")

# Focus / zoom (continuous, signed speed)
cam.set_auto_focus(False)
cam.set_focus_speed(-3)        # -6 near .. +6 far, 0 stops
cam.set_zoom_speed(4)          # -8 wide .. +8 tele, 0 stops

# Recording
cam.rec_toggle()               # start/stop trigger
for e in cam.get_recent_events():
    print(e)                    # {'name': 'RecordingBegin', ...}

cam.disconnect()
```

See [`examples/multi_camera.py`](examples/multi_camera.py) for driving several
bodies at once (multi-cam sync is the main thing the official app can't do).

## Protocol at a glance

| Channel | Transport | Purpose |
|---|---|---|
| Control | TCP 49152 | XML commands (`<P2Control><CamCtl>$Cmd:=Val</CamCtl></P2Control>`) |
| Telemetry | UDP 49153 (port+1) | Camera pushes binary status; keep alive with a 3-byte `0xff 0x01 0xff` heartbeat every 5s |
| Live preview | UDP (dynamic) | H.264 baseline / MJPEG monitor stream (not implemented here) |

Auth is a simplified HTTP Digest: `HA1 = MD5(user:realm:pass)`,
`token = MD5(HA1:nonce)`. Handshake is Login -> Realm/Nonce -> Auth + Query env
-> Auth + `$Connect:=On` + `$MyName` -> SessionID, after which the token and
session ID are reused.

The official Panasonic **P2 Device Control Protocol & Command** spec (Rev 1.00,
2019) is publicly downloadable without login and documents the base command set,
though it predates the HC-X2/X20 and does not list them:
`https://eww.pass.panasonic.co.jp/pro-av/support/content/guide/DEF/P2Protocol_and_Command.zip`

## Credits and prior art

This project builds directly on earlier reverse-engineering work. The UDP packet
type map, the custom 12-bit float decoder, the `MyName` handshake values and the
optical/camera-status field layouts come from:

- **[elianterelle/p2-camera-connection](https://github.com/elianterelle/p2-camera-connection)**
  (MIT) - TypeScript implementation used by Bitfocus Companion. The core protocol
  understanding here is derived from and aligned with this project.
- **[dgatwood/VISCAPTZ](https://github.com/dgatwood/VISCAPTZ)** - `p2protocol.c`,
  a fully annotated 65-byte optical-packet C struct.

This repo's additions: HC-X2 / HC-X20 verification on real hardware, the measured
iris quantum table, the R/B-gain WB-mode precondition fix, recording-event and
timecode decoding, a shared-listener multi-camera design, and a pure-stdlib
Python port.

Related: [bitfocus/companion-module-panasonic-p2](https://github.com/bitfocus/companion-module-panasonic-p2)
(issues #17, #26, #27 track HC-X2 gaps that this protocol path addresses).

## Disclaimer

Not affiliated with or endorsed by Panasonic. "HC-X2", "HC-X20", "HC-ROP" and
"P2" are trademarks of their respective owners. This is an independent,
community reverse-engineering effort provided as-is for interoperability. No
Panasonic copyrighted documentation is redistributed here; only publicly
available links are referenced. Use at your own risk.

## License

MIT - see [LICENSE](LICENSE).
