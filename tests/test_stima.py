"""python3 -m unittest discover tests"""
import gzip
import io
import json
import math
import os
import random
import sys
import tempfile
import unittest
import urllib.request
import zipfile

from navplotter import protocol as P
from navplotter.blackbox import BlackBox
from navplotter.node import Node
from navplotter.settings import Settings
from navplotter.stima import EARTH_M, MAX_HALF_AXIS_M, Stima

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import stima_replay  # noqa: E402

KN = 0.514444


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def move(lat, lon, sog, cog, dt=1.0):
    """The position after dt seconds at sog knots on the course cog."""
    d, r = sog * KN * dt, math.radians(cog)
    return (lat + math.degrees(d * math.cos(r) / EARTH_M),
            lon + math.degrees(d * math.sin(r) / (EARTH_M * math.cos(math.radians(lat)))))


def metres(lat1, lon1, lat2, lon2):
    return math.hypot(math.radians(lon2 - lon1) * EARTH_M * math.cos(math.radians(lat1)), math.radians(lat2 - lat1) * EARTH_M)


def sail(stima, t, lat, lon, seconds, sog=6.0, cog=45.0, noise=0.0, rnd=None):
    """Feeds one fix a second; returns the time and the true position at the end."""
    for _ in range(seconds):
        t += 1.0
        lat, lon = move(lat, lon, sog, cog)
        la, lo = lat, lon
        if noise:
            la += math.degrees(rnd.gauss(0, noise) / EARTH_M)
            lo += math.degrees(rnd.gauss(0, noise) / (EARTH_M * math.cos(math.radians(lat))))
        stima.gps(t, la, lo, sog, cog if sog >= 0.5 else None, 1.0, "serial")
        stima.step(t)
    return t, lat, lon


