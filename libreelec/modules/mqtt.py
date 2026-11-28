"""
mqtt - publishes tvled to an MQTT broker with Home Assistant discovery, so tvled appears in HA (and in anything
else that speaks MQTT: openHAB, Node-RED, Homey, ioBroker, ...) with pushed updates.

Entities (one "tvled" device): lights "TV LED" (colour) and "Ambilight" (brightness); sensors TV state, TV app,
LED mode; binary sensor TV on. All are marked unavailable when tvled stops: the broker publishes our last will
("offline") if the connection drops without a goodbye.

Topics (prefix = "tvled"):
  tvled/availability        online / offline (retained, offline = last will)
  tvled/state               core state JSON (retained)
  tvled/tvled/state, /set   JSON-schema light (HA "json" schema)
  tvled/ambilight/state, /set

Settings ("modules": {"mqtt": {...}}): host (127.0.0.1), port (1883), username, password or password_file,
prefix ("tvled"),
discovery_prefix ("homeassistant", "" = no discovery), entity_ids ({key: "domain.object_id"} to pick HA entity
ids; keys: tvled, ambilight, tv_state, tv_app, mode, tv_on).

A minimal MQTT 3.1.1 client is built in (QoS 0, standard library only).
"""
import json, socket, struct, threading, time

ENTITY_IDS = {"tvled": "light.tv_led", "ambilight": "light.ambilight", "tv_state": "sensor.tv_state",
              "tv_app": "sensor.tv_foreground_app", "mode": "sensor.tv_led_mode", "tv_on": "binary_sensor.tv_on"}


# ---------------------------------------------------------------------------------------- MQTT wire format
def _str(s):
    b = s.encode() if isinstance(s, str) else s
    return struct.pack("!H", len(b)) + b


def _packet(ptype, body):
    n, rl = len(body), b""
    while True:
        d, n = n % 128, n // 128
        rl += bytes([d | (0x80 if n else 0)])
        if not n:
            break
    return bytes([ptype]) + rl + body


class Client:
    def __init__(self, host, port, client_id, username=None, password=None, will=None, keepalive=60):
        self.host, self.port, self.client_id = host, port, client_id
        self.username, self.password, self.will, self.keepalive = username, password, will, keepalive
        self.sock = None
        self.wlock = threading.Lock()
        self.pid = 0

    def connect(self):
        s = socket.create_connection((self.host, self.port), timeout=10)
        flags, payload = 0x02, _str(self.client_id)              # clean session
        if self.will:
            topic, msg, retain = self.will
            flags |= 0x04 | (0x20 if retain else 0)
            payload += _str(topic) + _str(msg)
        if self.username:
            flags |= 0x80; payload += _str(self.username)
            if self.password is not None:
                flags |= 0x40; payload += _str(self.password)
        s.sendall(_packet(0x10, _str("MQTT") + bytes([4, flags]) + struct.pack("!H", self.keepalive) + payload))
        self.sock = s
        ptype, body = self.read()
        if ptype != 0x20 or len(body) < 2 or body[1] != 0:
            raise ConnectionError("broker refused connection (code %s)" % (body[1] if len(body) > 1 else "?"))
        s.settimeout(self.keepalive / 2)

    def _recv(self, n):
        b = b""
        while len(b) < n:
            chunk = self.sock.recv(n - len(b))
            if not chunk:
                raise ConnectionError("broker closed the connection")
            b += chunk
        return b

    def read(self):
        """Next packet as (type byte & 0xF0 | flags, body)."""
        head = self._recv(1)[0]
        mult, n = 1, 0
        while True:
            d = self._recv(1)[0]
            n += (d & 0x7F) * mult
            if not d & 0x80:
                break
            mult *= 128
        return head, self._recv(n) if n else b""

    def send(self, pkt):
        with self.wlock:
            self.sock.sendall(pkt)

    def publish(self, topic, payload, retain=False):
        p = payload.encode() if isinstance(payload, str) else payload
        self.send(_packet(0x30 | (1 if retain else 0), _str(topic) + p))

    def subscribe(self, topic):
        self.pid = self.pid % 65535 + 1
        self.send(_packet(0x82, struct.pack("!H", self.pid) + _str(topic) + b"\x00"))

    def ping(self):
        self.send(b"\xc0\x00")

    def disconnect(self):
        try:
            self.send(b"\xe0\x00")
        except Exception:
            pass
        try:
            self.sock.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------------------- the module
