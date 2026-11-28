"""
hue - Philips Hue bridge emulation (v1 API, SSDP discovery, HTTP on the core's port 80), so Amazon Echo devices
control tvled locally with no skill or cloud. Two lights:
  tvled     (light 1) - static colour: on/off, colour, brightness
  ambilight (light 2) - follow the TV: on/off, brightness

Settings ("modules": {"hue": {...}}): name, ambi_name, iface (interface whose address is advertised, default br0
then the route to the Echo). Like any Hue bridge it has no authentication: anything on the LAN can use it.
"""
import colorsys, json, socket, struct, threading, time

PENDING_ON_S = 10


class Hue:
    def __init__(self, core, cfg):
        self.c = core
        self.name = cfg.get("name", "tvled")
        self.ambi_name = cfg.get("ambi_name", "ambilight")
        self.iface = cfg.get("iface", "br0")
        self.pending_on_until = 0.0
        self.mac = mac_hex()
        self.username = ("tvled" + self.mac + "0" * 40)[:40].replace("tvled", "TvLed")   # 40 chars, like real Hue
        self.uid1 = ":".join(self.mac[i:i + 2] for i in range(0, 12, 2)) + ":00:11-0b"
        self.uid2 = self.uid1.replace(":00:11-0b", ":00:12-0b")
        h = core.S.extra.setdefault("hue", {})
        self.hs = h.setdefault("state", {"hue": 0, "sat": 254, "xy": [0.5, 0.4], "ct": 366, "colormode": "xy"})
        core.add_route("GET", "/description.xml", self.get_description)
        core.add_route("GET", "/api*", self.get_api)
        core.add_route("POST", "/api", self.post_pair)
        core.add_route("PUT", "/api*", self.put_state)
        if cfg.get("ssdp", True):                  # discovery responder (off only in tests)
            threading.Thread(target=self.ssdp_loop, daemon=True).start()

    # ------------------------------------------------------------------ Alexa -> core
    def tvled_cmd(self, cmd):
        c = self.c
        st = c.state()
        c.log("alexa tvled %s (tv %s, %s)" % (json.dumps(cmd), "on" if st["tv_on"] else "off", st["mode"]))
        colour_set = any(k in cmd for k in ("xy", "hue", "sat", "ct"))
        if cmd.get("on") is True and not colour_set and "bri" not in cmd and st["mode"] == "AMBI":
            # plain "on" (e.g. "turn comfy lights on" for a group containing tvled) must not interrupt
            # ambilight. Echos send "on" first and only send the colour once the light reports on, so report
            # "on" for a short window without changing anything; a colour/brightness within it takes over.
            self.pending_on_until = time.time() + PENDING_ON_S
            c.log("  plain 'on' while ambilight is following the TV: not applied (pending %ds for a colour)" % PENDING_ON_S)
            return
        self.pending_on_until = 0.0
        rgb = ct = None
        if colour_set:
            only_ct = "ct" in cmd and not any(k in cmd for k in ("xy", "hue", "sat"))
            if only_ct:
                ct = cmd["ct"]
            elif "xy" in cmd:
                rgb = c.xy_rgb(*cmd["xy"])
            else:
                rgb = c.hs_rgb(cmd.get("hue", self.hs["hue"]) * 360 / 65535.0, cmd.get("sat", self.hs["sat"]) / 254.0)
            for k in ("xy", "hue", "sat", "ct"):
                if k in cmd: self.hs[k] = cmd[k]
            self.hs["colormode"] = "ct" if "ct" in cmd else ("xy" if "xy" in cmd else "hs")
        bri = int(round(cmd["bri"] * 255 / 254)) if "bri" in cmd else None
        c.set_tvled(on=cmd.get("on"), rgb=rgb, ct=ct, bri=bri, source="alexa")
        if colour_set:
            self.c.S.extra["hue"]["rgb"] = list(self.c.S.colour)   # what these Hue values produced
            self.c.save_persisted()

    def ambi_cmd(self, cmd):
        st = self.c.state()
        self.c.log("alexa ambilight %s (tv %s, %s)" % (json.dumps(cmd), "on" if st["tv_on"] else "off", st["mode"]))
        bri = int(round(cmd["bri"] * 255 / 254)) if "bri" in cmd else None
        self.c.set_ambilight(on=cmd.get("on"), bri=bri, source="alexa")

    # ------------------------------------------------------------------ core -> Hue JSON
    def hue_values(self, st):
        """Last Hue colour values, or ones derived from the colour if something else (API, MQTT) changed it."""
        hs = dict(self.hs)
        if self.c.S.extra.get("hue", {}).get("rgb") != st["colour"]:
            h, s, _ = colorsys.rgb_to_hsv(*[v / 255.0 for v in st["colour"]])
            hs.update(hue=int(h * 65535), sat=int(s * 254), colormode="hs")
        return hs

    def light_json(self):
        st = self.c.state()
        on = st["tvled_on"] or time.time() < self.pending_on_until
        hs = self.hue_values(st)
        return {"state": {"on": on, "bri": max(1, min(254, int(round(st["bri"] * 254 / 255)))), "hue": hs["hue"],
                          "sat": hs["sat"], "effect": "none", "xy": hs["xy"], "ct": hs["ct"], "alert": "none",
                          "colormode": hs["colormode"], "mode": "homeautomation", "reachable": True},
                "type": "Extended color light", "name": self.name, "modelid": "LCT015", "manufacturername": "Philips",
                "productname": "Hue color lamp", "uniqueid": self.uid1, "swversion": "1.65.11_hB3217DF4"}

    def ambi_light_json(self):
        st = self.c.state()
        return {"state": {"on": st["ambilight_on"], "bri": max(1, min(254, int(round(st["ambi_bri"] * 254 / 255)))),
                          "alert": "none", "mode": "homeautomation", "reachable": True},
                "type": "Dimmable light", "name": self.ambi_name, "modelid": "LWB010", "manufacturername": "Philips",
                "productname": "Hue white lamp", "uniqueid": self.uid2, "swversion": "1.46.13_r26312"}

    # ------------------------------------------------------------------ HTTP routes
    def get_description(self, h):
        ip = self.local_ip_for(h.client_address[0].replace("::ffff:", ""))
        h.send(200, DESCRIPTION.format(ip=ip, mac=self.mac), "text/xml")
        return True

    def get_api(self, h):
        p = h.path.split("?")[0].rstrip("/")
        lights = {"1": self.light_json(), "2": self.ambi_light_json()}
        if p.endswith("/lights"):
            h.send(200, json.dumps(lights))
        elif p.endswith("/lights/1") or p.endswith("/lights/2"):
            h.send(200, json.dumps(lights[p[-1]]))
        elif "/lights/" in p:
            h.send(200, '[{"error":{"type":3}}]')
        else:
            h.send(200, json.dumps({"lights": lights}))
        return True

    def post_pair(self, h):
        h.body()
        self.c.log("echo pairing from %s" % h.client_address[0])
        h.send(200, json.dumps([{"success": {"username": self.username}}]))
        return True

    def put_state(self, h):
        p = h.path.split("?")[0].rstrip("/")
        for lid, fn in (("1", self.tvled_cmd), ("2", self.ambi_cmd)):
            if p.endswith("/lights/%s/state" % lid):
                cmd = h.body()
                threading.Thread(target=self.c._safe, args=(fn, cmd), daemon=True).start()
                h.send(200, json.dumps([{"success": {"/lights/%s/state/%s" % (lid, k): v}} for k, v in cmd.items()]))
                return True
        return False

    # ------------------------------------------------------------------ discovery
    def local_ip_for(self, peer):
        ip = iface_ip(self.iface)       # prefer the configured interface (e.g. a wired bridge next to Wi-Fi)
        if ip:
            return ip
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect((peer, 1900)); return s.getsockname()[0]
        finally:
            s.close()

    def ssdp_loop(self):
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
            ip = self.local_ip_for(addr[0])
            resp = ("HTTP/1.1 200 OK\r\nEXT:\r\nCACHE-CONTROL: max-age=100\r\n"
                    "LOCATION: http://%s:80/description.xml\r\n"
                    "SERVER: FreeRTOS/6.0.5, UPnP/1.0, IpBridge/1.17.0\r\n"
                    "hue-bridgeid: %s\r\nST: urn:schemas-upnp-org:device:basic:1\r\n"
                    "USN: uuid:2f402f80-da50-11e1-9b23-%s::upnp:rootdevice\r\n\r\n" % (ip, self.mac, self.mac))
            out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                out.sendto(resp.encode(), addr)
            finally:
                out.close()
            if addr[0] not in seen:
                seen.add(addr[0]); self.c.log("ssdp: answered M-SEARCH from %s (first time)" % addr[0])


def mac_hex():
    for iface in ("br0", "eth0", "wlan0"):
        try:
            with open("/sys/class/net/%s/address" % iface) as f:
                return f.read().strip().replace(":", "").upper()
        except OSError:
            pass
    return "001788ABCDEF"


def iface_ip(name):
    try:
        import fcntl
    except ImportError:
        return None
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        return socket.inet_ntoa(fcntl.ioctl(s.fileno(), 0x8915, struct.pack("256s", name[:15].encode()))[20:24])
    except OSError:
        return None
    finally:
        s.close()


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


def start(core, cfg):
    return Hue(core, cfg)
