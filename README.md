# androidtv-hyperhdr-bridge

[![CI](https://github.com/Wornie/androidtv-hyperhdr-bridge/actions/workflows/ci.yml/badge.svg)](https://github.com/Wornie/androidtv-hyperhdr-bridge/actions/workflows/ci.yml)

Ambilight-style bias lighting for a **rooted Android TV** and a **LibreELEC/Kodi box**, driven by
[HyperHDR](https://github.com/awawa-dev/HyperHDR), with local **Amazon Alexa** control (no skill, no cloud).

- **Android apps** (SmartTube, the launcher, ...) drive the LEDs from a tiny, GPU-scaled capture of the TV's own
  screen, streamed to HyperHDR. DRM-protected video (secure layers) captures as black.
- **HDMI sources** (e.g. Kodi) drive the LEDs from HyperHDR's usual USB capture card.
- The strip **follows what is actually on screen**: Android app, HDMI input, another input, or standby.
- **Alexa** sees two lights: `tvled` (a static colour) and `ambilight` (follow the TV, with brightness), via an
  emulated Philips Hue bridge on your LAN. Echo devices find them with "Alexa, discover devices".

```mermaid
flowchart LR
    subgraph TV["Android TV (rooted, Magisk)"]
        B["android-bridge<br/>64x36 screen capture"]
    end
    subgraph BOX["LibreELEC box"]
        H["HyperHDR"]
        T["tvled arbiter<br/>+ Hue emulation"]
        U["USB capture card<br/>(HDMI / Kodi)"]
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

## How the strip decides what to show (tvled)

| Situation | Strip |
|---|---|
| TV off / standby | off |
| TV off, "Alexa, turn tvled on" | last tvled colour (until the TV turns on) |
| TV on | ambilight: TV capture in Android apps, USB capture on the HDMI input |
| "Alexa, set tvled to red" (TV on) | red, until "tvled off", "ambilight on" or the TV turns off |
| "Alexa, set ambilight to 30%" | ambilight continues at 30 % (WLED-style controllers) |
| "Alexa, turn ambilight off" | off until "ambilight on" or a TV power change |
| plain "tvled on" while ambilight runs (e.g. a group "comfy lights on") | ignored, so group commands don't interrupt ambilight; a colour still takes over |

Priority: **tvled on** > **TV on and ambilight on** > **off**. Every TV power change resets Alexa settings
(tvled off, ambilight on). Colour changes cross-fade through HyperHDR smoothing: the LED output never switches off
between ambilight and a colour, and the TV/HDMI sources keep running under a colour so clearing it is instant.

The TV state comes only from the bridge's reports. No report for 15 s counts as "TV off" (fail-safe): a
half-asleep Android TV can still answer pings, so reachability is not used.

## Requirements

- **TV**: Android TV 14 with root (Magisk). Uses Android 14 internal APIs (`IWindowManager.captureDisplay`,
  `IActivityTaskManager`, `IPowerManager`, `IHdmiControlService`). Developed on a Toshiba (Vestel, MStar/MediaTek
  M7632) TV; the HDMI-input app defaults to `com.mediatek.wwtv.tvcenter` (configurable).
- **Box**: LibreELEC (or any Linux) running HyperHDR with its flatbuffers server enabled, Python 3, free port 80.
- **LEDs**: any device HyperHDR supports. Ambilight brightness via Alexa and a hard "off" additionally use a
  WLED-style JSON API (`POST /json/state`), e.g. [Hyperk](https://github.com/awawa-dev/Hyperk) or WLED.
  For other devices set `"led_api": "none"`.
- **HDMI sources** (optional): a USB HDMI capture card on HyperHDR fed from an HDMI splitter.

## Install

### 1. Box: tvled
```sh
mkdir -p /storage/.config/tvled
cp libreelec/tvled.py /storage/.config/tvled/
cp libreelec/tvled.service /storage/.config/system.d/
systemctl daemon-reload && systemctl enable --now tvled
```
Optional `/storage/.config/tvled/config.json` (any subset):
```json
{"name": "tvled", "ambi_name": "ambilight", "led_api": "wled", "led_host": "hyperk.local",
 "default_colour": [167, 80, 0], "default_bri": 124, "colour_prio": 20, "hyperhdr_gamma": 1.5,
 "tv_ip": "192.168.1.60"}
```
`tv_ip` restricts TV-state reports to the TV; without it, the first reporter after each start is pinned.
Like any Hue bridge, the Alexa side has no authentication: anything on your LAN can control the lights.
Then:
- check it is running: `curl http://BOX_IP/tvled` (replace `BOX_IP` with the box's address)
- watch the log: `tail -f /run/tvled.log`
- say "Alexa, discover devices"

On LibreELEC, units must be `WantedBy=default.target` (it boots `kodi.target`) and must not order themselves
after `service.hyperhdr.service` (that unit is `After=graphical.target`, which creates a boot ordering cycle).

### 2. HyperHDR
- Flatbuffers server enabled (port 19400).
- For WLED-style controllers (Hyperk/WLED), set the LED device's **restoreOriginalState** to off; otherwise
  HyperHDR pushes the controller's old saved state back whenever its output switches off.
- Do **not** script config changes through the JSON `config setconfig` API with a partial config: in HyperHDR 22
  that replaces the whole configuration (it keeps running from memory, then boots with factory defaults).
  Use the web UI, or `tools/set_hyperhdr_setting.py` (offline, single key, verified, with backup).

### 3. TV: android-bridge (Magisk module)
Build (JDK, Python 3, and `r8.jar` from Google Maven `com.android.tools:r8`, used as d8):
```sh
cd android-bridge && R8_JAR=/path/to/r8.jar ./build.sh      # -> build/hyperhdr-bridge-<version>.zip
```
Install over ADB (Windows PowerShell): `.\install-to-tv.ps1 -Tv <tv-ip>:5555`, or flash the zip in the Magisk app.
The script also copies the files into the live module folder (Magisk otherwise activates updates at reboot).

Config: `/data/adb/hyperhdr-bridge/config.properties` (defaults in `module/config.default.properties`, re-read
automatically). Status and log are kept in RAM (`/dev/hyperhdr-bridge/status.txt`, `bridge.log`) so nothing is
written to flash periodically. HyperHDR is found automatically (`host=auto`: cached address, then a /24 scan for port 19400
confirmed via JSON-RPC). Magisk app -> module **Action**: rediscover + status.

## Performance (measured on the development TV, SmartTube playing)

| Capture | SurfaceFlinger missed frames | Extra CPU (one core) |
|---|---|---|
| 15 fps | 0 | ~17 % |
| 25 fps | 0 | ~22 % |
| 30 fps (default) | 0 | ~29 % |

Captures are 64x36, GPU-downscaled by SurfaceFlinger; unchanged frames are skipped (5 fps when static). The
bridge is told about app switches by Android (no polling of the front app), and runs at the lowest CPU priority (`nice 19`, capture thread at Android's lowest thread priority), so
playback and the UI always get the CPU first. Display-synced capture (`vsync_sync`) and a mirror virtual display were evaluated: the
first cost more for no visible gain, the second dropped display frames (it composes inside the frame loop).
HDMI inputs are on a hardware video plane and cannot be captured, hence the USB capture card for HDMI sources.

## Tests
`python -m unittest discover -s tests -v` covers the tvled rules (no network needed). GitHub Actions runs the
tests and builds the Magisk module on every push (artifact: `hyperhdr-bridge-module`).

## Tools
- `tools/set_hyperhdr_setting.py <type> <key> <json>`: change one HyperHDR setting offline, safely.
- `tools/smoothing_profile.py --label <name>`: measure HyperHDR's LED latency and flicker for the current
  smoothing setting (read-only; flashes the strip).

## Credits
[HyperHDR](https://github.com/awawa-dev/HyperHDR) and [Hyperk](https://github.com/awawa-dev/Hyperk) by awawa-dev.
Hue v1 emulation modelled on the approach used by Espalexa/WLED.

## Licence
MIT, see [LICENSE](LICENSE).
