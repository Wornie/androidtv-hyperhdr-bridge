#!/usr/bin/env python3
"""
tvled - LED arbiter for the TV bias lighting (runs on the LibreELEC box, replaces hyperhdr-tv-watchdog).

Single authority over the strip:
  * HyperHDR (ambilight: Kodi capture card or the TV bridge's frames) via componentstate (runtime only;
    this script NEVER writes HyperHDR's configuration)
  * a WLED-style controller's own state (POST /json/state: on/off, brightness) - Hyperk or WLED; its on/bri
    also apply on top of a live HyperHDR stream. Optional (LED_API="none" for any other HyperHDR device).
  * Amazon Echo control with no skill: emulates a Philips Hue bridge (SSDP + HTTP on port 80) with two lights:
      tvled     - static colour: on/off, colour, brightness (last colour persisted, default Hyperk orange)
      ambilight - following the TV: on/off, brightness

Strip shows: tvled colour if tvled is on > ambilight if the TV is on and ambilight is on > off.
On every TV power change: tvled -> off, ambilight -> on at default brightness (Alexa settings last until then).
TV state comes from the TV bridge (POST /tvstate every ~3 s). No report for TV_STALE s = TV off (fail-safe).
"""
import colorsys, json, math, os, socket, struct, threading, time, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# ------------------------------------------------------------------------------------------ config
# Defaults; override any of them in /storage/.config/tvled/config.json (same keys, lower case), e.g.
#   {"name": "tvled", "ambi_name": "ambilight", "led_api": "wled", "led_host": "hyperk.local"}
CONFIG_FILE = "/storage/.config/tvled/config.json"
NAME = "tvled"                      # Alexa device: static colour
AMBI_NAME = "ambilight"             # Alexa device: follow the TV
HTTP_PORT = 80                      # Echo Hue discovery requires port 80
LED_API = "wled"                    # "wled": controller has a WLED-style /json/state (Hyperk, WLED) -> ambilight
                                    #         brightness + hard off; "none": any other HyperHDR LED device
LED_HOST = "hyperk.local"           # WLED-API controller (resolved once over IPv4 and cached)
HYPERHDR_JSON = "http://127.0.0.1:8090/json-rpc"
STATE_FILE = "/storage/.config/tvled/state.json"
LOG_FILE = "/run/tvled.log"
TV_STALE = 15                       # seconds without a bridge report -> TV off
DEFAULT_COLOUR = [167, 80, 0]       # warm orange (perceptual RGB); first "tvled on" before any colour is set
DEFAULT_BRI = 124                   # default strip brightness (0-255), e.g. HyperHDR's brightnessMaxLevel
PENDING_ON_S = 10
COLOUR_PRIO = 20                    # HyperHDR priority for Alexa colours (above TV bridge 150 and USB capture 240)
HYPERHDR_GAMMA = 1.5                # HyperHDR's configured gamma; Alexa colours get the rest of a 2.2 total
TARGET_GAMMA = 2.2
TV_IP = None                        # only accept /tvstate from this address; None = pin the first reporter per run
STARTUP_GRACE = 5                   # seconds after start before "no report yet" counts as TV off
LED_POLL = 30                       # seconds between reads of the controller's state (also re-read after changes)


def load_config():
    try:
        with open(CONFIG_FILE) as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        return
    for k, v in cfg.items():
        if k.upper() in globals() and not k.startswith("_"):
            globals()[k.upper()] = v


load_config()

lock = threading.RLock()


def log(msg):
    line = time.strftime("%m-%d %H:%M:%S ") + msg + "\n"
    try:
        if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > 512 * 1024:
            os.replace(LOG_FILE, LOG_FILE + ".1")
        with open(LOG_FILE, "a") as f:
            f.write(line)
    except OSError:
        pass


# ------------------------------------------------------------------------------------------- state
class S:
    tv_state = "SCREEN_OFF"        # last report: ANDROID / KODI / OTHER_INPUT / SCREEN_OFF
    tv_app = ""                    # foreground app package from the same report (bridge 2.0+)
    tv_seen = 0.0
    tv_on = False
    colour_on = False              # tvled device on (static colour)
    ambi_on = True                 # ambilight device on (follow the TV)
    ambi_bri = None                # Alexa brightness for ambilight (None = default)
    tv_ip = None                   # pinned TV reporter (see TV_IP)
    pending_on_until = 0.0         # tvled reports "on" until then after a plain "on" during ambilight
    colour = list(DEFAULT_COLOUR)  # current/last Alexa colour, perceptual RGB (persisted)
    colour_white = False           # colour came from a white temperature (no extra gamma: HyperHDR RGBW mixes it)
    bri = DEFAULT_BRI              # brightness for COLOUR mode (persisted)
    hue_state = {"hue": 0, "sat": 254, "xy": [0.5, 0.4], "ct": 366, "colormode": "xy"}


