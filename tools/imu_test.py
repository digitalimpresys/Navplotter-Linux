#!/usr/bin/env python3
"""Shows what the compass (BNO08x) reads, once a second: to check the wiring and the mounting.

    sudo python3 tools/imu_test.py [--bus 1] [--address 0x4B]

Stop the node first (sudo systemctl stop navplotter): the chip talks to one program at a time.
- Turn the board clockwise, seen from above: the heading must grow.
- Point its X arrow to the north: the heading must read about 0 (if it reads about 90, 180 or 270 put the
  difference, with the minus sign, in "imu": {"offset": ...} of the settings).
- "cal" goes from 0 to 3 while the chip calibrates itself: turn the board slowly a few times.
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from navplotter.imu import ADDRESSES, Bno08x, I2c, Mean  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description="Show the readings of the BNO08x compass")
    ap.add_argument("--bus", type=int, default=1)
    ap.add_argument("--address", default="auto", help="0x4A, 0x4B or auto")
    args = ap.parse_args()
    chip = None
    for address in (ADDRESSES if args.address == "auto" else (int(args.address, 0),)):
        try:
            dev = I2c(args.bus, address)
        except OSError as e:
            print("I2C bus %d, address 0x%02X: %s" % (args.bus, address, e))
            continue
        chip, found = Bno08x(dev), False
        try:
            chip.start()
            t0 = time.monotonic()
            while not found and time.monotonic() - t0 < 2.0:
                found = bool(chip.readings())
                time.sleep(0.05)
        except OSError as e:
            print("address 0x%02X: %s" % (address, e))
        if found:
            print("BNO08x found at 0x%02X" % address)
            break
        dev.close()
        chip = None
    if chip is None:
        print("No BNO08x found. Check the four wires, that I2C is on (ls /dev/i2c-*) and that the bus runs at 400 kHz"
              " (dtparam=i2c_arm_baudrate=400000 in /boot/firmware/config.txt, then reboot).")
        sys.exit(1)
    mean, sent = Mean(), time.monotonic()
    while True:
        for hdg, roll, pitch, acc in chip.readings():
            mean.add(hdg, roll, pitch, acc)
        if time.monotonic() - sent >= 1.0:
            sent = time.monotonic()
            out = mean.take()
            print("no readings" if out is None else "heading %5.1f M   roll %+6.1f   pitch %+6.1f   cal %d/3" % out)
        time.sleep(0.05)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