class Filter(unittest.TestCase):
    def test_follows_the_gps_in_its_shadow(self):
        s = Stima()
        t, lat, lon = sail(s, 0.0, 45.6, 13.7, 120)
        st = s.state(t)
        self.assertEqual(st["mode"], "gps")
        self.assertFalse(st["jump"])
        self.assertLess(st["gap"], 3)
        self.assertAlmostEqual(st["sog"], 6.0, delta=0.1)
        self.assertAlmostEqual(st["cog"], 45.0, delta=1.0)
        self.assertLess(metres(st["lat"], st["lon"], lat, lon), 3)

    def test_noisy_gps_is_not_a_jump(self):
        s, rnd = Stima(), random.Random(7)
        t, lat, lon = 0.0, 45.6, 13.7
        for _ in range(600):
            t, lat, lon = sail(s, t, lat, lon, 1, noise=5.0, rnd=rnd)
            self.assertFalse(s.jump)
        # ... and the estimate is closer to the truth than the single fixes are
        self.assertLess(metres(*s.position(), lat, lon), 5.0)

    def test_carries_on_without_the_gps(self):
        s = Stima()
        t, lat, lon = sail(s, 0.0, 45.6, 13.7, 120)
        self.assertEqual(s.state(t + 4)["mode"], "gps")     # a fix a few seconds old still counts
        last_a = 0
        for minute in range(1, 6):
            for _ in range(60):
                t += 1.0
                lat, lon = move(lat, lon, 6.0, 45.0)        # the boat sails on as before, unseen
                s.step(t)
            st = s.state(t)
            self.assertEqual(st["mode"], "dr")
            self.assertEqual(st["age"], minute * 60)
            self.assertIsNone(st["gap"])
            self.assertLess(metres(st["lat"], st["lon"], lat, lon), 15)
            self.assertGreater(st["a"], last_a)             # less and less sure
            last_a = st["a"]
            self.assertTrue(stima_replay.inside(st, lat, lon))
        # More doubt across the course than along it: the long axis lies across 045
        self.assertGreater(st["a"], st["b"])
        self.assertAlmostEqual(st["th"], 135, delta=3)
        # After five minutes: a few hundred metres, not a few metres and not miles
        self.assertTrue(200 < st["a"] < 800, st["a"])

    def test_given_up_when_too_old(self):
        s = Stima(max_min=1)
        t, lat, lon = sail(s, 0.0, 45.6, 13.7, 60)
        for _ in range(70):
            t += 1.0
            s.step(t)
        self.assertEqual(s.state(t), {"mode": "off", "age": 70})
        # The GPS comes back: the filter starts again from it
        t, lat, lon = sail(s, t, lat, lon, 3)
        self.assertEqual(s.state(t)["mode"], "gps")
        self.assertLess(s.state(t)["gap"], 3)

    def test_given_up_when_too_wide(self):
        s = Stima(max_min=600)
        t, lat, lon = sail(s, 0.0, 45.6, 13.7, 60)
        widest = 0
        while s.state(t)["mode"] == "dr" or t < 70:
            widest = max(widest, s.state(t).get("a", 0))
            t += 1.0
            s.step(t)
            self.assertLess(t, 3600)
        self.assertEqual(s.state(t)["mode"], "off")
        self.assertLessEqual(widest, MAX_HALF_AXIS_M + 20)
        self.assertGreater(widest, MAX_HALF_AXIS_M - 50)

    def test_never_had_a_fix(self):
        s = Stima()
        s.step(5.0)
        self.assertEqual(s.state(5.0), {"mode": "off", "age": None})

    def test_gps_jump_is_not_followed_at_once(self):
        s = Stima()
        t, lat, lon = sail(s, 0.0, 45.6, 13.7, 120)
        # The GPS suddenly says 500 m to the north, and stays there
        off = math.degrees(500.0 / EARTH_M)
        for i in range(19):
            t += 1.0
            lat, lon = move(lat, lon, 6.0, 45.0)
            s.gps(t, lat + off, lon, 6.0, 45.0, 1.0, "serial")
            s.step(t)
            st = s.state(t)
            self.assertTrue(st["jump"], i)
            self.assertEqual(st["mode"], "gps")
            self.assertAlmostEqual(st["gap"], 500, delta=10)
            self.assertLess(metres(st["lat"], st["lon"], lat, lon), 10)     # still where the boat really is
        # It lasts: after twenty seconds the GPS is believed
        for _ in range(3):
            t += 1.0
            lat, lon = move(lat, lon, 6.0, 45.0)
            s.gps(t, lat + off, lon, 6.0, 45.0, 1.0, "serial")
        st = s.state(t)
        self.assertFalse(st["jump"])
        self.assertLess(st["gap"], 5)

    def test_one_bad_fix_is_skipped(self):
        s = Stima()
        t, lat, lon = sail(s, 0.0, 45.6, 13.7, 120)
        t += 1.0
        lat, lon = move(lat, lon, 6.0, 45.0)
        s.gps(t, lat, lon + 0.01, 6.0, 45.0, 1.0, "serial")     # some 780 m east, once
        self.assertTrue(s.jump)
        t, lat, lon = sail(s, t, lat, lon, 2)
        st = s.state(t)
        self.assertFalse(st["jump"])
        self.assertLess(st["gap"], 3)

    def test_gps_back_after_a_turn_is_taken_without_a_jump(self):
        s = Stima()
        t, lat, lon = sail(s, 0.0, 45.6, 13.7, 120)
        for _ in range(300):                                    # five minutes without GPS, and the boat has tacked
            t += 1.0
            lat, lon = move(lat, lon, 6.0, 135.0)
            s.step(t)
        self.assertGreater(metres(*s.position(), lat, lon), 1000)   # the estimate could not know
        t, lat, lon = sail(s, t, lat, lon, 3, cog=135.0)
        st = s.state(t)
        self.assertEqual((st["mode"], st["jump"]), ("gps", False))
        self.assertLess(st["gap"], 5)
        self.assertAlmostEqual(st["cog"], 135.0, delta=3.0)

    def test_boat_lying_still(self):
        s = Stima()
        t = 0.0
        for _ in range(300):
            t += 1.0
            s.gps(t, 45.6, 13.7, 0.1, None, 1.2, "serial")
            s.step(t)
        st = s.state(t)
        self.assertEqual(st["mode"], "gps")
        self.assertLess(st["sog"], 0.2)
        self.assertLess(st["gap"], 2)

    def test_long_passage_moves_the_flat_chart_along(self):
        s = Stima()
        t, lat, lon = sail(s, 0.0, 45.6, 13.7, 4 * 3600, sog=6.0, cog=160.0)    # 24 miles
        self.assertGreater(metres(45.6, 13.7, s.lat0, s.lon0), 30000)
        st = s.state(t)
        self.assertLess(st["gap"], 3)
        self.assertLess(metres(st["lat"], st["lon"], lat, lon), 3)
        self.assertAlmostEqual(st["cog"], 160.0, delta=1.0)


