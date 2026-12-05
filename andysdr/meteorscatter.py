"""Meteor scatter: counts the pings of the French GRAVES space radar (143.050 MHz) reflected off meteor trails.

Tuned to 143.049 MHz USB the radar's carrier is a 1 kHz tone, normally inaudible from the UK; for the fraction of a
second a meteor's ionised trail reflects it, a ping appears near 1 kHz (moved a little by the trail's Doppler).
Each 0.1 s of audio is turned into a spectrum; a ping is a narrow peak in 600-1400 Hz standing 10 dB above that
band's noise.  Pings are counted per hour and kept in a daily spreadsheet; counts climb during meteor showers
(Geminids mid December, Quadrantids early January, Perseids mid August) and every morning around dawn.
"""
import csv
import os
import time

import numpy as np

GRAVES_HZ = 143050000
TUNE_RANGE = (143040000, 143060000)
FS = 48000
FRAME = 4800                    # 0.1 s
SEG = 1200                      # averaged in four pieces (40 Hz wide bins) so noise alone cannot look like a ping
BAND = (600.0, 1400.0)
START_DB = 10.0
END_DB = 6.0
MAX_PING_S = 60.0               # longer than this is not a meteor (a carrier, interference)


def active(freq, mode):
    return TUNE_RANGE[0] <= freq <= TUNE_RANGE[1] and mode in ("USB", "CW")


class MeteorCounter:
    def __init__(self, folder=None, clock=time.time):
        self.folder = folder
        self.clock = clock
        self.buf = np.zeros(0, dtype=np.float32)
        self.win = np.hanning(SEG)
        f = np.fft.rfftfreq(SEG, 1 / FS)
        self.band = (f >= BAND[0]) & (f <= BAND[1])
        self.freqs = f[self.band]
        self.ping = None              # (start, peak snr, peak freq) while one is going on
        self.times = []               # start times of pings in the last 24 h
        self.last = None

    def reset_audio(self):
        self.buf = np.zeros(0, dtype=np.float32)
        self.ping = None

    def feed(self, audio, freq):
        """48 kHz USB audio while tuned to GRAVES.  Returns finished pings (dicts)."""
        self.buf = np.concatenate((self.buf, np.asarray(audio, dtype=np.float32)))
        out = []
        while len(self.buf) >= FRAME:
            x, self.buf = self.buf[:FRAME], self.buf[FRAME:]
            segs = (x - np.mean(x)).reshape(FRAME // SEG, SEG) * self.win
            p = np.mean(np.abs(np.fft.rfft(segs, axis=1)) ** 2, axis=0)
            band = p[self.band]
            noise = float(np.median(band)) + 1e-20
            k = int(np.argmax(band))
            snr = 10 * np.log10(band[k] / noise)
            now = self.clock()
            if self.ping is None:
                if snr >= START_DB:
                    self.ping = [now, snr, float(self.freqs[k])]
            elif snr >= END_DB:
                if snr > self.ping[1]:
                    self.ping[1], self.ping[2] = snr, float(self.freqs[k])
            else:
                done = self._end(now, freq)
                if done:
                    out.append(done)
        return out

    def _end(self, now, freq):
        start, snr, pf = self.ping
        self.ping = None
        dur = now - start
        if dur > MAX_PING_S:
            return None
        self.times = [t for t in self.times if now - t < 86400] + [start]
        doppler = pf - (GRAVES_HZ - freq)              # where the tone was against where the carrier should be
        p = {"t": start, "secs": round(max(dur, 0.1), 1), "snr": round(float(snr), 1), "doppler": int(round(doppler))}
        self.last = p
        self._save(p)
        return p

    def counts(self):
        now = self.clock()
        lt = time.localtime(now)
        midnight = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
        return {"hour": sum(1 for t in self.times if now - t < 3600),
                "today": sum(1 for t in self.times if t >= midnight),
                "last": self.last}

    def hourly(self, hours=24):
        """Pings in each of the last `hours` clock hours, oldest first: [(hour start epoch, count), ...]."""
        now = self.clock()
        top = int(now // 3600) * 3600
        out = []
        for k in range(hours - 1, -1, -1):
            h0 = top - k * 3600
            out.append((h0, sum(1 for t in self.times if h0 <= t < h0 + 3600)))
        return out

    def _save(self, p):
        if not self.folder:
            return
        try:
            os.makedirs(self.folder, exist_ok=True)
            path = os.path.join(self.folder, time.strftime("meteors_%Y-%m-%d.csv", time.localtime(p["t"])))
            new = not os.path.exists(path)
            with open(path, "a", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                if new:
                    w.writerow(["time", "seconds", "strength dB", "doppler Hz"])
                w.writerow([time.strftime("%H:%M:%S", time.localtime(p["t"])), p["secs"], p["snr"], p["doppler"]])
        except OSError:
            pass
