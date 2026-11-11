"""python3 -m unittest discover tests"""
import json
import math
import os
import random
import struct
import sys
import tempfile
import unittest

from navplotter import imu as I
from navplotter.blackbox import BlackBox
from navplotter.settings import Settings
from navplotter.stima import EARTH_M, Stima

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "tests"))
import stima_replay  # noqa: E402
import test_stima as T  # noqa: E402

Clock, close, make_node, metres, move, sail = T.Clock, T.close, T.make_node, T.metres, T.move, T.sail


def quat(axis, degrees):
    """The quaternion (i, j, k, real) of a turn of `degrees`, anticlockwise seen from the tip of the axis."""
    h = math.radians(degrees) / 2.0
    s = math.sin(h)
    return (axis[0] * s, axis[1] * s, axis[2] * s, math.cos(h))


def times(a, b):
    """The turn b followed by the turn a."""
    ai, aj, ak, ar = a
    bi, bj, bk, br = b
    return (ar * bi + ai * br + aj * bk - ak * bj, ar * bj - ai * bk + aj * br + ak * bi,
            ar * bk + ai * bj - aj * bi + ak * br, ar * br - ai * bi - aj * bj - ak * bk)


X, Y, Z = (1, 0, 0), (0, 1, 0), (0, 0, 1)


def heading_quat(hdg, roll=0.0, pitch=0.0):
    """The quaternion of a board with its X arrow on the heading `hdg`, heeled and trimmed."""
    return times(quat(Z, 90.0 - hdg), times(quat(Y, -pitch), quat(X, roll)))


class Angles(unittest.TestCase):
    def check(self, q, hdg, roll, pitch):
        h, r, p = I.angles(*q)
        self.assertAlmostEqual((h - hdg + 180) % 360 - 180, 0, delta=0.01)
        self.assertAlmostEqual(r, roll, delta=0.01)
        self.assertAlmostEqual(p, pitch, delta=0.01)

    def test_flat_board(self):
        self.check((0, 0, 0, 1), 90, 0, 0)              # as the chip starts: X to the east
        self.check(quat(Z, 90), 0, 0, 0)                # turned a quarter anticlockwise: X to the north
        self.check(quat(Z, -90), 180, 0, 0)
        self.check(quat(Z, 180), 270, 0, 0)

    def test_heading_grows_clockwise(self):
        last = I.angles(*heading_quat(10))[0]
        for hdg in range(20, 360, 10):
            h = I.angles(*heading_quat(hdg))[0]
            self.assertAlmostEqual(h, hdg, delta=0.01)
            self.assertGreater(h, last)
            last = h

    def test_heel_and_trim_leave_the_heading(self):
        self.check(heading_quat(213, roll=25), 213, 25, 0)          # heeled to starboard
        self.check(heading_quat(213, roll=-25), 213, -25, 0)
        self.check(heading_quat(213, pitch=8), 213, 0, 8)           # bow up
        self.check(heading_quat(40, roll=20, pitch=-5), 40, 20, -5)

    def test_not_a_unit_quaternion(self):
        self.check(tuple(2 * v for v in heading_quat(300, roll=10)), 300, 10, 0)
        with self.assertRaises(ValueError):
            I.angles(0, 0, 0, 0)

    def test_mean(self):
        m = I.Mean()
        self.assertIsNone(m.take())
        m.add(359.0, 10.0, 2.0, 3)
        m.add(3.0, 14.0, 4.0, 2)
        hdg, roll, pitch, acc = m.take()
        self.assertAlmostEqual(hdg, 1.0, delta=0.01)                # not 181
        self.assertEqual((roll, pitch, acc), (12.0, 3.0, 2))        # the worst calibration of the second
        self.assertIsNone(m.take())


def report(q, acc=3, seq=0):
    """A rotation vector report as the chip sends it."""
    return struct.pack("<BBBBhhhhh", I.ROTATION_VECTOR, seq, acc, 0, *[round(v * 16384) for v in q], 0)