def make_node(tmp, **extra):
    s = Settings(os.path.join(tmp, "settings.json"))
    s["data_dir"] = tmp
    for k, v in extra.items():
        s[k] = v
    clock = Clock()
    node = Node(s, clock)

    class FakeModem:
        ready = True
        sent = []

        def transmit(self, data):
            self.sent.append(data)
            return True

    node.modem = FakeModem()
    node.on_modem_ready(0xB8DF802C)
    return node, clock


def close(node):
    if node.box:
        node.box.close()


class InTheNode(unittest.TestCase):
    def sail(self, node, clock, seconds, lat=45.6, lon=13.7):
        for _ in range(seconds):
            clock.t += 1.0
            lat, lon = move(lat, lon, 6.0, 45.0)
            node.on_fix(lat, lon, 6.0, 45.0, "10:00:00", 9, 1.0, "serial")
            node.tick()
        return lat, lon

    def test_estimate_stays_out_of_the_node_position(self):
        node, clock = make_node(tempfile.mkdtemp())
        self.addCleanup(close, node)
        lat, lon = self.sail(node, clock, 60)
        st = node.state_json()
        self.assertEqual(st["dr"]["mode"], "gps")
        self.assertTrue(st["own"]["fix"])
        points = len(node.track.points)
        sent = len(node.modem.sent)
        self.assertGreater(sent, 0)
        # The GPS goes quiet for two minutes
        for _ in range(120):
            clock.t += 1.0
            node.tick()
        st = node.state_json()
        self.assertEqual(st["dr"]["mode"], "dr")
        self.assertGreater(metres(lat, lon, st["dr"]["lat"], st["dr"]["lon"]), 300)   # the estimate has sailed on...
        self.assertEqual((st["own"]["fix"], st["own"]["lat"], st["own"]["lon"]), (False, 0.0, 0.0))  # ...the node has no position
        self.assertEqual(len(node.track.points), points)                              # nothing added to the track
        for data in node.modem.sent[sent:]:                                           # and nothing estimated on the air
            pos = P.unpack_position(data)
            self.assertFalse(pos is not None and pos.id == 0xB8DF802C and metres(lat, lon, pos.lat, pos.lon) > 50)

    def test_can_be_turned_off(self):
        node, clock = make_node(tempfile.mkdtemp(), stima={"enabled": False, "max_min": 30}, log={"enabled": False, "keep_days": 30})
        self.sail(node, clock, 10)
        st = node.state_json()
        self.assertEqual(st["dr"], {"mode": "off", "age": None})
        self.assertIsNone(st["log"])
        self.assertFalse(os.path.exists(os.path.join(node.s["data_dir"], "log")))

    def test_old_settings_file_gets_the_defaults(self):
        tmp = tempfile.mkdtemp()
        with open(os.path.join(tmp, "settings.json"), "w") as f:
            json.dump({"name": "Gejsha"}, f)
        s = Settings(os.path.join(tmp, "settings.json"))
        self.assertEqual((s["stima"], s["log"]), ({"enabled": True, "max_min": 30}, {"enabled": True, "keep_days": 30}))

    def test_black_box_and_web(self):
        from navplotter import web
        tmp = tempfile.mkdtemp()
        node, clock = make_node(tmp)
        self.addCleanup(close, node)
        self.sail(node, clock, 30)
        server = web.start(node, os.path.join(ROOT, "web"), 0)
        base = "http://127.0.0.1:%d" % server.server_address[1]
        try:
            state = json.load(urllib.request.urlopen(base + "/api/state"))
            self.assertEqual(state["dr"]["mode"], "gps")
            self.assertEqual(state["log"]["days"], 1)
            r = urllib.request.urlopen(base + "/navplotter-stima.js")
            self.assertIn(b"stimaBar", gzip.decompress(r.read()))
            page = gzip.decompress(urllib.request.urlopen(base + "/").read())
            self.assertIn(b'<script src="navplotter-stima.js"></script>', page)
            r = urllib.request.urlopen(base + "/api/log.zip")
            self.assertEqual(r.headers["Content-Type"], "application/zip")
            z = zipfile.ZipFile(io.BytesIO(r.read()))
            self.assertEqual(len(z.namelist()), 1)
            rows = [json.loads(line) for line in z.read(z.namelist()[0]).decode().splitlines()]
        finally:
            server.shutdown()
        gps = [r for r in rows if r["k"] == "gps"]
        # The tests run faster than the clock of the black box: at least the first fix is there, as it came
        self.assertGreaterEqual(len(gps), 1)
        self.assertEqual((gps[0]["sog"], gps[0]["cog"], gps[0]["sats"], gps[0]["hdop"], gps[0]["src"], gps[0]["utc"]),
                         (6.0, 45.0, 9, 1.0, "serial", "10:00:00"))
        self.assertEqual(os.listdir(tmp).count("log"), 1)
        self.assertEqual([n for n in os.listdir(tmp) if n.startswith("tmp")], [])     # the zip left nothing behind


