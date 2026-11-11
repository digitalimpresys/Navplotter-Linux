"""The compass: a BNO08x (BNO080, BNO085, BNO086) on the I2C bus of the Raspberry Pi.

The chip fuses its accelerometer, gyroscope and magnetometer by itself and gives the orientation of the board as
a quaternion (the "rotation vector", referred to magnetic north and to gravity). From it come, once a second and
averaged over that second, so that the yawing in a seaway does not get through:

    hdg     heading in degrees, magnetic, of the X axis of the board (the arrow printed on it), plus `imu.offset`
    roll    degrees, positive when the right side of the board goes down (X forward: heel to starboard)
    pitch   degrees, positive when the X axis points up (X forward: bow up)
    acc     how well the chip thinks it is calibrated: 0 not at all, 1 low, 2 medium, 3 high

The board lies flat, chip up, with X towards the bow; a mounting a few degrees off does not matter to the dead
reckoning, which learns the difference between heading and course by itself. It must be away from iron, speakers
and cables that carry current. The chip calibrates itself all the time: after some slow turns `acc` goes to 3.

Wiring, on the 40 pin header: 3V3 pin 1, GND pin 6, SDA pin 3, SCL pin 5. The I2C bus must be on, at 400 kHz
(install.sh with NAVPLOTTER_IMU=1 does it): the chip stretches the clock in a way the Raspberry Pi does not like
at the usual 100 kHz.

No library is needed: the few messages of the chip's protocol (SHTP) used here are written out below.
"""
import fcntl
import logging
import math
import os
import struct
import threading
import time

log = logging.getLogger("navplotter.imu")

ADDRESSES = (0x4A, 0x4B)        # the two addresses a BNO08x can have (the cheap boards use 0x4B)
I2C_SLAVE = 0x0703              # ioctl: the address the next reads and writes go to
CH_EXE, CH_CONTROL, CH_REPORTS = 1, 2, 3
SET_FEATURE, COMMAND_REQUEST, BASE_TIMESTAMP, TIMESTAMP_REBASE = 0xFD, 0xF2, 0xFB, 0xFA
ROTATION_VECTOR = 0x05
ME_CALIBRATE = 0x07
# Bytes of each report that may come in a packet of channel 3: anything else ends the reading of that packet
REPORT_BYTES = {ROTATION_VECTOR: 14, BASE_TIMESTAMP: 5, TIMESTAMP_REBASE: 5}
REPORT_US = 100000              # ten readings a second
SILENT_S = 3.0                  # no reading for this long: the chip is started again
RETRY_S = 10.0


# ---- From the quaternion to the angles ----

def angles(i, j, k, real):
    """(heading, roll, pitch) in degrees of a board whose quaternion, in the east-north-up frame, is this."""
    n = math.sqrt(i * i + j * j + k * k + real * real)
    if n < 1e-6:
        raise ValueError("null quaternion")
    i, j, k, real = i / n, j / n, k / n, real / n
    # Where the X axis of the board points: east and north components, and how much up
    east, north, up = 1.0 - 2.0 * (j * j + k * k), 2.0 * (i * j + real * k), 2.0 * (i * k - real * j)
    hdg = math.degrees(math.atan2(east, north)) % 360.0
    pitch = math.degrees(math.asin(max(-1.0, min(1.0, up))))
    roll = math.degrees(math.atan2(2.0 * (real * i + j * k), 1.0 - 2.0 * (i * i + j * j)))
    return hdg, roll, pitch


class Mean:
    """The average of the readings of a second: headings as arrows, so that 359 and 1 give 0 and not 180."""

    def __init__(self):
        self.clear()

    def clear(self):
        self.n, self.s, self.c, self.roll, self.pitch, self.acc = 0, 0.0, 0.0, 0.0, 0.0, 3

    def add(self, hdg, roll, pitch, acc):
        r = math.radians(hdg)
        self.n += 1
        self.s += math.sin(r)
        self.c += math.cos(r)
        self.roll += roll
        self.pitch += pitch
        self.acc = min(self.acc, acc)       # the worst of the second

    def take(self):
        """(hdg, roll, pitch, acc) of the readings so far, or None without any; then starts again."""
        if not self.n:
            return None
        out = (math.degrees(math.atan2(self.s, self.c)) % 360.0, self.roll / self.n, self.pitch / self.n, self.acc)
        self.clear()
        return out


# ---- The chip's protocol ----

def packet(channel, seq, data):
    """An SHTP packet: length (header included), channel, sequence number, then the data."""
    return struct.pack("<HBB", len(data) + 4, channel, seq & 0xFF) + bytes(data)


def set_feature(report, interval_us):
    """Asks for a report every `interval_us` microseconds."""
    return struct.pack("<BBBHIII", SET_FEATURE, report, 0, 0, interval_us, 0, 0)


def calibrate_all(seq):
    """Turns on the self-calibration of accelerometer, gyroscope and magnetometer."""
    return bytes([COMMAND_REQUEST, seq & 0xFF, ME_CALIBRATE, 1, 1, 1, 0, 0, 0, 0, 0, 0])


