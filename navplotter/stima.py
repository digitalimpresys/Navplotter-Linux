"""Dead reckoning (stima): with the GPS alone (step 1), and with the compass when there is one.

A Kalman filter keeps the position and the velocity over the ground of the boat, with how uncertain they are.
While the GPS has a fix the filter runs in its shadow: it follows the GPS, smooths it and notices when the GPS
jumps. When the fix is lost the filter carries the boat on along its last course and speed, and the uncertainty
grows into an ellipse. After `max_min` minutes, or when the ellipse is wider than two miles, the estimate is
declared not reliable.

With the GPS alone the filter knows nothing of a turn made without it. With a compass (navplotter/imu.py) it does:
every second the velocity is turned by as much as the heading has turned. Only the change of the heading is used,
so what lies between heading and course (magnetic variation, a compass mounted askew, deviation, leeway) needs no
setting: it is in the velocity the GPS left. The speed stays the last one known, until there is a log (step 2).

The estimate never replaces the position of the node (Node.own): it is not transmitted, not sent as AIS and not
added to the track. It goes out only in the `dr` block of /api/state:

    mode    "gps" the fix is good and the filter follows it, "dr" no fix: this is the estimate,
            "off" no estimate (never had a fix, or too old or too wide to be trusted)
    lat, lon, sog (knots), cog (degrees)
    age     seconds since the last fix (null: never had one)
    a, b    half axes in metres of the ellipse that holds the boat 95 times in 100; th: the bearing of the long axis
    gap     metres between the GPS and the estimate (null without a fix)
    jump    the GPS has jumped away from the estimate and is not being followed
    hdg     the compass is steering the estimate: it follows the turns of the boat

All the numbers below are first guesses, to be tuned on real passages replayed from the black box
(tools/stima_replay.py).
"""
import math

KN = 0.514444               # one knot in m/s
EARTH_M = 6371000.0
FIX_S = 5.0                 # no fix for this long: the estimate takes over (the same limit as Own.fix)
MAX_HALF_AXIS_M = 2 * 1852.0
RECENTRE_M = 5000.0         # the flat chart of the filter is moved under the boat when it gets this far
# How much the boat may change its velocity by herself, as the spread of an acceleration (m2/s3): less along
# her course (speed changes slowly), more across it (the course wanders, and may change)
Q_ALONG, Q_ACROSS, Q_STOPPED = 0.0015, 0.0035, 0.0025
Q_ACROSS_HDG = 0.0008       # across the course when the compass follows the turns: leeway and current may still change
HDG_FRESH_S = 3.0           # a heading older than this is not used
STOPPED_MS = 0.25
GPS_SPEED_SD = 0.25         # m/s: a GPS measures speed better than position
JUMP_MIN_M = 50.0           # a GPS further than this from the estimate, and further than JUMP_SIGMA times what
JUMP_SIGMA = 5.0            # the filter expects, has jumped
JUMP_ACCEPT_S = 20.0        # a jump that lasts this long is taken as the truth: the filter starts again from it
CHI2_95 = 5.991             # 95% of a two-dimensional Gaussian


def _gps_sd(hdop):
    """Metres of uncertainty of a fix from its HDOP; receivers that give none are taken as fair."""
    if hdop is None or hdop <= 0 or hdop >= 50:
        return 8.0
    return max(3.0, min(hdop, 20.0) * 4.0)


