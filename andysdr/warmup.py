"""Cold-start frequency drift: an SDR's reference oscillator moves while it warms up, and at L-band (1.5 GHz) even a
fraction of a ppm is a few kHz - enough to stop a narrow decoder (STD-C, AERO) locking for the first 10-15 minutes.

This learns, per receiver, how far off the carrier sits at each minute after the dongle is opened, and predicts the
correction to pre-apply so a decoder locks quickly after a restart.  Samples are stored as ppm (offset_hz / carrier),
so the same curve works on any band.
"""
import json
import logging
import os
import time

log = logging.getLogger("andysdr.warmup")

WARM_S = 20 * 60            # treat the first 20 minutes after a dongle opens as "warming up"
BUCKET = 60                 # one sample bucket per minute since open
MIN_SAMPLES = 3             # need this many days/sessions before a bucket's average is trusted
MAX_PPM = 15.0             # ignore wild readings (a real warm-up drift is well under this)


class WarmupLog:
    def __init__(self, path):
        self.path = path
        self.dev_open = {}                       # dev key -> time it was opened
        self.data = {}                           # dev key -> {bucket index: [ppm samples]}
        try:
            with open(path, encoding="utf-8") as f:
                self.data = json.load(f)
        except (OSError, ValueError):
            self.data = {}

    def opened(self, key):
        self.dev_open[key] = time.time()

    def age(self, key):
        t = self.dev_open.get(key)
        return None if t is None else time.time() - t

    def warming(self, key):
        a = self.age(key)
        return a is not None and a < WARM_S

    def record(self, key, freq_hz, off_hz):
        """A measured carrier offset (Hz) at this moment: store it as ppm against the warm-up clock."""
        a = self.age(key)
        if a is None or a >= WARM_S or not freq_hz:
            return
        ppm = off_hz / freq_hz * 1e6
        if abs(ppm) > MAX_PPM:
            return
        b = str(int(a // BUCKET))
        d = self.data.setdefault(key, {})
        lst = d.setdefault(b, [])
        lst.append(round(ppm, 3))
        del lst[:-8]                             # keep the last 8 sessions per minute bucket
        self._save()

    def predict_ppm(self, key, age=None):
        """Expected drift (ppm) for this receiver at its current warm-up age, or 0 if not enough history."""
        a = self.age(key) if age is None else age
        if a is None or a >= WARM_S:
            return 0.0
        d = self.data.get(key)
        if not d:
            return 0.0
        b = int(a // BUCKET)
        for bucket in (b, b - 1, b + 1):         # this minute, or a neighbour if it is empty
            lst = d.get(str(bucket))
            if lst and len(lst) >= MIN_SAMPLES:
                s = sorted(lst)
                return s[len(s) // 2]            # median
        return 0.0

    def curve(self, key):
        """[(minute, median ppm, n), ...] for display."""
        d = self.data.get(key) or {}
        out = []
        for b, lst in sorted(d.items(), key=lambda kv: int(kv[0])):
            if lst:
                s = sorted(lst)
                out.append((int(b), round(s[len(s) // 2], 2), len(lst)))
        return out

    def _save(self):
        try:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f)
            os.replace(tmp, self.path)
        except OSError:
            log.debug("could not save the warm-up profile")