def load_persisted():
    try:
        with open(STATE_FILE) as f:
            d = json.load(f)
        S.colour = d.get("colour", S.colour)
        S.bri = d.get("bri", S.bri)
        S.hue_state.update(d.get("hue_state", {}))
        S.colour_white = d.get("colour_white", S.hue_state.get("colormode") == "ct")
        if d.get("v", 1) < 2 and not S.colour_white:      # v1 stored gamma-2.2 LED values -> perceptual
            S.colour = [int(round(255 * (c / 255.0) ** (1 / TARGET_GAMMA))) for c in S.colour]
    except (OSError, ValueError):
        pass


def save_persisted():
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"v": 2, "colour": S.colour, "colour_white": S.colour_white, "bri": S.bri,
                   "hue_state": S.hue_state}, f)
    os.replace(tmp, STATE_FILE)


def mode():
    """What the strip shows: COLOUR (tvled) > AMBI (TV on + ambilight on) > OFF."""
    if S.colour_on:
        return "COLOUR"
    return "AMBI" if (S.tv_on and S.ambi_on) else "OFF"


def tv_transition(now_on):
    """TV power edge: Alexa settings reset (tvled off, ambilight on at default brightness)."""
    S.tv_on = now_on
    S.colour_on, S.ambi_on, S.ambi_bri = False, True, None
    log("TV %s -> %s (Alexa settings reset)" % ("ON" if now_on else "OFF", mode()))


STARTED = time.time()


def tick_tv():
    with lock:
        if in_startup_grace():
            return                       # just started: wait for the bridge's first report before deciding
        fresh = time.time() - S.tv_seen < TV_STALE
        on = fresh and S.tv_state in ("ANDROID", "KODI", "OTHER_INPUT")
        if on != S.tv_on:
            tv_transition(on)


# ------------------------------------------------------------------------------------- Alexa input
def alexa(cmd):
    """tvled (light 1): static colour on/off, colour, brightness."""
    with lock:
        log("alexa tvled %s (tv %s, %s)" % (json.dumps(cmd), "on" if S.tv_on else "off", mode()))
        colour_set = any(k in cmd for k in ("xy", "hue", "sat", "ct"))
        if (cmd.get("on") is True and not colour_set and "bri" not in cmd
                and mode() == "AMBI"):
            # plain "on" (e.g. "turn comfy lights on" for a group containing tvled) must not interrupt
            # ambilight; a colour or brightness command still takes over
            # Echos send "on" first and only send the colour once the light reports on, so report "on" for a
            # short window without changing anything; a colour/brightness arriving within it takes over.
            S.pending_on_until = time.time() + PENDING_ON_S
            log("  plain 'on' while ambilight is following the TV: not applied (pending %ds for a colour)" % PENDING_ON_S)
            return
        S.pending_on_until = 0.0
        if cmd.get("on") is False:
            S.colour_on = False
        else:
            if colour_set:
                S.colour = colour_from_hue(cmd)
                S.colour_white = "ct" in cmd and not any(k in cmd for k in ("xy", "hue", "sat"))
                for k in ("xy", "hue", "sat", "ct"):
                    if k in cmd: S.hue_state[k] = cmd[k]
                S.hue_state["colormode"] = "ct" if "ct" in cmd else ("xy" if "xy" in cmd else "hs")
            if "bri" in cmd:
                S.bri = max(1, min(255, int(round(cmd["bri"] * 255 / 254))))
            if colour_set or "bri" in cmd or cmd.get("on") is True:
                S.colour_on = True
            if colour_set or "bri" in cmd:
                save_persisted()
        log("  -> %s (colour %s bri %s)" % (mode(), S.colour, S.bri))
    reconcile()


def output_colour():
    """Colour sent to HyperHDR. Alexa colours are perceptual and the LEDs are linear (without correction orange
    looks yellow); HyperHDR already applies its own gamma, so add the remainder of a 2.2 total. White
    temperatures go as-is: they are physical values and HyperHDR's RGBW mixing renders them on the white LEDs."""
    if S.colour_white:
        return list(S.colour)
    g = TARGET_GAMMA / HYPERHDR_GAMMA
    return [int(round(255 * (c / 255.0) ** g)) for c in S.colour]


