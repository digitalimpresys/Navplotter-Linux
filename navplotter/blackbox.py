"""The black box: every raw reading of the boat, as it comes, one JSON object per line.

One file a day in <data_dir>/log (2026-11-11.jsonl, by the UTC date of the Raspberry's clock). The days already
closed are compressed (.jsonl.gz) and those older than `keep_days` are deleted. Each line has the time `t` (seconds
since 1970, by the Raspberry's clock), the kind `k` and the values of that kind:

    gps     lat, lon, sog (knots), cog (degrees or null), sats, hdop, src, utc (the GPS's own time)
    dr      the dead reckoning of navplotter.stima, every ten seconds, to compare it with the GPS afterwards
    hdg     the compass (navplotter.imu), once a second: hdg (magnetic), roll, pitch, acc (calibration, 0-3)
    stw, dpt, wind, pilot, fix          log, depth, wind, autopilot and positions entered by hand:
                                        nothing writes them yet, they are for the instruments to come

Nothing is filtered: the recordings are for replaying real passages at home, to try and to tune the dead reckoning.
"""
import datetime
import gzip
import json
import logging
import os
import shutil
import time
import zipfile

log = logging.getLogger("navplotter.blackbox")

FLUSH_S = 10.0          # lines wait in memory this long, to spare the SD card
STOPPED_EVERY_S = 60.0  # a boat that does not move is recorded once a minute
KINDS_ONCE_A_SECOND = ("gps", "hdg")


class BlackBox:
    def __init__(self, folder, keep_days=30, clock=time.time):
        self.folder = folder
        self.keep_days = max(1, int(keep_days))
        self.clock = clock
        self.day = None
        self.file = None
        self.last_flush = clock()
        self.last = {}          # kind -> time of its last line
        os.makedirs(folder, exist_ok=True)
        self._tidy(self._today())

    # ---- Writing ----

    def write(self, kind, moving=True, **values):
        """One line. `moving` False thins the kinds that come every second down to one a minute."""
        now = self.clock()
        if kind in KINDS_ONCE_A_SECOND:
            every = 0.9 if moving else STOPPED_EVERY_S
            if now - self.last.get(kind, -1e9) < every:
                return False
        self.last[kind] = now
        line = {"t": round(now, 2), "k": kind}
        line.update(values)
        try:
            self._open(now).write(json.dumps(line, separators=(",", ":")) + "\n")
        except OSError as e:
            log.warning("black box not written: %s", e)
            return False
        return True

    def tick(self):
        """Called once a second: writes to the card what waits in memory."""
        now = self.clock()
        if self.file and now - self.last_flush >= FLUSH_S:
            self.flush()

    def flush(self):
        self.last_flush = self.clock()
        if self.file:
            try:
                self.file.flush()
            except OSError as e:
                log.warning("black box not written: %s", e)

    def close(self):
        if self.file:
            try:
                self.file.close()
            except OSError:
                pass
            self.file = None

    def _today(self, now=None):
        return datetime.datetime.fromtimestamp(self.clock() if now is None else now, datetime.timezone.utc).strftime("%Y-%m-%d")

    def _open(self, now):
        day = self._today(now)
        if day != self.day or self.file is None:
            self.close()
            self.day = day
            self._tidy(day)
            self.file = open(os.path.join(self.folder, day + ".jsonl"), "a", encoding="utf-8")
        return self.file

    # ---- Old days: compressed, then deleted ----

    def _tidy(self, today):
        try:
            names = sorted(os.listdir(self.folder))
        except OSError:
            return
        oldest = (datetime.date.fromisoformat(today) - datetime.timedelta(days=self.keep_days - 1)).isoformat()
        for name in names:
            path = os.path.join(self.folder, name)
            day = name[:10]
            if name.endswith(".tmp"):
                self._remove(path)      # a compression or a download cut short
                continue
            if not (name.endswith(".jsonl") or name.endswith(".jsonl.gz")) or len(day) != 10:
                continue
            if day < oldest:
                self._remove(path)
            elif name.endswith(".jsonl") and day != today:
                try:
                    with open(path, "rb") as src, gzip.open(path + ".gz.tmp", "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    os.replace(path + ".gz.tmp", path + ".gz")
                    os.remove(path)
                except OSError as e:
                    log.warning("black box: %s not compressed: %s", name, e)

    @staticmethod
    def _remove(path):
        try:
            os.remove(path)
        except OSError:
            pass

    # ---- For the web app ----

    def files(self):
        out = []
        try:
            for name in sorted(os.listdir(self.folder)):
                if name.endswith(".jsonl") or name.endswith(".jsonl.gz"):
                    out.append((name, os.path.getsize(os.path.join(self.folder, name))))
        except OSError:
            pass
        return out

    def state_json(self):
        files = self.files()
        return {"days": len(files), "bytes": sum(size for _, size in files), "keepDays": self.keep_days}

    def zip_to(self, path):
        """All the recordings in one zip at `path` (a name or an open file); returns how many files went in.

        The caller flushes first, with the lock of the node: the line being written belongs to another thread.
        """
        files = self.files()
        with zipfile.ZipFile(path, "w") as z:
            for name, _ in files:
                # The closed days are already compressed
                kind = zipfile.ZIP_STORED if name.endswith(".gz") else zipfile.ZIP_DEFLATED
                z.write(os.path.join(self.folder, name), name, compress_type=kind)
        return len(files)
