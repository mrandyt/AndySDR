"""FT8 when the radio is idle: listen on the band that is open at this time of day, and move on if it is quiet.

UK winter pattern (UTC): the high bands (10-17 m) are open around midday, 20 m from mid-morning into the evening,
40 m and 80 m after dark.  Each hour has a list of bands, best first; after HOP_EVERY_S on a band with fewer than
QUIET_MSGS decodes the hopper tries the next one in the list, and at the start of a new list it goes back to its top.
On a band that is open it alternates: 15 minutes of FT8, then 15 minutes of WSPR (beacons, often milliwatts, so a
fair test of how far the band reaches), then FT8 again - both feed the Propagation chart.
"""
from .wspr import DIALS as WSPR_DIALS
BANDS = {"160m": 1840000, "80m": 3573000, "40m": 7074000, "30m": 10136000, "20m": 14074000, "17m": 18100000,
         "15m": 21074000, "12m": 24915000, "10m": 28074000}

PLAN = [  # (from UTC hour, to UTC hour exclusive, bands best first)
    (0, 7, ["80m", "40m", "30m"]),
    (7, 9, ["40m", "30m", "20m"]),
    (9, 14, ["10m", "12m", "15m", "17m", "20m"]),
    (14, 16, ["15m", "17m", "20m", "10m"]),
    (16, 20, ["20m", "30m", "40m"]),
    (20, 24, ["40m", "80m", "30m"]),
]
HOP_EVERY_S = 15 * 60
QUIET_MSGS = 5


def plan_for(hour):
    for a, b, bands in PLAN:
        if a <= hour < b:
            return bands
    return PLAN[0][2]


class Hopper:
    def __init__(self):
        self.on = False
        self.list = None
        self.idx = 0
        self.band = None
        self.since = 0.0
        self.count = 0
        self.mode = "ft8"

    def start(self, hour, now):
        """Begin hopping: the first band for this hour.  Returns (band name, dial frequency)."""
        self.on, self.list, self.idx = True, plan_for(hour), 0
        return self._go(now)

    def stop(self):
        self.on = False

    def heard(self):
        self.count += 1

    def _go(self, now, mode="ft8"):
        self.band = self.list[self.idx % len(self.list)]
        self.mode = mode
        self.since, self.count = now, 0
        return self.band, (WSPR_DIALS[self.band] if mode == "wspr" else BANDS[self.band]), mode

    def tick(self, hour, now):
        """Once a minute while hopping. Returns (band, freq) when it is time to move, else None."""
        if not self.on:
            return None
        bands = plan_for(hour)
        if bands is not self.list:                     # a new part of the day: start at its best band
            self.list, self.idx = bands, 0
            if self.band != bands[0]:
                return self._go(now)
            self.since, self.count = now, 0
            return None
        if now - self.since >= HOP_EVERY_S:
            if self.count < QUIET_MSGS and self.mode == "ft8":     # quiet on FT8: try the next band
                self.idx += 1
                nxt = self.list[self.idx % len(self.list)]
                if nxt != self.band:
                    return self._go(now)
            if self.band in WSPR_DIALS:                             # open band: take turns, FT8 then WSPR
                return self._go(now, "wspr" if self.mode == "ft8" else "ft8")
            self.since, self.count = now, 0
        return None