def colour_from_hue(cmd):
    if "ct" in cmd and not any(k in cmd for k in ("xy", "hue", "sat")):
        return kelvin_rgb(1e6 / max(153, min(500, cmd["ct"])))
    if "xy" in cmd:
        return xy_rgb(*cmd["xy"])
    h = cmd.get("hue", S.hue_state["hue"]) / 65535.0
    s = cmd.get("sat", S.hue_state["sat"]) / 254.0
    return [int(round(c * 255)) for c in colorsys.hsv_to_rgb(h, s, 1.0)]


def xy_rgb(x, y):
    """CIE xy -> sRGB at full brightness (Philips Hue formula)."""
    y = max(y, 1e-4); Y = 1.0; X = (Y / y) * x; Z = (Y / y) * (1 - x - y)
    r = X * 1.656492 - Y * 0.354851 - Z * 0.255038
    g = -X * 0.707196 + Y * 1.655397 + Z * 0.036152
    b = X * 0.051713 - Y * 0.121364 + Z * 1.011530
    def gam(v): return 12.92 * v if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055
    r, g, b = (max(0.0, gam(v)) for v in (r, g, b))
    m = max(r, g, b, 1e-6)
    return [int(round(v / m * 255)) for v in (r, g, b)]


def kelvin_rgb(k):
    """Colour temperature -> RGB (Tanner Helland approximation)."""
    t = k / 100.0
    r = 255 if t <= 66 else 329.698727446 * ((t - 60) ** -0.1332047592)
    g = 99.4708025861 * math.log(t) - 161.1195681661 if t <= 66 else 288.1221695283 * ((t - 60) ** -0.0755148492)
    b = 255 if t >= 66 else (0 if t <= 19 else 138.5177312231 * math.log(t - 10) - 305.0447927307)
    return [int(max(0, min(255, v))) for v in (r, g, b)]


# --------------------------------------------------------------------------------- outputs (reconcile)
def http_json(url, body=None, timeout=4):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode() or "null")


def hyperhdr_components():
    info = http_json(HYPERHDR_JSON, {"command": "serverinfo"})["info"]
    return {c["name"]: c["enabled"] for c in info.get("components", [])}


def hyperhdr_set(name, on):
    http_json(HYPERHDR_JSON, {"command": "componentstate", "componentstate": {"component": name, "state": on}})
    log("  HyperHDR %s -> %s" % (name, on))


_hyperk_ip = [None]


def hyperk_url(path):
    if _hyperk_ip[0] is None:
        _hyperk_ip[0] = socket.getaddrinfo(LED_HOST, 80, socket.AF_INET, socket.SOCK_STREAM)[0][4][0]
        log("hyperk resolved to %s" % _hyperk_ip[0])
    return "http://%s%s" % (_hyperk_ip[0], path)


def hyperk_state():
    try:
        s = http_json(hyperk_url("/json"))["state"]
    except Exception:
        _hyperk_ip[0] = None                      # re-resolve next time (IP may have changed)
        raise
    return {"on": s["on"], "bri": s["bri"], "col": s["seg"][0]["col"][0][:3]}


def hyperk_set(body):
    try:
        http_json(hyperk_url("/json/state"), body)
    except Exception:
        _hyperk_ip[0] = None
        raise
    log("  hyperk %s" % json.dumps(body))


def desired():
    """(HyperHDR components, Hyperk on/bri, HyperHDR priority colour or None)."""
    with lock:
        tv_kodi = S.tv_on and S.tv_state == "KODI"
        m = mode()
        if m == "AMBI":
            return ({"LEDDEVICE": True, "VIDEOGRABBER": tv_kodi},
                    {"on": True, "bri": S.ambi_bri or DEFAULT_BRI}, None)
        if m == "COLOUR":
            # the colour goes THROUGH HyperHDR at top priority: the LED output never switches off, so
            # ambilight <-> colour cross-fades via HyperHDR smoothing instead of blanking (flicker)
            # the TV picture sources keep running underneath (hidden by priority) so clearing the colour
            # reveals a live picture immediately instead of a blank while they restart
            return ({"LEDDEVICE": True, "VIDEOGRABBER": tv_kodi}, {"on": True, "bri": S.bri}, output_colour())
        return ({"LEDDEVICE": False, "VIDEOGRABBER": False}, {"on": False}, None)


def hyperhdr_info():
    return http_json(HYPERHDR_JSON, {"command": "serverinfo"})["info"]


