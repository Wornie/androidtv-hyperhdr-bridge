"""Unit tests for tvled: core rules, the hue and mqtt modules (no network: outputs are stubbed).
Run: python -m unittest discover -s tests -v"""
import importlib.util
import json
import os
import sys
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.join(HERE, "..", "libreelec")


def load():
    """Fresh core module with outputs stubbed and module notifications run inline."""
    os.environ["TVLED_CONFIG"] = os.path.join(HERE, "no-such-config.json")
    spec = importlib.util.spec_from_file_location("tvled", os.path.join(LIB, "tvled.py"))
    t = importlib.util.module_from_spec(spec)
    sys.modules["tvled"] = t
    spec.loader.exec_module(t)
    t.log = lambda m: None
    t.save_persisted = lambda: None
    t.reconcile = lambda: None
    t.changed = lambda: [fn(t.state()) for fn in t._listeners]
    if LIB not in sys.path:
        sys.path.insert(0, LIB)
    return t


def hue(t):
    from modules import hue as h
    return h.Hue(t, {"ssdp": False})


class Core(unittest.TestCase):
    def setUp(self):
        self.t = load()

    def test_tv_off_by_default_and_tvled_on_shows_last_colour(self):
        t = self.t
        self.assertEqual(t.mode(), "OFF")
        t.set_tvled(on=True)
        self.assertEqual(t.mode(), "COLOUR")
        self.assertEqual(t.desired()[2], t.output_colour())

    def test_tv_on_follows_tv_and_grabber_only_on_media_input(self):
        t = self.t
        t.tv_transition(True)
        t.S.tv_state = "HDMI_MEDIA"
        comps, led, colour = t.desired()
        self.assertEqual(t.mode(), "AMBI")
        self.assertEqual(comps, {"LEDDEVICE": True, "VIDEOGRABBER": True})
        self.assertIsNone(colour)
        t.S.tv_state = "ANDROID"
        self.assertFalse(t.desired()[0]["VIDEOGRABBER"])

    def test_colour_overrides_and_tvled_off_returns_to_ambilight(self):
        t = self.t
        t.tv_transition(True)
        t.set_tvled(rgb=[255, 0, 0])
        self.assertEqual(t.mode(), "COLOUR")
        self.assertTrue(t.desired()[0]["LEDDEVICE"])        # sources keep running under the colour
        t.set_tvled(on=False)
        self.assertEqual(t.mode(), "AMBI")

    def test_ambilight_on_clears_colour_and_off_turns_strip_off(self):
        t = self.t
        t.tv_transition(True)
        t.set_tvled(rgb=[255, 0, 0])
        t.set_ambilight(on=True)
        self.assertEqual(t.mode(), "AMBI")
        t.set_ambilight(on=False)
        self.assertEqual(t.mode(), "OFF")

    def test_ambilight_brightness(self):
        t = self.t
        t.tv_transition(True)
        t.set_ambilight(bri=76)
        self.assertEqual(t.desired()[1]["bri"], 76)

    def test_tv_power_change_resets_settings(self):
        t = self.t
        t.tv_transition(True)
        t.set_tvled(rgb=[255, 0, 0])
        t.set_ambilight(bri=30)
        t.tv_transition(False)
        self.assertEqual(t.mode(), "OFF")
        self.assertIsNone(t.S.ambi_bri)

    def test_generic_command(self):
        t = self.t
        t.tv_transition(True)
        t.command({"target": "tvled", "rgb": [0, 0, 255], "bri": 50})
        self.assertEqual((t.mode(), t.S.colour, t.S.bri), ("COLOUR", [0, 0, 255], 50))
        t.command({"target": "ambilight", "on": True})
        self.assertEqual(t.mode(), "AMBI")

    def test_colour_gamma_and_whites(self):
        t = self.t
        t.set_tvled(rgb=t.hs_rgb(30, 1.0))
        self.assertLess(t.output_colour()[1], t.S.colour[1])     # green pulled down: orange, not yellow
        t.set_tvled(ct=370)
        self.assertTrue(t.S.colour_white)
        self.assertEqual(t.output_colour(), t.S.colour)          # whites unchanged (HyperHDR RGBW mixes them)

    def test_stale_reports_mean_tv_off(self):
        t = self.t
        t.S.tv_state, t.S.tv_seen = "ANDROID", time.time()
        t.tick_tv()
        self.assertTrue(t.S.tv_on)
        t.S.tv_seen = time.time() - t.TV_STALE - 1
        t.tick_tv()
        self.assertFalse(t.S.tv_on)

    def test_startup_grace(self):
        t = self.t
        t.STARTED = time.time()
        t.tick_tv()
        self.assertFalse(t.S.tv_on)       # no decision yet, nothing changed

    def test_state_hides_input_and_app_while_off(self):
        t = self.t
        t.S.tv_state, t.S.tv_app = "ANDROID", "org.example"
        self.assertEqual((t.state()["tv_state"], t.state()["tv_app"]), ("OFF", ""))

    def test_broken_module_does_not_stop_core(self):
        t = self.t
        t.MODULES = {"does_not_exist": {}}
        t.load_modules()                  # logs and continues
        t.set_tvled(on=True)
        self.assertEqual(t.mode(), "COLOUR")


