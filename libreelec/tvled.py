#!/usr/bin/env python3
"""
tvled - LED arbiter for TV bias lighting (runs next to HyperHDR). Python standard library only.

Core (always on, no dependencies):
  * TV state from the TV bridge (POST /tvstate every ~2 s and on change). No report for TV_STALE s = TV off.
  * Rules: tvled colour (if on) > ambilight (TV on and ambilight on) > off.
    On every TV power change: tvled -> off, ambilight -> on at default brightness.
  * Outputs: HyperHDR components / priority colour over its JSON-RPC API (runtime only; this script NEVER
    writes HyperHDR's configuration), plus a WLED-style controller's on/brightness (optional, LED_API).
  * Local HTTP API: GET /state, POST /command  {"target": "tvled"|"ambilight", "on": bool, "rgb": [r,g,b],
    "ct": mireds, "bri": 0-255}

Optional integrations live in modules/ and are enabled in config.json ("modules": {"hue": {}, "mqtt": {...}}).
They only use the core API below; if one fails or its service is down, the core keeps running.
  hue  - Philips Hue bridge emulation: Amazon Echo control with no skill or cloud (on by default)
  mqtt - Home Assistant MQTT discovery (and anything else that speaks MQTT), with availability via last will
"""
import colorsys, importlib, json, math, os, socket, sys, threading, time, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))

# ------------------------------------------------------------------------------------------ config
# Defaults; override any of them in config.json (same keys, lower case), e.g.
#   {"led_api": "wled", "led_host": "hyperk.local", "modules": {"hue": {}, "mqtt": {"host": "127.0.0.1"}}}
CONFIG_FILE = os.environ.get("TVLED_CONFIG", "/storage/.config/tvled/config.json")
HTTP_PORT = 80                      # the TV bridge reports here (and the hue module needs port 80)
LED_API = "wled"                    # "wled": controller has a WLED-style /json/state (Hyperk, WLED) -> ambilight
                                    #         brightness + hard off; "none": any other HyperHDR LED device
LED_HOST = "hyperk.local"           # WLED-API controller (resolved once over IPv4 and cached)
HYPERHDR_JSON = "http://127.0.0.1:8090/json-rpc"
STATE_FILE = "/storage/.config/tvled/state.json"
LOG_FILE = "/run/tvled.log"
TV_STALE = 6                        # seconds without a bridge report -> TV off (3 missed 2 s reports)
DEFAULT_COLOUR = [167, 80, 0]       # warm orange (perceptual RGB); first "tvled on" before any colour is set
DEFAULT_BRI = 124                   # default strip brightness (0-255), e.g. HyperHDR's brightnessMaxLevel
COLOUR_PRIO = 20                    # HyperHDR priority for tvled colours (above TV bridge 150 and USB capture 240)
HYPERHDR_GAMMA = 1.5                # HyperHDR's configured gamma; tvled colours get the rest of a 2.2 total
TARGET_GAMMA = 2.2
TV_IP = None                        # only accept /tvstate from this address; None = pin the first reporter per run
STARTUP_GRACE = 5                   # seconds after start before "no report yet" counts as TV off
LED_POLL = 30                       # seconds between reads of the controller's state (also re-read after changes)
MODULES = {"hue": {}}               # integrations to load, with their settings ({} = defaults)

TV_ON_STATES = ("ANDROID", "HDMI_MEDIA", "OTHER_INPUT")   # bridge states that mean the TV is on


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
    tv_state = "SCREEN_OFF"        # last report: ANDROID / HDMI_MEDIA / OTHER_INPUT / SCREEN_OFF
    tv_app = ""                    # foreground app package from the same report
    tv_seen = 0.0
    tv_on = False
    colour_on = False              # tvled on (static colour)
    ambi_on = True                 # ambilight on (follow the TV)
    ambi_bri = None                # ambilight brightness (None = default)
    tv_ip = None                   # pinned TV reporter (see TV_IP)
    colour = list(DEFAULT_COLOUR)  # current/last colour, perceptual RGB (persisted)
    colour_white = False           # colour is a white temperature (no extra gamma: HyperHDR RGBW mixes it)
    bri = DEFAULT_BRI              # brightness for COLOUR mode (persisted)
    extra = {}                     # module data persisted with the state (e.g. the hue module's last Hue values)