def _reconcile_once():
    """Compare desired vs actual and send only what differs. Desired state is re-read right before each
    write, so a slow HyperHDR/Hyperk reply can never make us act on a mode that has since changed."""
    try:
        info = hyperhdr_info()
        comps_now = {c["name"]: c["enabled"] for c in info.get("components", [])}
        prio = [p for p in info.get("priorities", []) if p.get("priority") == COLOUR_PRIO]
        colour_now = prio[0].get("value", {}).get("RGB") if prio else None

        def do_colour():
            want = desired()[2]
            if want is not None and colour_now != want:
                http_json(HYPERHDR_JSON, {"command": "color", "color": want, "priority": COLOUR_PRIO, "origin": "tvled"})
                log("  HyperHDR colour %s @%d" % (want, COLOUR_PRIO))
            elif want is None and prio:
                http_json(HYPERHDR_JSON, {"command": "clear", "priority": COLOUR_PRIO})
                log("  HyperHDR colour cleared")

        def do_components():
            comps = desired()[0]
            order = ("VIDEOGRABBER", "LEDDEVICE") if comps["LEDDEVICE"] else ("LEDDEVICE", "VIDEOGRABBER")
            for name in order:
                want = desired()[0][name]
                if comps_now.get(name) is not None and comps_now[name] != want:
                    hyperhdr_set(name, want)
                    _led_cache["t"] = 0           # HyperHDR's driver changes the controller's on/bri itself

        # colour first when the output stays/goes on (no gap); output off first when switching off
        if desired()[0]["LEDDEVICE"]:
            do_colour(); do_components()
        else:
            do_components(); do_colour()
    except Exception as e:
        log("HyperHDR unreachable: %s" % e)
    if LED_API != "wled":
        return                                    # generic HyperHDR device: no controller-level on/brightness
    try:
        now = time.time()
        if _led_cache["state"] is None or now - _led_cache["t"] > LED_POLL:
            if _led_cache["t"] == 0:
                time.sleep(0.3)                  # let HyperHDR's own controller writes land first
            _led_cache["state"], _led_cache["t"] = hyperk_state(), time.time()
        cur = _led_cache["state"]
        hk = desired()[1]
        diff = {}
        if cur["on"] != hk["on"]: diff["on"] = hk["on"]
        if "bri" in hk and cur["bri"] != hk["bri"]: diff["bri"] = hk["bri"]
        if diff and desired()[1] == hk:
            hyperk_set(diff)
            cur.update(diff)
    except Exception as e:
        _led_cache["state"] = None
        log("Hyperk unreachable: %s" % e)


_led_cache = {"state": None, "t": 0.0}       # controller state, read every LED_POLL s or after changes
_rec_lock = threading.Lock()
_rec_dirty = threading.Event()


def reconcile():
    """Single-flight: only one pass runs at a time; requests made meanwhile trigger one more pass
    (Alexa commands and the 2 s loop used to overlap and send duplicate writes)."""
    _rec_dirty.set()
    while _rec_dirty.is_set():
        if not _rec_lock.acquire(blocking=False):
            return                       # the running pass will see the flag and go again
        try:
            while _rec_dirty.is_set():
                _rec_dirty.clear()
                _reconcile_once()
        finally:
            _rec_lock.release()          # loop re-checks: a request that arrived during release is not lost


def in_startup_grace():
    return S.tv_seen == 0 and time.time() - STARTED < STARTUP_GRACE


def control_loop():
    while True:
        tick_tv()
        if not in_startup_grace():       # don't touch outputs until we know the TV's state (no restart blackout)
            reconcile()
        time.sleep(2)


# ------------------------------------------------------------------------------- Hue bridge emulation
def mac_hex():
    for iface in ("br0", "eth0", "wlan0"):
        try:
            with open("/sys/class/net/%s/address" % iface) as f:
                return f.read().strip().replace(":", "").upper()
        except OSError:
            pass
    return "001788ABCDEF"


MAC = mac_hex()
USERNAME = ("tvled" + MAC + "0" * 40)[:40].replace("tvled", "TvLed")   # 40 alphanumeric chars, like real Hue
UNIQUEID = ":".join(MAC[i:i + 2] for i in range(0, 12, 2)) + ":00:11-0b"


def iface_ip(name):
    import fcntl
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        return socket.inet_ntoa(fcntl.ioctl(s.fileno(), 0x8915, struct.pack("256s", name[:15].encode()))[20:24])
    except OSError:
        return None
    finally:
        s.close()


