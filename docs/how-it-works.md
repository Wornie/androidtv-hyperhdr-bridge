# How it works

```mermaid
flowchart LR
    subgraph TV["Android TV (rooted, Magisk)"]
        B["android-bridge<br/>96x54 screen capture"]
    end
    subgraph BOX["HyperHDR host (any always-on Linux machine)"]
        H["HyperHDR"]
        T["tvled arbiter<br/>(+ optional modules)"]
        U["USB capture card<br/>(HDMI source)"]
    end
    E["Amazon Echo"]
    M["Home Assistant / MQTT<br/>(optional)"]
    L["LED controller + strip"]

    B -- "frames, priority 150" --> H
    B -- "TV state every 2 s" --> T
    T -. "stream on/off" .-> B
    U -- "priority 240" --> H
    E -- "Hue v1: tvled, ambilight<br/>(hue module)" --> T
    M -. "commands (mqtt module)" .-> T
    T -. "discovery, state" .-> M
    T -- "LED output on/off, colour" --> H
    T -. "brightness, on/off (WLED API, optional)" .-> L
    H -- "any HyperHDR LED device" --> L
```

## The bridge (on the TV)

- Asks Android's compositor (SurfaceFlinger) for a **96x54 screenshot**, scaled down on the GPU, 30 times a second
  while the picture changes and 5 times a second when it is static. Unchanged frames are not sent.
- The screenshot API is internal and changed in almost every Android release, so the bridge picks the right one at
  startup (shown as `capture_api` in the status):

  | Android | API |
  |---|---|
  | 14, 15, 16 | `IWindowManager.captureDisplay` with a listener (its callback type changed in 15) |
  | 12, 13 | `SurfaceControl.captureDisplay` (synchronous) |
  | 10, 11 | `SurfaceControl.screenshotToBuffer` |

  The app in front comes from `getFocusedRootTaskInfo` (12+) or `getFocusedStackInfo` (10-11).
- Reads the screenshot buffer **in place** with a 3 KB native helper (SurfaceFlinger allocates it CPU-readable),
  converting RGBA straight into the outgoing message and detecting changes in the same pass. No Bitmap, no GPU
  readback, no per-frame allocations. Built for armeabi-v7a, arm64-v8a, x86 and x86_64; the bridge loads the one
  matching its own process. If it can't be used (unusual pixel format, a driver that refuses CPU access), the
  bridge falls back to a slower Bitmap copy automatically.
- Streams the frames to HyperHDR's flatbuffers server at **priority 150**, above the HDMI capture card (240).
- Works out what is on screen: an Android app, the HDMI input, another input, or screen off. Android tells it when
  the app in front changes (no polling); the active HDMI port comes from HDMI-CEC.
- Reports that state, plus the foreground app's package, to tvled every 2 seconds and on every change.
- Runs as root via `app_process` at the lowest CPU priority, so playback always comes first.

HDMI inputs are drawn on a hardware video plane that screenshots cannot see, which is why HDMI sources use a
capture card on the HyperHDR host instead. DRM-protected video (secure layers) also captures as black.

## tvled (on the HyperHDR host)

The single authority over the strip. Priority:

1. **tvled on**: show its colour (sent through HyperHDR at priority 20, so changes cross-fade smoothly)
2. **TV on and ambilight on**: show the TV picture (TV capture in apps, capture card on HDMI)
3. otherwise **off**

| Situation | Strip |
|---|---|
| TV off / standby | off |
| TV off, "Alexa, turn tvled on" | last tvled colour, until the TV turns on |
| TV on | ambilight |
| "Alexa, set tvled to red" while the TV is on | red, until "tvled off", "ambilight on" or the TV turns off |
| "Alexa, set ambilight to 30%" | ambilight continues at 30 % |
| "Alexa, turn ambilight off" | off, until "ambilight on" or the TV turns on/off |
| plain "tvled on" while ambilight runs (e.g. "comfy lights on" for a group) | ignored, so group commands don't interrupt; a colour still takes over |

Every time the TV turns on or off, overrides reset (tvled off, ambilight on), whichever integration set them. The
TV/HDMI sources keep running underneath a colour, so going back to ambilight is instant.

"TV off" means no report from the bridge for 6 seconds (three missed reports). A normal standby is reported
straight away by the bridge; the timeout only covers a crash, power cut or lost network. A half-asleep Android TV
can still answer pings, so network reachability is deliberately not used.

### Core and modules

The core is deliberately small: TV state in, rules, HyperHDR (and optional WLED-style controller) out, plus a
local HTTP API. It needs nothing but Python's standard library. Integrations are optional modules in
`libreelec/modules/`, enabled in `config.json`; they only use the core's API, so a failing module (or a broker
that is down) never affects the lighting.

| Module | Default | What it adds |
|---|---|---|
| `hue` | on | Alexa control with no skill or cloud (Hue bridge emulation, below) |
| `mqtt` | off | Home Assistant entities via MQTT discovery, and anything else that speaks MQTT (openHAB, Node-RED, Homey, ioBroker, ...). Availability uses an MQTT last will, so the entities show "unavailable" the moment tvled stops |

Core HTTP API (port 80): `GET /state` returns the current state; `POST /command` takes
`{"target": "tvled" | "ambilight", "on": true|false, "rgb": [r, g, b], "ct": mireds, "bri": 0-255}`.

**Alexa without a skill (`hue` module):** tvled emulates a Philips Hue bridge (v1 API, SSDP discovery, HTTP on port 80), the same
local method WLED uses. Like any Hue bridge it has no authentication, so anything on your LAN can control the
lights. TV-state reports are accepted only from the TV.

## Performance

Measured on the development TV (Toshiba, MStar/MediaTek M7632, 4x Cortex-A55 @ 1.5 GHz, Android TV 14) with
SmartTube playing 4K, 30 fps capture, CPU as a share of one core:

| Capture size | Bridge (v2.0) | Bridge (v1.4, Bitmap copies) |
|---|---|---|
| 64x36 | ~5 % | ~15 % |
| 96x54 (default) | ~6 % | |
| 128x72 | ~7 % | |
| 160x90 | ~9 % | |

SurfaceFlinger adds roughly 6 % of a core for rendering the screenshots, independent of the capture size. A
capture takes about 8 ms. The bridge process runs 18 threads and about 60 MB PSS, most of which is the Android
runtime itself.

Alternatives tried and rejected:
- **Display-synced capture** (Choreographer): more CPU for no visible gain at normal smoothing (removed in v2.0).
- **A mirror virtual display**: cheaper for the bridge, but the compositor renders it inside its frame loop and
  dropped display frames.
- **Copying the screenshot into a Bitmap** (v1.x): the GPU readback ran on a HWUI render thread with its own GL
  context and was about half of the bridge's CPU time.

## Tests

`python -m unittest discover -s tests -v` checks tvled's rules without any hardware. GitHub Actions runs the tests
and builds the Magisk module on every push.