def reports_packet(*reports, channel=I.CH_REPORTS):
    return I.packet(channel, 0, bytes([I.BASE_TIMESTAMP, 0, 0, 0, 0]) + b"".join(reports))


class FakeChip:
    """As the BNO08x answers on the I2C bus: every read starts again from the header of the waiting packet."""

    def __init__(self, packets=(), dead=False):
        self.queue = list(packets)
        self.written = []
        self.dead = dead
        self.closed = False

    def write(self, data):
        self.written.append(bytes(data))

    def read(self, n):
        if self.dead:
            return b"\xff" * n
        if not self.queue:
            return b"\x00" * n
        if n == 4:
            return self.queue[0][:4]
        return self.queue.pop(0)[:n]

    def close(self):
        self.closed = True


class Protocol(unittest.TestCase):
    def test_messages(self):
        # Checked against the Adafruit CircuitPython and the sam-itt/bno080 drivers
        self.assertEqual(I.packet(1, 0, [1]), bytes([5, 0, 1, 0, 1]))
        f = I.set_feature(I.ROTATION_VECTOR, 100000)
        self.assertEqual(len(f), 17)
        self.assertEqual((f[0], f[1], struct.unpack_from("<I", f, 5)[0]), (0xFD, 0x05, 100000))
        self.assertEqual(f[2:5] + f[9:], bytes(11))
        self.assertEqual(I.calibrate_all(7), bytes([0xF2, 7, 0x07, 1, 1, 1, 0, 0, 0, 0, 0, 0]))

    def test_start(self):
        dev = FakeChip([I.packet(0, 0, bytes(30)), I.packet(1, 0, [1])])    # what the chip says after a reset
        chip = I.Bno08x(dev, sleep=lambda s: None)
        chip.start()
        self.assertEqual(dev.queue, [])
        self.assertEqual(dev.written[0], bytes([5, 0, I.CH_EXE, 0, 1]))                                 # reset
        self.assertEqual(dev.written[1], I.packet(I.CH_CONTROL, 0, I.calibrate_all(0)))
        self.assertEqual(dev.written[2], I.packet(I.CH_CONTROL, 1, I.set_feature(I.ROTATION_VECTOR, I.REPORT_US)))

    def test_readings(self):
        dev = FakeChip([
            reports_packet(report(heading_quat(120, roll=12, pitch=-3), acc=2)),
            I.packet(I.CH_CONTROL, 0, bytes([0xFC] + [0] * 16)),            # an answer on another channel
            reports_packet(report(heading_quat(121)), report(heading_quat(122), acc=1)),   # two in one packet
            reports_packet(bytes([0x01] + [0] * 9), report(heading_quat(200))),    # a report not asked for: packet dropped
        ])
        out = I.Bno08x(dev).readings()
        self.assertEqual(len(out), 3)
        for got, want in zip(out, [(120, 12, -3, 2), (121, 0, 0, 3), (122, 0, 0, 1)]):
            for g, w in zip(got, want):
                self.assertAlmostEqual(g, w, delta=0.05)
        self.assertEqual(I.Bno08x(FakeChip()).readings(), [])               # nothing waiting
        self.assertEqual(I.Bno08x(FakeChip(dead=True)).readings(), [])      # nobody on the bus

    def test_cut_packets(self):
        self.assertEqual(I.rotation_vectors(bytes([I.BASE_TIMESTAMP, 0, 0, 0, 0]) + report(heading_quat(10))[:9]), [])
        self.assertEqual(I.rotation_vectors(b""), [])

    def test_no_thread_without_a_compass(self):
        src = I.ImuSource({"source": "none"}, lambda *a: self.fail("no readings expected"))
        self.assertEqual(src.status, "none")
        self.assertEqual(Settings(os.path.join(tempfile.mkdtemp(), "s.json"))["imu"],
                         {"source": "auto", "bus": 1, "address": "auto", "offset": 0.0})


