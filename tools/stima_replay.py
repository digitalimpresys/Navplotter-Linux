#!/usr/bin/env python3
"""Replays the recordings of the black box through the dead reckoning, to see how good it is.

    python3 tools/stima_replay.py 2026-11-11.jsonl.gz [more files...] [--every 600] [--outage 300] [--no-compass]

Every `every` seconds of a passage the GPS is taken away for `outage` seconds: the dead reckoning carries on alone
and, minute by minute, its position is compared with the true one the GPS recorded. For each outage the table shows
how far the estimate was and whether the true position was inside its 95% ellipse. With good numbers in
navplotter/stima.py the true position is inside about 95 times in 100, and the ellipse is no wider than it must be.
The headings of the compass, if the recording has them, are used as the node uses them; --no-compass leaves them
out, to see how much they help.
"""
import argparse
import gzip
import json
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from navplotter.stima import EARTH_M, Stima  # noqa: E402


def read(paths):
    """The gps and hdg lines of the files, in order of time."""
    rows = []
    for path in paths:
        opener = gzip.open if path.endswith(".gz") else open
        with opener(path, "rt", encoding="utf-8") as f:
            for line in f:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue        # the last line of a file cut by a power loss
                if (row.get("k") == "gps" and "lat" in row and "lon" in row) or (row.get("k") == "hdg" and "hdg" in row):
                    rows.append(row)
    rows.sort(key=lambda r: r["t"])
    return rows


def _offset(lat0, lon0, lat, lon):
    """East and north in metres from one position to another."""
    return (math.radians(lon - lon0) * EARTH_M * math.cos(math.radians(lat0)), math.radians(lat - lat0) * EARTH_M)


def inside(state, lat, lon):
    """Is the position inside the 95% ellipse of this `dr` state?"""
    e, n = _offset(state["lat"], state["lon"], lat, lon)
    th = math.radians(state["th"])
    along, across = e * math.sin(th) + n * math.cos(th), e * math.cos(th) - n * math.sin(th)
    return (along / max(state["a"], 1.0)) ** 2 + (across / max(state["b"], 1.0)) ** 2 <= 1.0


def replay(rows, every=600.0, outage=300.0, min_sog=1.0, max_min=30, compass=True):
    """A list of checks {start, after, error, a, inside}: one a minute of each outage, and one at its end."""
    stima = Stima(max_min)
    out = []
    since = None            # time of the first fix of the stretch with GPS
    dark = None             # start of the outage being simulated
    next_check = last_t = 0.0
    for row in rows:
        t = row["t"]
        if last_t and t - last_t > 60.0:
            # A hole in the recording (the boat was stopped, or the node off): start again
            stima, since, dark = Stima(max_min), None, None
        # Between one line and the next the node steps the filter once a second
        while last_t and last_t + 1.0 < t:
            last_t += 1.0
            stima.step(last_t)
        last_t = t
        if row["k"] == "hdg":
            if compass:
                stima.heading(t, row["hdg"])
            continue
        if dark is None:
            stima.gps(t, row["lat"], row["lon"], row.get("sog") or 0.0, row.get("cog"), row.get("hdop"), row.get("src", ""))
            since = t if since is None else since
            if t - since >= every and (row.get("sog") or 0.0) >= min_sog:
                dark, next_check = t, t + 60.0
            continue
        stima.step(t)
        state = stima.state(t)
        ended = t - dark >= outage or state["mode"] == "off"
        if state["mode"] == "dr" and (t >= next_check or ended):
            next_check = t + 60.0
            e, n = _offset(state["lat"], state["lon"], row["lat"], row["lon"])
            out.append({"start": dark, "after": round(t - dark), "error": round(math.hypot(e, n)), "a": state["a"],
                        "inside": inside(state, row["lat"], row["lon"])})
        if ended:
            stima.gps(t, row["lat"], row["lon"], row.get("sog") or 0.0, row.get("cog"), row.get("hdop"), row.get("src", ""))
            dark, since = None, t
    return out


def main():
    ap = argparse.ArgumentParser(description="Replay black box recordings through the dead reckoning")
    ap.add_argument("files", nargs="+", help="recordings of the black box (.jsonl or .jsonl.gz)")
    ap.add_argument("--every", type=float, default=600.0, help="seconds of GPS between two outages")
    ap.add_argument("--outage", type=float, default=300.0, help="seconds without GPS")
    ap.add_argument("--min-sog", type=float, default=1.0, help="outages start only above this speed in knots")
    ap.add_argument("--no-compass", action="store_true", help="do not use the headings of the compass")
    args = ap.parse_args()
    rows = read(args.files)
    gps, hdg = sum(1 for r in rows if r["k"] == "gps"), sum(1 for r in rows if r["k"] == "hdg")
    checks = replay(rows, args.every, args.outage, args.min_sog, compass=not args.no_compass)
    if not checks:
        print("%d GPS lines, no outage could be simulated: the recording is too short, or the boat was not moving" % gps)
        return
    print("%d GPS lines, %d compass lines%s, %d simulated outages" % (gps, hdg, " (not used)" if args.no_compass and hdg else "",
                                                                    len({c["start"] for c in checks})))
    print("  after   error   ellipse  inside")
    for c in checks:
        print("%5d s %6d m %7d m  %s" % (c["after"], c["error"], c["a"], "yes" if c["inside"] else "NO"))
    ok = sum(1 for c in checks if c["inside"])
    print("true position inside the ellipse: %d of %d (%.0f%%; 95%% is the aim)" % (ok, len(checks), 100.0 * ok / len(checks)))


if __name__ == "__main__":
    main()