def local_ip_for(peer):
    ip = iface_ip("br0")          # prefer the wired bridge (the box also has Wi-Fi on the same subnet)
    if ip:
        return ip
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((peer, 1900)); return s.getsockname()[0]
    finally:
        s.close()


def light_json():
    with lock:
        on = S.colour_on or time.time() < S.pending_on_until
        bri = S.bri
        st = dict(S.hue_state)
    hue_bri = max(1, min(254, int(round(bri * 254 / 255))))
    return {"state": {"on": on, "bri": hue_bri, "hue": st["hue"], "sat": st["sat"], "effect": "none",
                      "xy": st["xy"], "ct": st["ct"], "alert": "none", "colormode": st["colormode"],
                      "mode": "homeautomation", "reachable": True},
            "type": "Extended color light", "name": NAME, "modelid": "LCT015", "manufacturername": "Philips",
            "productname": "Hue color lamp", "uniqueid": UNIQUEID, "swversion": "1.65.11_hB3217DF4"}


UNIQUEID2 = UNIQUEID.replace(":00:11-0b", ":00:12-0b")


def ambi_light_json():
    with lock:
        on = S.ambi_on and S.tv_on and not S.colour_on
        bri = S.ambi_bri or DEFAULT_BRI
    return {"state": {"on": on, "bri": max(1, min(254, int(round(bri * 254 / 255)))), "alert": "none",
                      "mode": "homeautomation", "reachable": True},
            "type": "Dimmable light", "name": AMBI_NAME, "modelid": "LWB010", "manufacturername": "Philips",
            "productname": "Hue white lamp", "uniqueid": UNIQUEID2, "swversion": "1.46.13_r26312"}


def ambi_cmd(cmd):
    """ambilight (light 2): on/off and brightness of following the TV. Turning it on also turns tvled's
    colour off, so the strip goes back to the TV picture."""
    with lock:
        log("alexa ambilight %s (tv %s, %s)" % (json.dumps(cmd), "on" if S.tv_on else "off", mode()))
        if cmd.get("on") is False:
            S.ambi_on = False
        elif cmd.get("on") is True or "bri" in cmd:
            S.ambi_on = True
            S.colour_on = False
            if not S.tv_on:
                log("  TV is off: ambilight will apply when it turns on")
        if "bri" in cmd:
            S.ambi_bri = max(1, min(255, int(round(cmd["bri"] * 255 / 254))))
        log("  -> %s (ambi_bri %s)" % (mode(), S.ambi_bri))
    reconcile()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    close_connection = True

    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="application/json"):
        data = body.encode() if isinstance(body, str) else body
        if self.command != "GET" and self.path != "/tvstate" and not self.path.rstrip("/") == "/api":
            log("http %s %s %s -> %d %s" % (self.client_address[0], self.command, self.path, code, data[:300].decode(errors="replace").replace(chr(10), " ")))
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        self.wfile.write(data)

    _body_raw = b""

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        self._body_raw = raw
        try:
            return json.loads(raw.decode() or "{}")
        except ValueError:
            return {}

    def do_GET(self):
        p = self.path.rstrip("/")
        if p == "/description.xml":
            ip = self.server.server_address[0] if self.server.server_address[0] != "0.0.0.0" else local_ip_for(self.client_address[0])
            return self.send(200, DESCRIPTION.format(ip=ip, mac=MAC), "text/xml")
        parts = p.split("/")
        if len(parts) >= 3 and parts[1] == "api":
            if p.endswith("/lights"):
                return self.send(200, json.dumps({"1": light_json(), "2": ambi_light_json()}))
            if p.endswith("/lights/1"):
                return self.send(200, json.dumps(light_json()))
            if p.endswith("/lights/2"):
                return self.send(200, json.dumps(ambi_light_json()))
            if "/lights/" in p:
                return self.send(200, '[{"error":{"type":3}}]')
            return self.send(200, json.dumps({"lights": {"1": light_json(), "2": ambi_light_json()}}))
        if p == "/tvled":
            with lock:
                return self.send(200, json.dumps({"tv_on": S.tv_on, "tv_state": S.tv_state, "tv_app": S.tv_app, "mode": mode(),
                                                  "tvled_on": S.colour_on, "colour": S.colour, "bri": S.bri,
                                                  "ambilight_on": S.ambi_on, "ambi_bri": S.ambi_bri}))
        self.send(404, "not found", "text/plain")

    def do_POST(self):
        p = self.path.rstrip("/")
        if p == "/api":
            self.body()
        if p == "/tvstate":                       # from the TV bridge
            ip = self.client_address[0].replace("::ffff:", "")
            with lock:
                if TV_IP is None and S.tv_ip and S.tv_ip != ip and time.time() - S.tv_seen > 4 * TV_STALE:
                    S.tv_ip = None               # pinned TV silent for a minute: it may have a new address
                allowed = TV_IP or S.tv_ip or ip
                if S.tv_ip is None and TV_IP is None:
                    S.tv_ip = ip
                    log("TV reporter pinned to %s for this run" % ip)
            if ip != allowed:
                log("rejected /tvstate from %s (expected %s)" % (ip, allowed))
                return self.send(403, '{"ok":false}')
            b = self.body()
            st = b.get("state", "")
            with lock:
                S.tv_state, S.tv_seen = st, time.time()
                S.tv_app = str(b.get("app", ""))[:200]
            tick_tv()
            with lock:
                stream = S.tv_on and mode() != "OFF"    # keep streaming under an Alexa colour (no gap on clear)
            return self.send(200, json.dumps({"ok": True, "stream": stream}))
        if p == "/api":                           # Echo pairing
            log("echo pairing from %s" % self.client_address[0])
            return self.send(200, json.dumps([{"success": {"username": USERNAME}}]))
        self.send(404, "not found", "text/plain")

    def do_PUT(self):
        p = self.path.rstrip("/")
        for lid, fn in (("1", alexa), ("2", ambi_cmd)):
            if p.endswith("/lights/%s/state" % lid):
                cmd = self.body()
                threading.Thread(target=fn, args=(cmd,), daemon=True).start()
                res = [{"success": {"/lights/%s/state/%s" % (lid, k): v}} for k, v in cmd.items()]
                return self.send(200, json.dumps(res))
        self.send(404, "not found", "text/plain")