class Steered(unittest.TestCase):
    """The dead reckoning with the compass: it follows the turns made without the GPS."""
    OFF = -9.0      # heading minus course: variation, a compass mounted askew, leeway

    def sail(self, s, t, lat, lon, seconds, cog, gps=True, noise=0.0, rnd=None, compass=True):
        for _ in range(seconds):
            t += 1.0
            lat, lon = move(lat, lon, 6.0, cog)
            if compass:
                s.heading(t, cog + self.OFF + (rnd.gauss(0, noise) if noise else 0.0))
            if gps:
                s.gps(t, lat, lon, 6.0, cog, 1.0, "serial")
            s.step(t)
        return t, lat, lon

    def test_follows_a_tack_without_the_gps(self):
        s = Stima()
        t, lat, lon = self.sail(s, 0.0, 45.6, 13.7, 120, 45.0)
        self.assertTrue(s.state(t)["hdg"])
        t, lat, lon = self.sail(s, t, lat, lon, 60, 45.0, gps=False)
        for cog in (65.0, 95.0, 125.0):                                     # she comes round in three seconds...
            t, lat, lon = self.sail(s, t, lat, lon, 1, cog, gps=False)
        t, lat, lon = self.sail(s, t, lat, lon, 240, 135.0, gps=False)      # ...and sails four minutes on the new tack
        st = s.state(t)
        self.assertEqual((st["mode"], st["hdg"]), ("dr", True))
        self.assertLess(metres(st["lat"], st["lon"], lat, lon), 25)         # without the compass: more than a kilometre off
        self.assertAlmostEqual(st["cog"], 135.0, delta=1.0)
        self.assertTrue(stima_replay.inside(st, lat, lon))
        # The doubt is now more on the speed than on the course: the long axis lies along 135
        self.assertGreater(st["a"], st["b"])
        self.assertLess(min(abs(st["th"] - 135), 180 - abs(st["th"] - 135)), 25)

    def test_narrower_ellipse_than_with_the_gps_alone(self):
        alone, steered = Stima(), Stima()
        t, lat, lon = sail(alone, 0.0, 45.6, 13.7, 120)
        self.sail(steered, 0.0, 45.6, 13.7, 120, 45.0)
        for i in range(300):
            alone.step(t + i + 1)
            steered.heading(t + i + 1, 45.0 + self.OFF)
            steered.step(t + i + 1)
        a, b = alone.state(t + 300), steered.state(t + 300)
        self.assertFalse(a["hdg"])
        self.assertLess(b["a"], a["a"] * 0.75)

    def test_yawing_in_a_seaway_does_not_add_up(self):
        s, rnd = Stima(), random.Random(11)
        t, lat, lon = self.sail(s, 0.0, 45.6, 13.7, 120, 45.0, noise=4.0, rnd=rnd)
        t, lat, lon = self.sail(s, t, lat, lon, 600, 45.0, gps=False, noise=4.0, rnd=rnd)
        st = s.state(t)
        self.assertLess(metres(st["lat"], st["lon"], lat, lon), 150)
        self.assertAlmostEqual(st["cog"], 45.0, delta=12.0)
        self.assertTrue(stima_replay.inside(st, lat, lon))

    def test_compass_gone_quiet(self):
        s = Stima()
        t, lat, lon = self.sail(s, 0.0, 45.6, 13.7, 120, 45.0)
        t, lat, lon = self.sail(s, t, lat, lon, 10, 45.0, gps=False, compass=False)
        self.assertFalse(s.state(t)["hdg"])
        t, lat, lon = self.sail(s, t, lat, lon, 60, 135.0, gps=False, compass=False)   # a turn nobody saw
        # The compass comes back on the new heading: the turn made meanwhile is not invented
        t, lat, lon = self.sail(s, t, lat, lon, 5, 135.0, gps=False)
        st = s.state(t)
        self.assertTrue(st["hdg"])
        self.assertAlmostEqual(st["cog"], 45.0, delta=1.0)

    def test_through_north(self):
        s = Stima()
        t, lat, lon = self.sail(s, 0.0, 45.6, 13.7, 120, 2.0)
        for cog in (358.0, 352.0, 346.0, 340.0):
            t, lat, lon = self.sail(s, t, lat, lon, 1, cog, gps=False)
        t, lat, lon = self.sail(s, t, lat, lon, 60, 340.0, gps=False)
        self.assertAlmostEqual(s.state(t)["cog"], 340.0, delta=1.0)


