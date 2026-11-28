# Ambilight for Android TV apps, with Alexa and Home Assistant control

[![CI](https://github.com/Wornie/androidtv-hyperhdr-bridge/actions/workflows/ci.yml/badge.svg)](https://github.com/Wornie/androidtv-hyperhdr-bridge/actions/workflows/ci.yml)

**Make the LED strip behind your TV glow with whatever is on screen, including YouTube and other apps playing on the
TV itself, not just HDMI sources. Control it by voice with Alexa (no skill or cloud account) and, optionally, from
Home Assistant or anything else that speaks MQTT.**

Works with [HyperHDR](https://github.com/awawa-dev/HyperHDR) (the open-source Ambilight / Hyperion-style
software), a rooted Android TV or Google TV, and any LED strip HyperHDR supports (WLED, Hyperk, Adalight, ...).

## The problem

The usual DIY Ambilight setup captures an **HDMI signal**: a splitter sends a copy of your media player or games
console to a USB capture card, and HyperHDR turns that into LED colours. That works great until you watch
something **on the TV's own apps**. YouTube, Jellyfin, Plex and the home screen never go through HDMI, so the
lights either go dark or keep showing the last HDMI picture.

A few other annoyances come with it:
- the lights keep running, or show odd colours, when the TV is in standby
- the HDMI box keeps driving the lights even when the TV is showing something else
- there is no simple way to say "Alexa, make the TV lights red" without cloud skills and accounts

## What this does

- **Lights from TV apps**: a small background service on the TV sends a tiny 96x54 picture of the screen to
  HyperHDR, 30 times a second, without slowing playback (tested: zero dropped frames).
- **Follows what you're actually watching**: TV app, HDMI input, another input, or standby, and switches
  automatically. HDMI sources still use your existing capture card.
- **Off when the TV is off**, with no stray colours.
- **Alexa control, fully local**: Echo devices find two lights, `tvled` and `ambilight`, the same way they find
  Philips Hue bulbs.
- **Home Assistant (optional)**: the same two lights plus TV state, the app in front and TV on/off appear
  automatically via MQTT discovery, with instant updates. Through Home Assistant you also reach Google Home,
  Matter and the rest.
- **Small core, optional extras**: the lighting logic needs only Python. Alexa and MQTT are separate modules you
  switch on or off; if one of them (or your broker, or Home Assistant) is down, the ambilight keeps working.

## How it fits together

```mermaid
flowchart LR
    APPS["Android TV apps<br/>(YouTube, Jellyfin, Plex...)"]
    HDMI["HDMI source<br/>(media player, console...)"]
    ALEXA["Alexa"]
    HA["Home Assistant / MQTT<br/>(optional)"]
    BRIDGE["<b>TV bridge</b> (on the TV)<br/>sends a tiny picture of the screen<br/>and says whether the TV is on"]
    TVLED["<b>tvled</b> (on the HyperHDR host)<br/>decides what the strip shows:<br/>off, a chosen colour, or the TV picture"]
    HYPER["<b>HyperHDR</b><br/>turns pictures into LED colours"]
    LEDS["LED strip"]

    APPS --> BRIDGE
    BRIDGE -- "screen picture" --> HYPER
    HDMI -- "splitter + capture card" --> HYPER
    BRIDGE -- "TV on / off, which input" --> TVLED
    ALEXA -- "on / off, colour, brightness" --> TVLED
    HA -. "on / off, colour, brightness" .-> TVLED
    TVLED -. "TV state, app, lights" .-> HA
    TVLED -- "picks: TV picture, colour, or off" --> HYPER
    HYPER --> LEDS
```

**Who wins:** a colour (from Alexa, Home Assistant or the local API) beats the TV picture, which beats "off".
When the TV turns on or off, these overrides are cleared and the strip goes back to following the TV (or switches
off).

## Use cases

- You watch YouTube, Jellyfin or Plex in the TV's own apps, but also have a media player (Kodi, Apple TV, a
  streaming stick) or a console on HDMI, and want ambilight for both.
- You want the bias lighting to switch itself off with the TV.
- You want "Alexa, set the TV lights to warm white" for when the TV is off, and "Alexa, dim the ambilight" while
  watching.
- You already run HyperHDR for an HDMI source and want to extend it to the TV's own apps.

## What you need

| Part | Requirement |
|---|---|
| **TV** | Android TV / Google TV 10 to 16, 32- or 64-bit, **rooted with Magisk**. Developed and tested on a Toshiba (Vestel) Android TV 14; other versions follow the Android sources but are untested so far (reports welcome). Other brands may need one setting changed |
| **HyperHDR host** | An always-on Linux machine running HyperHDR and Python 3, e.g. a Raspberry Pi or mini PC (it can also be your media player, as on the development setup: LibreELEC) |
| **LEDs** | Any strip and controller HyperHDR supports. WLED or Hyperk controllers additionally get Alexa brightness control during ambilight |
| **For HDMI sources** (optional) | An HDMI splitter and a USB capture card, the usual HyperHDR setup |
| **For voice** (optional) | One or more Amazon Echo devices on the same network |
| **For Home Assistant** (optional) | An MQTT broker (e.g. Mosquitto) and Home Assistant's MQTT integration |

## Saying it to Alexa

After installing, say **"Alexa, discover devices"**. Then:

| Say | What happens |
|---|---|
| "Alexa, set tvled to blue" | the strip turns blue (until you turn it off, or the TV turns on/off) |
| "Alexa, turn tvled off" | back to following the TV |
| "Alexa, set ambilight to 30%" | ambilight continues, dimmer |
| "Alexa, turn ambilight off / on" | stop / resume following the TV |
| "Alexa, turn tvled on" with the TV off | the last colour you picked |

Put `tvled` in an Alexa group (e.g. "living room lights") and the group's "on" won't interrupt the ambilight, while
a colour command still takes over.

## Quick start

1. **HyperHDR host**: copy `libreelec/tvled.py`, `libreelec/modules/` and the service file and start it ([details](docs/install.md#1-hyperhdr-host-tvled-the-arbiter--alexa)).
2. **HyperHDR**: enable the flatbuffers server ([details](docs/install.md#2-hyperhdr)).
3. **TV**: build or download the Magisk module and install it ([details](docs/install.md#3-tv-the-bridge-magisk-module)).
4. Say "Alexa, discover devices". For Home Assistant, enable the `mqtt` module
   ([details](docs/install.md#home-assistant--mqtt-optional)).

Full guide: [docs/install.md](docs/install.md). Architecture, rules and measurements:
[docs/how-it-works.md](docs/how-it-works.md).

## Limitations

- Needs **root** on the TV (it uses Android's internal screen-capture API).
- **DRM-protected video** (e.g. Netflix) captures as black, as with any screenshot.
- HDMI inputs can't be captured on the TV itself, which is why HDMI sources use a capture card.
- Tested on one TV model (Android TV 14, MStar/MediaTek). Android 10-13 and 15-16 use the matching internal
  screenshot API for each version but have not been tried on real hardware yet. The HDMI-input detection is set for
  MediaTek TVs by default and is configurable for others.
- The Alexa side, like any Hue bridge, has no password: anything on your home network can control the lights.

## Credits

Works alongside media players such as Kodi, Jellyfin, Plex and Emby. Built on [HyperHDR](https://github.com/awawa-dev/HyperHDR) and [Hyperk](https://github.com/awawa-dev/Hyperk) by
awawa-dev. Alexa support uses the Philips Hue emulation approach popularised by Espalexa and WLED.

## Licence

MIT, see [LICENSE](LICENSE).
