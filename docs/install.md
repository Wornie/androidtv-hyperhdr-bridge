# Installation guide

Three parts: the **arbiter** (tvled), normally on the machine running HyperHDR (it can run elsewhere, see
`arbiter_host` and `hyperhdr_json`), a few **HyperHDR** settings, and the
**bridge** on the TV. Paths below are from the development setup (LibreELEC, where `/storage` is the writable
area); on any other Linux machine use any folder and adjust the paths in `tvled.service`.

## 1. HyperHDR host: tvled (the arbiter + Alexa)

Needs Python 3 and a free port 80 (Echo devices only look for Hue bridges on port 80).

```sh
mkdir -p /storage/.config/tvled
cp -r libreelec/tvled.py libreelec/modules /storage/.config/tvled/
cp libreelec/tvled.service /storage/.config/system.d/
systemctl daemon-reload && systemctl enable --now tvled
```

Check it:
- is it running? `curl http://BOX_IP/state` (replace `BOX_IP` with the box's address)
- live log: `tail -f /run/tvled.log`

Then say **"Alexa, discover devices"**. Two lights should appear: `tvled` and `ambilight`.

### Optional settings
Create `/storage/.config/tvled/config.json` with any of these (shown with their defaults):

```json
{
  "modules": {"hue": {"name": "tvled", "ambi_name": "ambilight"}},
  "led_api": "wled",
  "led_host": "hyperk.local",
  "default_colour": [167, 80, 0],
  "default_bri": 124,
  "colour_prio": 20,
  "hyperhdr_gamma": 1.5,
  "tv_ip": null
}
```

| Key | Meaning |
|---|---|
| `modules` | Integrations to load and their settings. Default `{"hue": {}}`. Add `"mqtt": {...}` for Home Assistant (below); remove `hue` if you don't use Alexa |
| `modules.hue.name`, `.ambi_name` | Names Alexa uses for the two lights (default `tvled`, `ambilight`) |
| `led_api` | `"wled"` if your LED controller has a WLED-style API (WLED, Hyperk): enables ambilight brightness and a hard off. `"none"` for any other HyperHDR device |
| `led_host` | Address of that controller |
| `hyperhdr_json` | HyperHDR's JSON-RPC URL (default `http://127.0.0.1:8090/json-rpc`); change it if tvled runs on another machine |
| `default_colour` | Colour for "tvled on" before you have ever picked one |
| `default_bri` | Normal strip brightness, 0-255 |
| `colour_prio` | HyperHDR priority for tvled colours (must beat the TV's 150 and the capture card's 240) |
| `hyperhdr_gamma` | Your HyperHDR gamma, so tvled colours look right (orange stays orange) |
| `tv_ip` | Only accept TV reports from this address. If unset, the first TV that reports after each start is trusted |

### Home Assistant / MQTT (optional)
Needs an MQTT broker (e.g. Mosquitto) and Home Assistant's MQTT integration. Add to `config.json`:

```json
"modules": {"hue": {}, "mqtt": {"host": "127.0.0.1", "username": "tvled", "password_file": "/path/to/tvled.pw"}}
```

A minimal Mosquitto setup for a broker on the same machine: `listener 1883 127.0.0.1`, `allow_anonymous false`
and a `password_file` with one user for tvled and one for Home Assistant (`mosquitto_passwd`). Then add Home
Assistant's MQTT integration with its user.

A "tvled" device appears in Home Assistant with the lights **TV LED** and **Ambilight**, and sensors for the TV
state, the app in front, the LED mode and TV on/off. If tvled stops, the entities turn "unavailable" straight away (MQTT last will).

Other `mqtt` settings: `port` (1883), `password` (instead of `password_file`), `prefix` (`tvled`),
`discovery_prefix` (`homeassistant`; empty = no discovery), `entity_ids` (pick Home Assistant entity ids, e.g.
`{"tvled": "light.tv_led"}`). Google Home, Matter and others can then be reached through Home Assistant.

**If you use LibreELEC:** services must use `WantedBy=default.target` (LibreELEC boots `kodi.target`), and must not
start `After=service.hyperhdr.service` (that unit is `After=graphical.target`, which makes a boot ordering cycle).
The provided unit already follows both rules.

## 2. HyperHDR

- Enable the **Flatbuffers server** (port 19400). This is how the TV sends its picture.
- If your LED controller is WLED or Hyperk, turn off the LED device's **restore original state** option.
  Otherwise HyperHDR pushes the controller's old saved state back whenever its output switches off.
- Change settings in the web UI (or with `tools/set_hyperhdr_setting.py`, see below). Do **not** script changes
  through HyperHDR 22's JSON `config setconfig` call with a partial config: it replaces the whole configuration.
  HyperHDR keeps running from memory, then boots with factory defaults.

## 3. TV: the bridge (Magisk module)

Needs a rooted Android TV / Google TV 10 to 16 (32- or 64-bit) with Magisk, and ADB over the network enabled.

### Build
You need a JDK (11+), Python 3, and Google's d8 compiler, shipped as `r8.jar`
([Google Maven: com.android.tools:r8](https://dl.google.com/android/maven2/com/android/tools/r8/8.5.35/r8-8.5.35.jar)):

```sh
cd android-bridge
R8_JAR=/path/to/r8.jar ./build.sh        # -> build/hyperhdr-bridge-<version>.zip
```

The module also contains a tiny native library (`module/lib/<abi>/libhbnative.so` for armeabi-v7a, arm64-v8a, x86
and x86_64, prebuilt and committed) that reads screenshots straight from the GPU buffer. To rebuild it you only need
a clang that can target Android, e.g. `zig cc` (`pip install ziglang`): `CC="zig cc" ./native/build.sh`. No NDK or
device libraries are needed. Without the library the bridge still works, using a slower Bitmap copy.

Every push also builds the module on GitHub Actions; you can download the zip from the latest
[CI run](https://github.com/Wornie/androidtv-hyperhdr-bridge/actions/workflows/ci.yml) (artifact
`hyperhdr-bridge-module`).

### Install
- Windows: `.\android-bridge\install-to-tv.ps1 -Tv TV_IP:5555`
  (installs, makes it live immediately, and restarts the bridge), or
- copy the zip to the TV and install it in the Magisk app, then reboot.

### Configure (optional)
`/data/adb/hyperhdr-bridge/config.properties` on the TV. Changes apply within a second. The defaults
(`module/config.default.properties`) suit most setups; useful ones:

| Key | Default | Meaning |
|---|---|---|
| `host` | `auto` | HyperHDR address; `auto` finds it on your network |
| `fps` | `30` | Captures per second while the picture changes (5 when static), max 60 |
| `width` / `height` | `96` / `54` | Capture size. Aim for at least as many edge pixels (2w + 2h) as you have LEDs |
| `media_hdmi_port` | `1` | The TV's HDMI input whose source your capture card also sees (any device). Formerly `kodi_hdmi_port`, which is still read |
| `tv_input_packages` | `com.mediatek.wwtv.tvcenter` | The TV app that shows HDMI inputs (differs per TV brand) |
| `capture_home` | `true` | Also light up from the launcher / home screen |
| `arbiter_host` | *(empty)* | Where tvled runs, if not on the HyperHDR machine. tvled then needs `hyperhdr_json` pointing at HyperHDR |

Status: `/dev/hyperhdr-bridge/status.txt` on the TV (kept in RAM, as is the log), or the module's **Action**
button in the Magisk app.

## Tools

- `tools/set_hyperhdr_setting.py <type> <key> <json>`: change one HyperHDR setting safely while HyperHDR is
  stopped (backs up the database, verifies only that one value changed). Example:
  `python3 set_hyperhdr_setting.py device restoreOriginalState false`
- `tools/smoothing_profile.py --label <name>`: measures how fast your LEDs follow changes and how much flicker
  gets through, for HyperHDR's current smoothing setting. Read-only, but it flashes the strip while running.
