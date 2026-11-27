"""Unit tests for the tvled arbiter's rules (no network: outputs are stubbed). Run: python -m unittest -v"""
import importlib.util
import os
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))


def load():
    spec = importlib.util.spec_from_file_location("tvled", os.path.join(HERE, "..", "libreelec", "tvled.py"))
    t = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(t)
    t.log = lambda m: None
    t.save_persisted = lambda: None
    t.reconcile = lambda: None
    return t


class Rules(unittest.TestCase):
    def setUp(self):
        self.t = load()

    def test_tv_off_by_default_and_tvled_on_shows_last_colour(self):
        t = self.t
        self.assertEqual(t.mode(), "OFF")
        t.alexa({"on": True})
        self.assertEqual(t.mode(), "COLOUR")
        self.assertEqual(t.desired()[2], t.output_colour())

    def test_tv_on_follows_tv(self):
        t = self.t
        t.tv_transition(True)
        t.S.tv_state = "KODI"
        comps, led, colour = t.desired()
        self.assertEqual(t.mode(), "AMBI")
        self.assertEqual(comps, {"LEDDEVICE": True, "VIDEOGRABBER": True})
        self.assertIsNone(colour)

    def test_colour_overrides_and_tvled_off_returns_to_ambilight(self):
        t = self.t
        t.tv_transition(True)
        t.alexa({"hue": 0, "sat": 254})
        self.assertEqual(t.mode(), "COLOUR")
        # sources keep running under the colour so clearing it is instant
        self.assertTrue(t.desired()[0]["LEDDEVICE"])
        t.alexa({"on": False})
        self.assertEqual(t.mode(), "AMBI")

    def test_plain_on_does_not_interrupt_ambilight_but_colour_does(self):
        t = self.t
        t.tv_transition(True)
        t.alexa({"on": True})
        self.assertEqual(t.mode(), "AMBI")
        self.assertTrue(t.light_json()["state"]["on"])        # reported on so the Echo sends the colour
        t.alexa({"hue": 43690, "sat": 254})
        self.assertEqual(t.mode(), "COLOUR")

    def test_ambilight_on_clears_colour_and_off_turns_strip_off(self):
        t = self.t
        t.tv_transition(True)
        t.alexa({"hue": 0, "sat": 254})
        t.ambi_cmd({"on": True})
        self.assertEqual(t.mode(), "AMBI")
        t.ambi_cmd({"on": False})
        self.assertEqual(t.mode(), "OFF")

    def test_ambilight_brightness(self):
        t = self.t
        t.tv_transition(True)
        t.ambi_cmd({"bri": 76})
        self.assertEqual(t.desired()[1]["bri"], 76)

    def test_tv_power_change_resets_alexa(self):
        t = self.t
        t.tv_transition(True)
        t.alexa({"hue": 0, "sat": 254})
        t.ambi_cmd({"bri": 30})
        t.tv_transition(False)
        self.assertEqual(t.mode(), "OFF")
        self.assertIsNone(t.S.ambi_bri)

    def test_colour_gamma_and_whites(self):
        t = self.t
        orange = t.colour_from_hue({"hue": 5461, "sat": 254})
        self.assertEqual(orange[0], 255)
        t.S.colour, t.S.colour_white = orange, False
        self.assertLess(t.output_colour()[1], orange[1])        # green pulled down: orange, not yellow
        t.S.colour, t.S.colour_white = t.colour_from_hue({"ct": 370}), True
        self.assertEqual(t.output_colour(), t.S.colour)        # whites unchanged (HyperHDR RGBW mixes them)

    def test_startup_grace(self):
        t = self.t
        t.STARTED = time.time()
        t.tick_tv()
        self.assertFalse(t.S.tv_on)       # no decision yet, nothing changed


class SingleFlight(unittest.TestCase):
    def test_overlapping_requests_coalesce_and_none_are_lost(self):
        t = load()
        passes = []

        def slow_pass():
            passes.append(1)
            time.sleep(0.05)
        t._reconcile_once = slow_pass
        self.assertFalse(t._rec_lock.locked())
        # restore the real single-flight reconcile (load() stubbed it)
        rec = load_real_reconcile(t)
        threads = [threading.Thread(target=rec) for _ in range(20)]
        for th in threads: th.start()
        for th in threads: th.join()
        self.assertGreaterEqual(len(passes), 1)
        self.assertLess(len(passes), 20)                       # coalesced
        self.assertFalse(t._rec_dirty.is_set())                # nothing left pending


def load_real_reconcile(t):
    with open(os.path.join(HERE, "..", "libreelec", "tvled.py"), encoding="utf-8") as f:
        src = f.read()
    start = src.index("def reconcile():")
    end = src.index("\n\n\n", start)
    ns = {"_rec_dirty": t._rec_dirty, "_rec_lock": t._rec_lock, "_reconcile_once": t._reconcile_once}
    exec(src[start:end], ns)
    return ns["reconcile"]


if __name__ == "__main__":
    unittest.main()
