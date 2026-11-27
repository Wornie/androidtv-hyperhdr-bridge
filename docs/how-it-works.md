# How it works

```mermaid
flowchart LR
    subgraph TV["Android TV (rooted, Magisk)"]
        B["android-bridge<br/>64x36 screen capture"]
    end
    subgraph BOX["HyperHDR host (any always-on Linux machine)"]
        H["HyperHDR"]
        T["tvled arbiter<br/>+ Hue emulation"]
        U["USB capture card<br/>(HDMI source)"]
    end
    E["Amazon Echo"]
    L["LED controller + strip"]

    B -- "frames, priority 150" --> H
    B -- "TV state every 2 s" --> T
    T -. "stream on/off" .-> B
    U -- "priority 240" --> H
    E -- "Hue v1: tvled, ambilight" --> T
    T -- "LED output on/off, Alexa colour" --> H
    T -. "brightness, on/off (WLED API, optional)" .-> L
    H -- "any HyperHDR LED device" --> L
```

## The bridge (on the TV)

- Asks Android's compositor (SurfaceFlinger) for a **64x36 screenshot**, scaled down on the GPU, 30 times a second
  while the picture changes and 5 times a second when it is static. Unchanged frames are not sent.
- Streams the frames to HyperHDR's flatbuffers server at **priority 150**, above the HDMI capture card (240).
- Works out what is on screen: an Android app, the HDMI input, another input, or screen off. Android tells it when
  the app in front changes (no polling); the active HDMI port comes from HDMI-CEC.
- Reports that state to tvled every 2 seconds.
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

Every time the TV turns on or off, Alexa settings reset (tvled off, ambilight on). The TV/HDMI sources keep
running underneath an Alexa colour, so going back to ambilight is instant.

"TV off" means no report from the bridge for 15 seconds. A half-asleep Android TV can still answer pings, so
network reachability is deliberately not used.

**Alexa without a skill:** tvled emulates a Philips Hue bridge (v1 API, SSDP discovery, HTTP on port 80), the same
local method WLED uses. Like any Hue bridge it has no authentication, so anything on your LAN can control the
lights. TV-state reports are accepted only from the TV.

## Performance

Measured on the development TV (Toshiba, MStar/MediaTek M7632, Android TV 14) with SmartTube playing:

| Capture rate | Display frames dropped | Extra CPU (of one core) |
|---|---|---|
| 15 fps | 0 | ~17 % |
| 25 fps | 0 | ~22 % |
| 30 fps (default) | 0 | ~29 % |

Two alternatives were tried and rejected:
- **Display-synced capture** (`vsync_sync`): more CPU for no visible gain at normal smoothing.
- **A mirror virtual display**: cheaper for the bridge, but the compositor renders it inside its frame loop and
  dropped display frames.

## Tests

`python -m unittest discover -s tests -v` checks tvled's rules without any hardware. GitHub Actions runs the tests
and builds the Magisk module on every push.