class Box(unittest.TestCase):
    DAY = 86400.0
    T0 = 1794355200.0       # 2026-11-11 00:00:00 UTC

    def lines(self, path):
        opener = gzip.open if path.endswith(".gz") else open
        with opener(path, "rt") as f:
            return [json.loads(line) for line in f]

    def test_lines(self):
        tmp, clock = tempfile.mkdtemp(), Clock(self.T0 + 3600)
        box = BlackBox(tmp, 30, clock)
        self.addCleanup(box.close)
        self.assertTrue(box.write("gps", lat=45.6, lon=13.7, sog=5.5, cog=None))
        clock.t += 0.2
        self.assertFalse(box.write("gps", lat=45.6, lon=13.7, sog=5.5, cog=None))      # a GPS at 5 Hz: one line a second
        self.assertTrue(box.write("dpt", m=7.4))                                         # other kinds as they come
        clock.t += 0.9
        self.assertTrue(box.write("gps", lat=45.61, lon=13.7, sog=5.5, cog=10.0))
        box.flush()
        rows = self.lines(os.path.join(tmp, "2026-11-11.jsonl"))
        self.assertEqual([r["k"] for r in rows], ["gps", "dpt", "gps"])
        self.assertEqual(rows[0], {"t": self.T0 + 3600, "k": "gps", "lat": 45.6, "lon": 13.7, "sog": 5.5, "cog": None})
        self.assertEqual(box.state_json()["days"], 1)

    def test_a_boat_lying_still_once_a_minute(self):
        tmp, clock = tempfile.mkdtemp(), Clock(self.T0)
        box = BlackBox(tmp, 30, clock)
        self.addCleanup(box.close)
        written = 0
        for _ in range(600):
            written += box.write("gps", moving=False, lat=45.6, lon=13.7)
            clock.t += 1.0
        self.assertEqual(written, 10)
        self.assertTrue(box.write("gps", moving=True, lat=45.6, lon=13.7))              # she moves: at once

    def test_waits_in_memory_then_reaches_the_card(self):
        tmp, clock = tempfile.mkdtemp(), Clock(self.T0)
        box = BlackBox(tmp, 30, clock)
        self.addCleanup(box.close)
        box.write("gps", lat=45.6, lon=13.7)
        path = os.path.join(tmp, "2026-11-11.jsonl")
        box.tick()
        self.assertEqual(os.path.getsize(path), 0)
        clock.t += 11
        box.tick()
        self.assertGreater(os.path.getsize(path), 0)

    def test_old_days_compressed_then_deleted(self):
        tmp, clock = tempfile.mkdtemp(), Clock(self.T0 + 100)
        box = BlackBox(tmp, 3, clock)
        for day in range(5):
            box.write("gps", lat=45.6, lon=13.7 + day)
            clock.t += self.DAY
        box.flush()
        # Five days written, three kept: today as it is, the two before compressed
        self.assertEqual(sorted(os.listdir(tmp)), ["2026-11-13.jsonl.gz", "2026-11-14.jsonl.gz", "2026-11-15.jsonl"])
        self.assertEqual(self.lines(os.path.join(tmp, "2026-11-13.jsonl.gz"))[0]["lon"], 15.7)
        with tempfile.TemporaryFile() as f:
            self.assertEqual(box.zip_to(f), 3)
            f.seek(0)
            z = zipfile.ZipFile(f)
            self.assertEqual(sorted(z.namelist()), sorted(os.listdir(tmp)))
            self.assertEqual(json.loads(z.read("2026-11-15.jsonl"))["lon"], 17.7)
        # Started again later: the day left open by a power loss is compressed too
        box.close()
        BlackBox(tmp, 3, clock).close()         # the clock is already at the day after the last line
        self.assertEqual(sorted(os.listdir(tmp)), ["2026-11-14.jsonl.gz", "2026-11-15.jsonl.gz"])