class InTheNode(unittest.TestCase):
    def test_attitude(self):
        tmp = tempfile.mkdtemp()
        node, clock = make_node(tmp)
        self.addCleanup(close, node)
        self.assertIsNone(node.state_json()["att"])
        lat, lon = 45.6, 13.7
        for _ in range(30):
            clock.t += 1.0
            lat, lon = move(lat, lon, 6.0, 45.0)
            node.on_fix(lat, lon, 6.0, 45.0, "10:00:00", 9, 1.0, "serial")
            node.on_attitude(38.26, 14.04, -2.51, 3)
            node.tick()
        st = node.state_json()
        self.assertEqual(st["att"], {"hdg": 38.3, "roll": 14.0, "pitch": -2.5, "acc": 3})
        self.assertTrue(st["dr"]["hdg"])
        # GPS lost, the boat bears away 60 degrees: the estimate goes with her
        for _ in range(60):
            clock.t += 1.0
            node.on_attitude(98.26, 5.0, 0.0, 3)
            node.tick()
        st = node.state_json()
        self.assertEqual((st["dr"]["mode"], st["dr"]["hdg"]), ("dr", True))
        self.assertAlmostEqual(st["dr"]["cog"], 105.0, delta=1.0)
        self.assertFalse(st["own"]["fix"])
        # The compass goes quiet
        clock.t += 6.0
        node.tick()
        st = node.state_json()
        self.assertIsNone(st["att"])
        self.assertFalse(st["dr"]["hdg"])
        node.box.flush()
        name = [n for n in os.listdir(os.path.join(tmp, "log")) if n.endswith(".jsonl")][0]
        with open(os.path.join(tmp, "log", name)) as f:
            rows = [json.loads(line) for line in f]
        hdg = [r for r in rows if r["k"] == "hdg"]
        self.assertGreaterEqual(len(hdg), 1)
        self.assertEqual({k: hdg[0][k] for k in ("hdg", "roll", "pitch", "acc")}, {"hdg": 38.3, "roll": 14.0, "pitch": -2.5, "acc": 3})


class Replay(unittest.TestCase):
    def test_a_tack_with_and_without_the_compass(self):
        tmp, clock = tempfile.mkdtemp(), Clock(T.Box.T0 + 3600)
        box = BlackBox(tmp, 30, clock)
        lat, lon = 45.6, 13.7
        for i in range(1200):
            cog = 45.0 if i < 615 else 135.0            # she tacks fifteen seconds into the first outage
            lat, lon = move(lat, lon, 6.0, cog)
            box.write("gps", lat=round(lat, 7), lon=round(lon, 7), sog=6.0, cog=cog, sats=9, hdop=1.0, src="serial", utc=None)
            box.write("hdg", hdg=(cog - 9.0) % 360, roll=15.0, pitch=0.0, acc=3)
            clock.t += 1.0
        box.close()
        rows = stima_replay.read([os.path.join(tmp, "2026-11-11.jsonl")])
        self.assertEqual(len(rows), 2400)
        steered = stima_replay.replay(rows, every=600, outage=300)
        alone = stima_replay.replay(rows, every=600, outage=300, compass=False)
        self.assertEqual([c["after"] for c in steered], [60, 120, 180, 240, 300])
        self.assertTrue(all(c["inside"] for c in steered), steered)
        self.assertLess(steered[-1]["error"], 30)
        self.assertGreater(alone[-1]["error"], 1000)
        self.assertFalse(alone[-1]["inside"])


if __name__ == "__main__":
    unittest.main()