def load_persisted():
    try:
        with open(STATE_FILE) as f:
            d = json.load(f)
        S.colour = d.get("colour", S.colour)
        S.bri = d.get("bri", S.bri)
        S.extra = d.get("extra", {})
        if "hue_state" in d:                                  # v2 kept the Hue values at top level
            S.extra.setdefault("hue", {})["state"] = d["hue_state"]
        S.colour_white = d.get("colour_white", False)
        if d.get("v", 1) < 2 and not S.colour_white:      # v1 stored gamma-2.2 LED values -> perceptual
            S.colour = [int(round(255 * (c / 255.0) ** (1 / TARGET_GAMMA))) for c in S.colour]
    except (OSError, ValueError):
        pass


def save_persisted():
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"v": 3, "colour": S.colour, "colour_white": S.colour_white, "bri": S.bri, "extra": S.extra}, f)
    os.replace(tmp, STATE_FILE)


def mode():
    """What the strip shows: COLOUR (tvled) > AMBI (TV on + ambilight on) > OFF."""
    if S.colour_on:
        return "COLOUR"
    return "AMBI" if (S.tv_on and S.ambi_on) else "OFF"


def state():
    """Snapshot of everything integrations may show."""
    with lock:
        return {"tv_on": S.tv_on, "tv_state": S.tv_state if S.tv_on else "OFF", "tv_app": S.tv_app if S.tv_on else "",
                "mode": mode(), "tvled_on": S.colour_on, "colour": list(S.colour), "colour_white": S.colour_white,
                "bri": S.bri, "ambilight_on": S.ambi_on and S.tv_on and not S.colour_on,
                "ambilight_enabled": S.ambi_on, "ambi_bri": S.ambi_bri or DEFAULT_BRI}


def tv_transition(now_on):
    """TV power edge: integration settings reset (tvled off, ambilight on at default brightness)."""
    S.tv_on = now_on
    S.colour_on, S.ambi_on, S.ambi_bri = False, True, None
    log("TV %s -> %s (settings reset)" % ("ON" if now_on else "OFF", mode()))


STARTED = time.time()


def tick_tv():
    with lock:
        if in_startup_grace():
            return                       # just started: wait for the bridge's first report before deciding
        fresh = time.time() - S.tv_seen < TV_STALE
        on = fresh and S.tv_state in TV_ON_STATES
        if on != S.tv_on:
            tv_transition(on)
            changed()


def in_startup_grace():
    return S.tv_seen == 0 and time.time() - STARTED < STARTUP_GRACE


# ------------------------------------------------------------------------------------- commands
def set_tvled(on=None, rgb=None, ct=None, bri=None, source="api"):
    """tvled = static colour. rgb: perceptual [r,g,b]; ct: white temperature in mireds; bri: 0-255.
    A colour or brightness also turns it on."""
    with lock:
        if rgb is not None:
            S.colour, S.colour_white = [max(0, min(255, int(c))) for c in rgb[:3]], False
        elif ct is not None:
            S.colour, S.colour_white = kelvin_rgb(1e6 / max(153, min(500, ct))), True
        if bri is not None:
            S.bri = max(1, min(255, int(bri)))
        if on is False:
            S.colour_on = False
        elif on is True or rgb is not None or ct is not None or bri is not None:
            S.colour_on = True
        if rgb is not None or ct is not None or bri is not None:
            save_persisted()
        log("%s tvled on=%s rgb=%s ct=%s bri=%s -> %s" % (source, on, rgb, ct, bri, mode()))
    changed()
    reconcile()


def set_ambilight(on=None, bri=None, source="api"):
    """ambilight = follow the TV. Turning it on (or setting brightness) also turns tvled's colour off."""
    with lock:
        if on is False:
            S.ambi_on = False
        elif on is True or bri is not None:
            S.ambi_on, S.colour_on = True, False
        if bri is not None:
            S.ambi_bri = max(1, min(255, int(bri)))
        log("%s ambilight on=%s bri=%s -> %s%s" % (source, on, bri, mode(), "" if S.tv_on else " (applies when the TV is on)"))
    changed()
    reconcile()