def rotation_vectors(data):
    """The (i, j, k, real, acc) of every rotation vector in the data of a packet of channel 3."""
    out, at = [], 0
    while at < len(data):
        size = REPORT_BYTES.get(data[at])
        if size is None or at + size > len(data):
            break
        if data[at] == ROTATION_VECTOR:
            i, j, k, real = struct.unpack_from("<hhhh", data, at + 4)
            out.append((i / 16384.0, j / 16384.0, k / 16384.0, real / 16384.0, data[at + 2] & 0x03))
        at += size
    return out


class I2c:
    """The chip on /dev/i2c-<bus>: plain reads and writes, as the kernel gives them."""

    def __init__(self, bus, address):
        self.fd = os.open("/dev/i2c-%d" % bus, os.O_RDWR)
        try:
            fcntl.ioctl(self.fd, I2C_SLAVE, address)
        except OSError:
            os.close(self.fd)
            raise

    def read(self, n):
        return os.read(self.fd, n)

    def write(self, data):
        os.write(self.fd, data)

    def close(self):
        os.close(self.fd)


class Bno08x:
    """Starts the chip and reads its rotation vectors; `dev` has read(n), write(bytes) and close()."""

    def __init__(self, dev, sleep=time.sleep):
        self.dev = dev
        self.sleep = sleep
        self.seq = [0] * 6

    def send(self, channel, data):
        self.dev.write(packet(channel, self.seq[channel], data))
        self.seq[channel] = (self.seq[channel] + 1) & 0xFF

    def read(self):
        """One packet as (channel, data), or None when the chip has nothing to say."""
        head = self.dev.read(4)
        if len(head) < 4:
            return None
        size = struct.unpack_from("<H", head)[0] & 0x7FFF
        if size <= 4 or size == 0x7FFF:
            return None             # nothing, or the bus read as all ones: no chip answering
        # The chip sends the packet again from its header when it is read again
        whole = self.dev.read(size)
        if len(whole) < size or whole[2] > 5:
            return None
        return whole[2], whole[4:size]

    def start(self):
        """Resets the chip and asks for the rotation vector."""
        self.send(CH_EXE, [1])
        self.sleep(0.5)
        for _ in range(20):         # what it says after a reset is of no use here
            if self.read() is None:
                break
        self.send(CH_CONTROL, calibrate_all(0))
        self.sleep(0.05)
        self.send(CH_CONTROL, set_feature(ROTATION_VECTOR, REPORT_US))

    def readings(self):
        """The (hdg, roll, pitch, acc) waiting in the chip, oldest first."""
        out = []
        for _ in range(8):
            p = self.read()
            if p is None:
                break
            if p[0] != CH_REPORTS:
                continue
            for i, j, k, real, acc in rotation_vectors(p[1]):
                try:
                    out.append(angles(i, j, k, real) + (acc,))
                except ValueError:
                    pass
        return out


# ---- For the node ----

class ImuSource:
    """Reads the compass in its own thread and calls on_attitude(hdg, roll, pitch, acc) once a second."""

    def __init__(self, settings, on_attitude):
        self.s = settings
        self.on_attitude = on_attitude
        self.status = "none"
        if settings.get("source", "auto") in ("auto", "bno08x"):
            threading.Thread(target=self._run, name="imu", daemon=True).start()

    def _open(self):
        bus = int(self.s.get("bus", 1))
        wanted = self.s.get("address", "auto")
        last = None
        for address in (ADDRESSES if wanted == "auto" else (int(str(wanted), 0),)):
            dev = None
            try:
                dev = I2c(bus, address)
                chip = Bno08x(dev)
                chip.start()
                t0 = time.monotonic()
                while time.monotonic() - t0 < 2.0:
                    if chip.readings():
                        log.info("compass BNO08x on I2C bus %d at 0x%02X", bus, address)
                        return chip
                    time.sleep(0.05)
                last = RuntimeError("no BNO08x answering at 0x%02X" % address)
            except OSError as e:
                last = e
            if dev:
                dev.close()
        raise last

    def _run(self):
        # With "auto" a Raspberry that never had a compass says nothing; one that had it and lost it does
        quiet = self.s.get("source", "auto") == "auto"
        told = False
        offset = float(self.s.get("offset", 0.0) or 0.0)
        while True:
            chip = None
            try:
                chip = self._open()
                self.status, told, quiet = "BNO08x", False, False
                mean, last, sent = Mean(), time.monotonic(), time.monotonic()
                while True:
                    now = time.monotonic()
                    for hdg, roll, pitch, acc in chip.readings():
                        mean.add((hdg + offset) % 360.0, roll, pitch, acc)
                        last = now
                    if now - last > SILENT_S:
                        raise RuntimeError("the BNO08x went silent")
                    if now - sent >= 1.0:
                        sent = now
                        out = mean.take()
                        if out:
                            self.on_attitude(*out)
                    time.sleep(0.05)
            except (OSError, RuntimeError) as e:
                self.status = "none"
                if not told:
                    (log.debug if quiet else log.warning)("no compass: %s", e)
                    told = True
            finally:
                if chip:
                    try:
                        chip.dev.close()
                    except OSError:
                        pass
            time.sleep(RETRY_S)