class HueModule(unittest.TestCase):
    def setUp(self):
        self.t = load()
        self.h = hue(self.t)

    def test_plain_on_does_not_interrupt_ambilight_but_colour_does(self):
        t, h = self.t, self.h
        t.tv_transition(True)
        h.tvled_cmd({"on": True})
        self.assertEqual(t.mode(), "AMBI")
        self.assertTrue(h.light_json()["state"]["on"])          # reported on so the Echo sends the colour
        h.tvled_cmd({"hue": 43690, "sat": 254})
        self.assertEqual(t.mode(), "COLOUR")

    def test_hue_orange_and_white_temperature(self):
        t, h = self.t, self.h
        h.tvled_cmd({"hue": 5461, "sat": 254})
        self.assertEqual(t.S.colour[0], 255)
        h.tvled_cmd({"ct": 370})
        self.assertTrue(t.S.colour_white)

    def test_ambilight_light(self):
        t, h = self.t, self.h
        t.tv_transition(True)
        h.ambi_cmd({"bri": 76})
        self.assertEqual(t.S.ambi_bri, 76)       # Hue 0-254 -> 0-255
        self.assertTrue(h.ambi_light_json()["state"]["on"])

    def test_colour_set_elsewhere_shows_in_hue(self):
        t, h = self.t, self.h
        t.set_tvled(rgb=[0, 0, 255])
        st = h.light_json()["state"]
        self.assertEqual(st["colormode"], "hs")
        self.assertAlmostEqual(st["hue"], 43690, delta=200)


class MqttModule(unittest.TestCase):
    def setUp(self):
        self.t = load()
        from modules import mqtt as m
        self.m = m
        self.mod = m.Mqtt.__new__(m.Mqtt)            # no broker: build without starting the network thread
        self.mod.c, self.mod.prefix, self.mod.disc = self.t, "tvled", "homeassistant"
        self.mod.ids = dict(m.ENTITY_IDS)
        self.sent = []

        class Fake:
            def publish(_, topic, payload, retain=False):
                self.sent.append((topic, payload, retain))
        self.mod.client = Fake()
        self.mod.connected = threading.Event(); self.mod.connected.set()

    def test_commands_map_to_core(self):
        t, mod = self.t, self.mod
        t.tv_transition(True)
        mod.on_command("tvled/tvled/set", json.dumps({"state": "ON", "color": {"r": 255, "g": 0, "b": 0}, "brightness": 40}).encode())
        self.assertEqual((t.mode(), t.S.colour, t.S.bri), ("COLOUR", [255, 0, 0], 40))
        mod.on_command("tvled/ambilight/set", b'{"state": "ON", "brightness": 90}')
        self.assertEqual((t.mode(), t.S.ambi_bri), ("AMBI", 90))
        mod.on_command("tvled/ambilight/set", b'{"state": "OFF"}')
        self.assertEqual(t.mode(), "OFF")

    def test_discovery_keeps_entity_ids_and_uses_availability(self):
        self.mod.discovery()
        cfgs = {topic: json.loads(p) for topic, p, r in self.sent if topic.endswith("/config")}
        light = cfgs["homeassistant/light/tvled_tvled/tvled/config"]
        self.assertEqual(light["default_entity_id"], "light.tv_led")
        self.assertEqual(light["availability_topic"], "tvled/availability")
        self.assertTrue(all(r for _, _, r in self.sent))       # retained

    def test_state_published_on_change(self):
        self.t.on_change(self.mod.publish_state)
        self.t.set_tvled(rgb=[1, 2, 3])
        topics = {topic: json.loads(p) for topic, p, _ in self.sent}
        self.assertEqual(topics["tvled/tvled/state"]["color"], {"r": 1, "g": 2, "b": 3})
        self.assertEqual(topics["tvled/state"]["mode"], "COLOUR")

    def test_wire_format(self):
        m = self.m
        self.assertEqual(m._packet(0x30, b"x" * 200)[:3], bytes([0x30, 0xC8, 0x01]))   # 2-byte remaining length
        self.assertEqual(m._str("ab"), b"\x00\x02ab")


class SingleFlight(unittest.TestCase):
    def test_overlapping_requests_coalesce_and_none_are_lost(self):
        t = load()
        passes = []

        def slow_pass():
            passes.append(1)
            time.sleep(0.05)
        t._reconcile_once = slow_pass
        with open(os.path.join(LIB, "tvled.py"), encoding="utf-8") as f:
            src = f.read()
        start = src.index("def reconcile():")
        ns = {"_rec_dirty": t._rec_dirty, "_rec_lock": t._rec_lock, "_reconcile_once": slow_pass}
        exec(src[start:src.index("\n\n\n", start)], ns)
        threads = [threading.Thread(target=ns["reconcile"]) for _ in range(20)]
        for th in threads: th.start()
        for th in threads: th.join()
        self.assertGreaterEqual(len(passes), 1)
        self.assertLess(len(passes), 20)                       # coalesced
        self.assertFalse(t._rec_dirty.is_set())                # nothing left pending


if __name__ == "__main__":
    unittest.main()