class Replay(unittest.TestCase):
    def record(self, tmp, turn_at=None):
        """A recording of an hour at six knots, as the black box writes it; with a tack at `turn_at` seconds."""
        clock = Clock(Box.T0 + 3600)
        box = BlackBox(tmp, 30, clock)
        lat, lon, rnd = 45.6, 13.7, random.Random(3)
        for i in range(3600):
            cog = 45.0 if turn_at is None or i < turn_at else 135.0
            lat, lon = move(lat, lon, 6.0, cog)
            box.write("gps", lat=round(lat + math.degrees(rnd.gauss(0, 3) / EARTH_M), 7), lon=round(lon, 7), sog=6.0, cog=cog,
                      sats=9, hdop=1.0, src="serial", utc=None)
            if i % 10 == 0:
                box.write("dr", mode="gps")     # other kinds are skipped by the replay
            clock.t += 1.0
        box.close()
        return os.path.join(tmp, "2026-11-11.jsonl")

    def test_steady_course(self):
        rows = stima_replay.read([self.record(tempfile.mkdtemp())])
        self.assertEqual(len(rows), 3600)
        checks = stima_replay.replay(rows, every=600, outage=300)
        self.assertEqual(len({c["start"] for c in checks}), 4)      # at 10, 25, 40 and 55 minutes; the last one cut short
        self.assertEqual([c["after"] for c in checks[:5]], [60, 120, 180, 240, 300])
        self.assertTrue(all(c["inside"] for c in checks))
        self.assertTrue(all(c["error"] < 60 for c in checks), checks)

    def test_a_tack_without_gps_is_out_of_the_ellipse(self):
        # The limit of step 1, said in the documentation: the estimate knows nothing of a tack
        rows = stima_replay.read([self.record(tempfile.mkdtemp(), turn_at=615)])
        checks = stima_replay.replay(rows, every=600, outage=300)
        first = [c for c in checks if c["start"] == checks[0]["start"]]
        self.assertFalse(first[-1]["inside"])
        self.assertGreater(first[-1]["error"], 1000)


if __name__ == "__main__":
    unittest.main()