def command(c, source="api"):
    """Generic command dict (local API / modules): {"target", "on", "rgb", "ct", "bri"}."""
    if c.get("target") == "ambilight":
        set_ambilight(c.get("on"), c.get("bri"), source)
    else:
        set_tvled(c.get("on"), c.get("rgb"), c.get("ct"), c.get("bri"), source)


# ------------------------------------------------------------------------------------- colour helpers
def output_colour():
    """Colour sent to HyperHDR. Colours are perceptual and the LEDs are linear (without correction orange
    looks yellow); HyperHDR already applies its own gamma, so add the remainder of a 2.2 total. White
    temperatures go as-is: they are physical values and HyperHDR's RGBW mixing renders them on the white LEDs."""
    if S.colour_white:
        return list(S.colour)
    g = TARGET_GAMMA / HYPERHDR_GAMMA
    return [int(round(255 * (c / 255.0) ** g)) for c in S.colour]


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


def hs_rgb(h, s):
    """Hue 0-360, saturation 0-1 -> RGB at full brightness."""
    return [int(round(c * 255)) for c in colorsys.hsv_to_rgb((h % 360) / 360.0, max(0.0, min(1.0, s)), 1.0)]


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


def hyperhdr_set(name, on):
    http_json(HYPERHDR_JSON, {"command": "componentstate", "componentstate": {"component": name, "state": on}})
    log("  HyperHDR %s -> %s" % (name, on))


_led_ip = [None]


def led_url(path):
    if _led_ip[0] is None:
        _led_ip[0] = socket.getaddrinfo(LED_HOST, 80, socket.AF_INET, socket.SOCK_STREAM)[0][4][0]
        log("LED controller resolved to %s" % _led_ip[0])
    return "http://%s%s" % (_led_ip[0], path)


def led_state():
    try:
        s = http_json(led_url("/json"))["state"]
    except Exception:
        _led_ip[0] = None                         # re-resolve next time (IP may have changed)
        raise
    return {"on": s["on"], "bri": s["bri"]}


def led_set(body):
    try:
        http_json(led_url("/json/state"), body)
    except Exception:
        _led_ip[0] = None
        raise
    log("  LED controller %s" % json.dumps(body))


def desired():
    """(HyperHDR components, controller on/bri, HyperHDR priority colour or None)."""
    with lock:
        grabber = S.tv_on and S.tv_state == "HDMI_MEDIA"
        m = mode()
        if m == "AMBI":
            return ({"LEDDEVICE": True, "VIDEOGRABBER": grabber},
                    {"on": True, "bri": S.ambi_bri or DEFAULT_BRI}, None)
        if m == "COLOUR":
            # the colour goes THROUGH HyperHDR at top priority: the LED output never switches off, so
            # ambilight <-> colour cross-fades via HyperHDR smoothing instead of blanking (flicker)
            # the TV picture sources keep running underneath (hidden by priority) so clearing the colour
            # reveals a live picture immediately instead of a blank while they restart
            return ({"LEDDEVICE": True, "VIDEOGRABBER": grabber}, {"on": True, "bri": S.bri}, output_colour())
        return ({"LEDDEVICE": False, "VIDEOGRABBER": False}, {"on": False}, None)


def _reconcile_once():
    """Compare desired vs actual and send only what differs. Desired state is re-read right before each
    write, so a slow HyperHDR/controller reply can never make us act on a mode that has since changed."""
    try:
        info = http_json(HYPERHDR_JSON, {"command": "serverinfo"})["info"]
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
            _led_cache["state"], _led_cache["t"] = led_state(), time.time()
        cur = _led_cache["state"]
        want = desired()[1]
        diff = {}
        if cur["on"] != want["on"]: diff["on"] = want["on"]
        if "bri" in want and cur["bri"] != want["bri"]: diff["bri"] = want["bri"]
        if diff and desired()[1] == want:
            led_set(diff)
            cur.update(diff)
    except Exception as e:
        _led_cache["state"] = None
        log("LED controller unreachable: %s" % e)


_led_cache = {"state": None, "t": 0.0}       # controller state, read every LED_POLL s or after changes
_rec_lock = threading.Lock()
_rec_dirty = threading.Event()


def reconcile():
    """Single-flight: only one pass runs at a time; requests made meanwhile trigger one more pass."""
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