DESCRIPTION = """<?xml version="1.0" ?>
<root xmlns="urn:schemas-upnp-org:device-1-0">
<specVersion><major>1</major><minor>0</minor></specVersion>
<URLBase>http://{ip}:80/</URLBase>
<device>
<deviceType>urn:schemas-upnp-org:device:Basic:1</deviceType>
<friendlyName>tvled ({ip})</friendlyName>
<manufacturer>Royal Philips Electronics</manufacturer>
<manufacturerURL>http://www.philips.com</manufacturerURL>
<modelDescription>Philips hue Personal Wireless Lighting</modelDescription>
<modelName>Philips hue bridge 2012</modelName>
<modelNumber>929000226503</modelNumber>
<modelURL>http://www.meethue.com</modelURL>
<serialNumber>{mac}</serialNumber>
<UDN>uuid:2f402f80-da50-11e1-9b23-{mac}</UDN>
<presentationURL>index.html</presentationURL>
</device>
</root>"""


def ssdp_loop():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if hasattr(socket, "SO_REUSEPORT"):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    sock.bind(("", 1900))
    sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                    struct.pack("4s4s", socket.inet_aton("239.255.255.250"), socket.inet_aton("0.0.0.0")))
    seen = set()
    while True:
        data, addr = sock.recvfrom(2048)
        msg = data.decode(errors="ignore").lower()
        if "m-search" not in msg or not any(t in msg for t in ("upnp:rootdevice", "ssdp:all", "asic:1")):
            continue
        ip = local_ip_for(addr[0])
        resp = ("HTTP/1.1 200 OK\r\nEXT:\r\nCACHE-CONTROL: max-age=100\r\n"
                "LOCATION: http://%s:80/description.xml\r\n"
                "SERVER: FreeRTOS/6.0.5, UPnP/1.0, IpBridge/1.17.0\r\n"
                "hue-bridgeid: %s\r\nST: urn:schemas-upnp-org:device:basic:1\r\n"
                "USN: uuid:2f402f80-da50-11e1-9b23-%s::upnp:rootdevice\r\n\r\n" % (ip, MAC, MAC))
        out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            out.sendto(resp.encode(), addr)
        finally:
            out.close()
        if addr[0] not in seen:
            seen.add(addr[0]); log("ssdp: answered M-SEARCH from %s (first time)" % addr[0])


def main():
    load_persisted()
    log("tvled starting (bridge id %s, persisted colour %s bri %s)" % (MAC, S.colour, S.bri))
    for fn in (control_loop, ssdp_loop):
        threading.Thread(target=fn, daemon=True).start()
    ThreadingHTTPServer(("", HTTP_PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