class Stima:
    def __init__(self, max_min=30):
        self.max_s = max(1.0, float(max_min)) * 60.0
        self.ready = False          # has a state
        self.expired = False        # had one, now too old or too wide
        self.x = [0.0, 0.0, 0.0, 0.0]       # east, north (m from lat0, lon0), speed east, speed north (m/s)
        self.p = [[0.0] * 4 for _ in range(4)]
        self.lat0 = self.lon0 = 0.0
        self.t = 0.0                # time of the state
        self.fix_time = None        # time of the last fix received, followed or not
        self.gps_lat = self.gps_lon = 0.0
        self.jump = False
        self.jump_since = 0.0
        self.hdg = None             # the last heading of the compass, and when it came
        self.hdg_time = -1e9
        self.hdg_ref = None         # the heading the velocity has been turned up to

    # ---- The flat chart around lat0, lon0 ----

    def _to_en(self, lat, lon):
        return (math.radians(lon - self.lon0) * EARTH_M * math.cos(math.radians(self.lat0)),
                math.radians(lat - self.lat0) * EARTH_M)

    def _to_ll(self, e, n):
        return (self.lat0 + math.degrees(n / EARTH_M),
                self.lon0 + math.degrees(e / (EARTH_M * math.cos(math.radians(self.lat0)))))

    def position(self):
        return self._to_ll(self.x[0], self.x[1])

    def _recentre(self):
        if math.hypot(self.x[0], self.x[1]) > RECENTRE_M:
            self.lat0, self.lon0 = self.position()
            self.x[0] = self.x[1] = 0.0

    # ---- The filter ----

    def _start(self, now, lat, lon, sog, cog, sd):
        self.lat0, self.lon0 = lat, lon
        moving = cog is not None and sog * KN >= STOPPED_MS
        v, r = sog * KN, math.radians(cog or 0.0)
        self.x = [0.0, 0.0, v * math.sin(r) if moving else 0.0, v * math.cos(r) if moving else 0.0]
        vv = GPS_SPEED_SD ** 2 if moving else 1.0
        self.p = [[sd * sd, 0, 0, 0], [0, sd * sd, 0, 0], [0, 0, vv, 0], [0, 0, 0, vv]]
        self.t = now
        self.ready, self.expired, self.jump = True, False, False
        self.hdg_ref = None

    def steered(self, now):
        """Is there a heading fresh enough to follow?"""
        return self.hdg is not None and now - self.hdg_time < HDG_FRESH_S

    def _turn(self, degrees):
        """Turns the velocity, and what is known about it, clockwise."""
        c, s = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
        x, p = self.x, self.p
        x[2], x[3] = x[2] * c + x[3] * s, -x[2] * s + x[3] * c
        for j in range(4):
            p[2][j], p[3][j] = p[2][j] * c + p[3][j] * s, -p[2][j] * s + p[3][j] * c
        for i in range(4):
            p[i][2], p[i][3] = p[i][2] * c + p[i][3] * s, -p[i][2] * s + p[i][3] * c

    def _predict(self, now):
        dt = now - self.t
        if dt <= 0:
            return
        self.t = now
        x, p = self.x, self.p
        steered = self.steered(now)
        if not steered:
            self.hdg_ref = None     # a turn made meanwhile is lost
        elif self.hdg_ref is None:
            self.hdg_ref = self.hdg
        else:
            turn = (self.hdg - self.hdg_ref + 180.0) % 360.0 - 180.0
            self.hdg_ref = self.hdg
            if turn:
                self._turn(turn)
        x[0] += x[2] * dt
        x[1] += x[3] * dt
        # P = F P F' with F = [[I, dt I], [0, I]]
        for i in (0, 1):
            for j in range(4):
                p[i][j] += dt * p[i + 2][j]
        for j in (0, 1):
            for i in range(4):
                p[i][j] += dt * p[i][j + 2]
        # ... + Q: an acceleration of spread qa along the course and qc across it
        speed = math.hypot(x[2], x[3])
        if speed >= STOPPED_MS:
            ue, un = x[2] / speed, x[3] / speed
            qc = Q_ACROSS_HDG if steered else Q_ACROSS
            a = [[Q_ALONG * ue * ue + qc * un * un, (Q_ALONG - qc) * ue * un],
                 [(Q_ALONG - qc) * ue * un, Q_ALONG * un * un + qc * ue * ue]]
        else:
            a = [[Q_STOPPED, 0.0], [0.0, Q_STOPPED]]
        d3, d2 = dt ** 3 / 3.0, dt ** 2 / 2.0
        for i in (0, 1):
            for j in (0, 1):
                p[i][j] += a[i][j] * d3
                p[i][j + 2] += a[i][j] * d2
                p[i + 2][j] += a[i][j] * d2
                p[i + 2][j + 2] += a[i][j] * dt
        self._recentre()

    def _innovation(self, k, z, sd):
        """For a measure z of the two states k and k+1: the difference y and the inverse of its covariance."""
        p = self.p
        y = (z[0] - self.x[k], z[1] - self.x[k + 1])
        s00, s01, s11 = p[k][k] + sd * sd, p[k][k + 1], p[k + 1][k + 1] + sd * sd
        det = s00 * s11 - s01 * s01
        return y, (s11 / det, -s01 / det, s00 / det)

    def _update(self, k, y, si):
        p = self.p
        # K = P H' S^-1 (4 x 2), then x += K y and P -= K H P
        gain = [(p[i][k] * si[0] + p[i][k + 1] * si[1], p[i][k] * si[1] + p[i][k + 1] * si[2]) for i in range(4)]
        for i in range(4):
            self.x[i] += gain[i][0] * y[0] + gain[i][1] * y[1]
        rows = ([p[k][j] for j in range(4)], [p[k + 1][j] for j in range(4)])
        for i in range(4):
            for j in range(4):
                p[i][j] -= gain[i][0] * rows[0][j] + gain[i][1] * rows[1][j]
        for i in range(4):          # rounding must not make it lopsided
            for j in range(i):
                p[i][j] = p[j][i] = (p[i][j] + p[j][i]) / 2.0

    # ---- From the node ----

    def gps(self, now, lat, lon, sog, cog, hdop=None, source=""):
        """A fix: `sog` in knots, `cog` in degrees or None when the receiver has none."""
        sog = sog or 0.0
        sd = _gps_sd(hdop)
        # After a stretch without fixes the filter was only guessing: the GPS that comes back is believed at once,
        # however far it is. A jump is a GPS that moves away while it is being followed.
        alone = self.fix_time is not None and now - self.fix_time >= FIX_S
        self.fix_time = now
        self.gps_lat, self.gps_lon = lat, lon
        if not self.ready or self.expired or alone:
            self._start(now, lat, lon, sog, cog, sd)
            return
        self._predict(now)
        z = self._to_en(lat, lon)
        y, si = self._innovation(0, z, sd)
        far = math.hypot(y[0], y[1])
        sigmas = math.sqrt(max(0.0, y[0] * (si[0] * y[0] + si[1] * y[1]) + y[1] * (si[1] * y[0] + si[2] * y[1])))
        if far > JUMP_MIN_M and sigmas > JUMP_SIGMA:
            if not self.jump:
                self.jump, self.jump_since = True, now
            elif now - self.jump_since >= JUMP_ACCEPT_S:
                self._start(now, lat, lon, sog, cog, sd)    # it was the filter that was wrong
            return
        self.jump = False
        self._update(0, y, si)
        # The speed of the GPS: a course when moving; when stopped, no speed (Signal K may just not give one)
        if cog is not None and sog * KN >= STOPPED_MS:
            r = math.radians(cog)
            y, si = self._innovation(2, (sog * KN * math.sin(r), sog * KN * math.cos(r)), GPS_SPEED_SD)
            self._update(2, y, si)
        elif sog * KN < STOPPED_MS and source != "signalk":
            y, si = self._innovation(2, (0.0, 0.0), 0.3 + sog * KN)
            self._update(2, y, si)

    def heading(self, now, hdg):
        """The heading of the compass, in degrees; magnetic or true, mounted straight or not: only its changes count."""
        self.hdg, self.hdg_time = hdg % 360.0, now

    def step(self, now):
        """Once a second: carries the estimate on, and gives it up when it is too old or too wide."""
        if not self.ready or self.expired:
            return
        self._predict(now)
        if now - self.fix_time >= FIX_S and (now - self.fix_time > self.max_s or self.ellipse()[0] > MAX_HALF_AXIS_M):
            self.expired = True

    # ---- What comes out ----

    def ellipse(self):
        """Half axes in metres of the 95% ellipse and the bearing of the long one (0-180 degrees from north)."""
        pee, pen, pnn = self.p[0][0], self.p[0][1], self.p[1][1]
        mid, half = (pee + pnn) / 2.0, math.hypot((pee - pnn) / 2.0, pen)
        a = math.sqrt(CHI2_95 * max(0.0, mid + half))
        b = math.sqrt(CHI2_95 * max(0.0, mid - half))
        east = 0.5 * math.atan2(2.0 * pen, pee - pnn)       # angle of the long axis from east, anticlockwise
        return a, b, (90.0 - math.degrees(east)) % 180.0

    def state(self, now):
        if not self.ready:
            return {"mode": "off", "age": None}
        age = max(0.0, now - self.fix_time)
        if self.expired:
            return {"mode": "off", "age": int(age)}
        fix = age < FIX_S
        lat, lon = self.position()
        a, b, th = self.ellipse()
        speed = math.hypot(self.x[2], self.x[3])
        gap = None
        if fix:
            e, n = self._to_en(self.gps_lat, self.gps_lon)
            gap = round(math.hypot(e - self.x[0], n - self.x[1]))
        return {"mode": "gps" if fix else "dr", "lat": round(lat, 7), "lon": round(lon, 7),
                "sog": round(speed / KN, 2), "cog": round(math.degrees(math.atan2(self.x[2], self.x[3])) % 360.0, 1),
                "age": int(age), "a": round(a), "b": round(b), "th": round(th), "gap": gap, "jump": self.jump,
                "hdg": self.steered(now)}