def control_loop():
    while True:
        tick_tv()
        if not in_startup_grace():       # don't touch outputs until we know the TV's state (no restart blackout)
            reconcile()
        time.sleep(2)


# ------------------------------------------------------------------------------------- modules
_listeners = []                          # module callbacks: fn(state_dict) after any change
_routes = {}                             # (method, path or prefix ending in "*") -> fn(handler) -> True if handled
_modules = {}


def on_change(fn):
    _listeners.append(fn)


def add_route(method, path, fn):
    _routes[(method, path)] = fn


def changed():
    """Notify modules of a state change. Each runs in its own thread so a slow or broken module never blocks
    the core."""
    st = state()
    for fn in list(_listeners):
        threading.Thread(target=_safe, args=(fn, st), daemon=True).start()


def _safe(fn, *a):
    try:
        fn(*a)
    except Exception as e:
        log("module error in %s: %s" % (getattr(fn, "__qualname__", fn), e))


def load_modules():
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    core = sys.modules[__name__]
    for name, cfg in (MODULES or {}).items():
        if cfg is False or (isinstance(cfg, dict) and cfg.get("enabled") is False):
            continue
        try:
            mod = importlib.import_module("modules." + name)
            _modules[name] = mod.start(core, cfg if isinstance(cfg, dict) else {})
            log("module %s started" % name)
        except Exception as e:
            log("module %s failed to start: %s (core continues)" % (name, e))


# ------------------------------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    close_connection = True

    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="application/json"):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        self.wfile.write(data)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        try:
            return json.loads(raw.decode() or "{}")
        except ValueError:
            return {}

    def route(self):
        p = self.path.split("?")[0].rstrip("/") or "/"
        fn = _routes.get((self.command, p))
        if fn is None:
            for (m, r), f in _routes.items():
                if m == self.command and r.endswith("*") and p.startswith(r[:-1]):
                    fn = f; break
        try:
            if fn and fn(self):
                return
        except Exception as e:
            log("route %s %s: %s" % (self.command, p, e))
            return self.send(500, '{"error":"internal"}')
        self.send(404, "not found", "text/plain")

    do_GET = do_POST = do_PUT = route


def _get_state(h):
    h.send(200, json.dumps(state()))
    return True


def _post_command(h):
    c = h.body()
    if not isinstance(c, dict):
        h.send(400, '{"error":"expected a JSON object"}'); return True
    command(c, "api")
    h.send(200, json.dumps(state()))
    return True


def _post_tvstate(h):
    """From the TV bridge: {"state": ..., "app": ...}. Reply tells it whether to stream its picture."""
    ip = h.client_address[0].replace("::ffff:", "")
    with lock:
        if TV_IP is None and S.tv_ip and S.tv_ip != ip and time.time() - S.tv_seen > 10 * TV_STALE:
            S.tv_ip = None                   # pinned TV silent for a minute: it may have a new address
        allowed = TV_IP or S.tv_ip or ip
        if S.tv_ip is None and TV_IP is None:
            S.tv_ip = ip
            log("TV reporter pinned to %s for this run" % ip)
    if ip != allowed:
        log("rejected /tvstate from %s (expected %s)" % (ip, allowed))
        h.send(403, '{"ok":false}'); return True
    b = h.body()
    with lock:
        old = (S.tv_state, S.tv_app)
        S.tv_state, S.tv_seen = str(b.get("state", "")), time.time()
        S.tv_app = str(b.get("app", ""))[:200]
        news = (S.tv_state, S.tv_app) != old
    tick_tv()
    if news:
        changed()
    with lock:
        stream = S.tv_on and mode() != "OFF"    # keep streaming under a colour (no gap on clear)
    h.send(200, json.dumps({"ok": True, "stream": stream}))
    return True


add_route("GET", "/state", _get_state)
add_route("GET", "/tvled", _get_state)          # pre-3.0 name
add_route("POST", "/command", _post_command)
add_route("POST", "/tvstate", _post_tvstate)


def main():
    load_persisted()
    log("tvled starting (colour %s bri %s, modules %s)" % (S.colour, S.bri, ", ".join(MODULES or {}) or "none"))
    load_modules()
    threading.Thread(target=control_loop, daemon=True).start()
    ThreadingHTTPServer(("", HTTP_PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
