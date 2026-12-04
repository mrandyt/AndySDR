"""Day-and-night propagation log: how many different stations were heard on each band, hour by hour (UTC),
from the FT8, FT4 and WSPR decodes - plus the furthest one.  Kept for 14 days in propagation.json.

The Propagation page draws it as a band-by-hour chart: the high bands light up around midday, 40 and 80 m at night.
"""
import json
import os
import threading
import time

from .config import data_dir

KEEP_DAYS = 14
BANDS = [("160m", 1.8e6, 2.0e6), ("80m", 3.5e6, 3.8e6), ("60m", 5.25e6, 5.41e6), ("40m", 7.0e6, 7.2e6),
         ("30m", 10.1e6, 10.15e6), ("20m", 14.0e6, 14.35e6), ("17m", 18.068e6, 18.168e6), ("15m", 21.0e6, 21.45e6),
         ("12m", 24.89e6, 24.99e6), ("10m", 28.0e6, 29.7e6), ("6m", 50.0e6, 52.0e6), ("4m", 70.0e6, 70.5e6),
         ("2m", 144.0e6, 146.0e6)]


def band_of(hz):
    if not hz:
        return None
    for name, lo, hi in BANDS:
        if lo <= hz <= hi:
            return name
    return None


class PropLog:
    def __init__(self, path=None):
        self.path = path or os.path.join(data_dir(), "propagation.json")
        self.lock = threading.Lock()
        self.data = {}           # "YYYY-MM-DD" -> {"HH": {band: {"calls": [..], "far": km, "farcall": c, "modes": {}}}}
        self.dirty = 0.0
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                self.data = json.load(f)
        except (OSError, ValueError):
            pass

    def add(self, m, now=None):
        """One decoded FT8 / FT4 / WSPR message (dict with call, rf, proto, km)."""
        band, call = band_of(m.get("rf")), m.get("call")
        if not band or not call:
            return
        now = now or time.time()
        day, hour = time.strftime("%Y-%m-%d", time.gmtime(now)), time.strftime("%H", time.gmtime(now))
        with self.lock:
            cell = self.data.setdefault(day, {}).setdefault(hour, {}).setdefault(band, {"calls": [], "far": 0, "farcall": "", "modes": {}})
            if call not in cell["calls"]:
                cell["calls"].append(call)
            mode = m.get("proto") or "FT8"
            cell["modes"][mode] = cell["modes"].get(mode, 0) + 1
            km = m.get("km")
            if km is not None and km > cell["far"]:
                cell["far"], cell["farcall"] = int(km), call
            for d in sorted(self.data)[:-KEEP_DAYS]:
                self.data.pop(d, None)
            self.dirty = self.dirty or now

    def save(self, force=False):
        """Written at most once a minute (and on exit)."""
        with self.lock:
            if not self.dirty or (not force and time.time() - self.dirty < 60):
                return
            self.dirty = 0.0
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, separators=(",", ":"))
            os.replace(tmp, self.path)

    def view(self, days=2):
        """{"days": [day, ...], "bands": [...], "grid": {day: {hour: {band: {"n", "far", "farcall", "modes"}}}}}"""
        with self.lock:
            keep = sorted(self.data)[-days:]
            grid = {d: {h: {b: {"n": len(c["calls"]), "far": c["far"], "farcall": c["farcall"], "modes": c["modes"]}
                            for b, c in hrs.items()} for h, hrs in self.data[d].items()} for d in keep}
        return {"days": keep, "bands": [b[0] for b in BANDS], "grid": grid}