class Mqtt:
    def __init__(self, core, cfg):
        self.c = core
        self.host, self.port = cfg.get("host", "127.0.0.1"), int(cfg.get("port", 1883))
        self.user, self.pw = cfg.get("username"), cfg.get("password")
        if cfg.get("password_file"):                  # keep the secret out of config.json
            with open(cfg["password_file"]) as f:
                self.pw = f.read().strip()
        self.prefix = cfg.get("prefix", "tvled").rstrip("/")
        self.disc = cfg.get("discovery_prefix", "homeassistant")
        self.ids = dict(ENTITY_IDS, **cfg.get("entity_ids", {}))
        self.client = None
        self.connected = threading.Event()
        core.on_change(self.publish_state)
        threading.Thread(target=self.loop, daemon=True).start()

    def t(self, *parts):
        return "/".join((self.prefix,) + parts)

    # ------------------------------------------------------------------ connection
    def loop(self):
        backoff = 5
        while True:
            try:
                self.client = Client(self.host, self.port, "tvled-" + self.prefix, self.user, self.pw,
                                     will=(self.t("availability"), "offline", True))
                self.client.connect()
                self.client.subscribe(self.t("+", "set"))
                self.discovery()
                self.client.publish(self.t("availability"), "online", retain=True)
                self.connected.set()
                self.publish_state(self.c.state())
                self.c.log("mqtt: connected to %s:%d" % (self.host, self.port))
                backoff = 5
                self.read_loop()
            except Exception as e:
                self.c.log("mqtt: %s (retry in %ds)" % (e, backoff))
            self.connected.clear()
            if self.client:
                self.client.disconnect()
            time.sleep(backoff)
            backoff = min(60, backoff * 2)

    def read_loop(self):
        last_tx = time.time()
        while True:
            try:
                ptype, body = self.client.read()
            except socket.timeout:
                self.client.ping()               # idle half a keepalive: keep the session (and last will) armed
                last_tx = time.time()
                continue
            if ptype & 0xF0 == 0x30:
                tl = struct.unpack("!H", body[:2])[0]
                topic = body[2:2 + tl].decode(errors="replace")
                off = 2 + tl + (2 if (ptype >> 1) & 3 else 0)
                threading.Thread(target=self.c._safe, args=(self.on_command, topic, body[off:]), daemon=True).start()
            if time.time() - last_tx > self.client.keepalive / 2:
                self.client.ping(); last_tx = time.time()

    # ------------------------------------------------------------------ HA side -> core
    def on_command(self, topic, payload):
        try:
            m = json.loads(payload.decode() or "{}")
        except ValueError:
            m = {"state": payload.decode(errors="replace").strip()}
        target = topic.split("/")[-2]
        on = {"ON": True, "OFF": False}.get(str(m.get("state", "")).upper())
        if target == "ambilight":
            self.c.set_ambilight(on=on, bri=m.get("brightness"), source="mqtt")
        elif target == "tvled":
            col = m.get("color") or {}
            rgb = [col.get("r", 0), col.get("g", 0), col.get("b", 0)] if col else None
            self.c.set_tvled(on=on, rgb=rgb, ct=m.get("color_temp"), bri=m.get("brightness"), source="mqtt")

    # ------------------------------------------------------------------ core -> broker
    def publish_state(self, st):
        if not self.connected.is_set():
            return
        cl = self.client
        cl.publish(self.t("state"), json.dumps(st), retain=True)
        tv = {"state": "ON" if st["tvled_on"] else "OFF", "brightness": st["bri"], "color_mode": "rgb",
              "color": dict(zip("rgb", st["colour"]))}
        cl.publish(self.t("tvled", "state"), json.dumps(tv), retain=True)
        amb = {"state": "ON" if st["ambilight_on"] else "OFF", "brightness": st["ambi_bri"], "color_mode": "brightness"}
        cl.publish(self.t("ambilight", "state"), json.dumps(amb), retain=True)

    def discovery(self):
        if not self.disc:
            return
        dev = {"identifiers": ["tvled-" + self.prefix], "name": "tvled", "manufacturer": "androidtv-hyperhdr-bridge",
               "model": "tvled LED arbiter"}
        common = {"availability_topic": self.t("availability"), "device": dev}

        def ent(component, key, name, extra):
            cfg = dict(common, name=name, unique_id="tvled_%s_%s" % (self.prefix, key), **extra)
            if self.ids.get(key):
                cfg["default_entity_id"] = self.ids[key]
            self.client.publish("%s/%s/tvled_%s/%s/config" % (self.disc, component, self.prefix, key),
                                json.dumps(cfg), retain=True)

        ent("light", "tvled", "TV LED", {"schema": "json", "command_topic": self.t("tvled", "set"),
            "state_topic": self.t("tvled", "state"), "brightness": True,
            "supported_color_modes": ["rgb", "color_temp"], "min_mireds": 153, "max_mireds": 500,
            "icon": "mdi:led-strip-variant"})
        ent("light", "ambilight", "Ambilight", {"schema": "json", "command_topic": self.t("ambilight", "set"),
            "state_topic": self.t("ambilight", "state"), "brightness": True,
            "supported_color_modes": ["brightness"], "icon": "mdi:television-ambient-light"})
        st = self.t("state")
        ent("sensor", "tv_state", "TV state", {"state_topic": st, "value_template": "{{ value_json.tv_state }}",
            "icon": "mdi:television"})
        ent("sensor", "tv_app", "TV foreground app", {"state_topic": st,
            "value_template": "{{ value_json.tv_app or 'none' }}", "icon": "mdi:application-outline"})
        ent("sensor", "mode", "TV LED mode", {"state_topic": st, "value_template": "{{ value_json.mode }}",
            "icon": "mdi:led-strip-variant"})
        ent("binary_sensor", "tv_on", "TV on", {"state_topic": st, "device_class": "power",
            "value_template": "{{ 'ON' if value_json.tv_on else 'OFF' }}"})


def start(core, cfg):
    return Mqtt(core, cfg)
