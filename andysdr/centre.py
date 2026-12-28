"""The Centre button: tuned close to a signal, press it and the tuning moves onto the middle of the signal (27 Dec, Andy:
"works on every band, when im close to a frq i press and it centers on carrier").

About one second of the 240 kS/s stream round the tuned frequency is collected and its spectrum searched for the *nearest*
signal, not the strongest: at 6 MS/s one pixel of the waterfall is about 4 kHz, so a click lands near the signal that was
meant, and a stronger neighbour must not steal it.

* AM, USB, LSB and CW: the carrier is a single steady line, and that line is what is wanted.  Speech in SSB has no carrier,
  so nothing is found there and nothing moves.
* FM and digital: the middle of the power, because the carrier itself comes and goes with the modulation.
* Broadcast FM: a station is wider than the search, so the wide spectrum is used and the answer is put on the 50 kHz raster.
"""
import logging
import threading

import numpy as np
from scipy import signal

log = logging.getLogger("andysdr.centre")

RATE = 240000
SECS = 1.0
SPAN = {"CW": 3000.0, "USB": 6000.0, "LSB": 6000.0, "AM": 6000.0, "NFM": 15000.0, "FM": 15000.0, "DIG": 15000.0, "DIG25": 20000.0}
LINE_MODES = ("AM", "USB", "LSB", "CW")
# these decoders need the exact dial frequency, or take a whole slice: moving the tuning would stop them working
FIXED = ("ft8", "wspr", "rtty", "wefax", "sstv", "hfdl", "navtex", "adsb", "ais", "goes", "metop", "lrpt", "meshsdr", "ism", "funcube", "satpkt")
LINE_DB, HUMP_DB = 12.0, 4.0


def _line(iq, span, dc_hz):
    n = len(iq)
    nper = 1 << int(np.log2(max(1024, n // 4)))
    f, p = signal.welch(iq, RATE, window="blackmanharris", nperseg=nper, return_onesided=False, detrend=False)
    f, p = np.fft.fftshift(f), np.fft.fftshift(p)
    df = RATE / nper
    keep = np.abs(f) <= span + 3000
    f, p = f[keep], p[keep]
    if dc_hz is not None:
        p[np.abs(f - dc_hz) < 30 + 4 * df] = np.median(p)
    w = max(9, int(400 / df) | 1)
    local = signal.medfilt(p, w)                                   # what is round about it: noise, or the programme's own sound
    db = 10 * np.log10(p / np.maximum(local, 1e-30))
    pk, _ = signal.find_peaks(db, height=LINE_DB)
    pk = pk[np.abs(f[pk]) <= span]
    if not len(pk):
        return None
    near = pk[np.argmin(np.abs(f[pk]))]
    group = pk[np.abs(f[pk] - f[near]) <= 3000]                    # a tone in the sound is a line too: the carrier is the strong one
    k = group[np.argmax(p[group])]
    y = np.log(np.maximum(p[max(0, k - 1):k + 2], 1e-30))
    frac = 0.0
    if len(y) == 3 and (y[0] - 2 * y[1] + y[2]) < 0:
        frac = float(np.clip(0.5 * (y[0] - y[2]) / (y[0] - 2 * y[1] + y[2]), -0.5, 0.5))
    return float(f[k] + frac * df), float(db[k])


def _hump(f, p, span, smooth_hz, max_w, dc_hz=None, hump_db=HUMP_DB):
    df = float(f[1] - f[0])
    p = np.array(p, dtype=float)
    floor_p = float(np.median(p))
    if dc_hz is not None:
        p[np.abs(f - dc_hz) < 150 + 2 * df] = floor_p
    w = max(1, int(round(smooth_hz / df)))
    s = np.convolve(p, np.ones(w) / w, mode="same")
    floor = float(np.median(s))
    zone = np.abs(f) <= span
    if floor <= 0 or not zone.any():
        return None
    top = float(s[zone].max())
    need = max(floor * 10 ** (hump_db / 10), top * 10 ** -2.5)     # the splash beside a very strong signal is not a signal
    ok = np.flatnonzero((s >= need) & zone)
    if not len(ok):
        return None
    near = ok[np.argmin(np.abs(f[ok]))]
    k = near
    reach = max(1, int(max_w / 2 / df))
    for _ in range(50):                                            # climb from its nearest edge to its top
        a = max(0, k - max(1, reach // 4))
        j = a + int(np.argmax(s[a:k + max(1, reach // 4) + 1]))
        if j == k:
            break
        k = j
    edge = np.sqrt(floor * s[k])                                   # half way down, in dB
    gap = max(1, int(max_w / 6 / df))
    lo = hi = k
    for step in (-1, 1):
        i, miss = k, 0
        while 0 <= i + step < len(s) and abs(i + step - k) <= reach * 1.3 and miss <= gap:
            i += step
            if s[i] >= edge:
                miss = 0
                if step < 0:
                    lo = i
                else:
                    hi = i
            else:
                miss += 1
    q = np.clip(p[lo:hi + 1] - floor, 0, None)
    if q.sum() <= 0:
        return None
    return float((f[lo:hi + 1] * q).sum() / q.sum()), float(10 * np.log10(s[k] / floor))


def find(iq, mode, bw, dc_hz=None):
    """(offset in Hz, how far it stands out in dB) of the nearest signal to the middle of a 240 kS/s stream, or None."""
    iq = np.asarray(iq, np.complex64)
    if len(iq) < RATE // 5:
        return None
    span = SPAN.get(mode, 15000.0)
    if mode in LINE_MODES:
        return _line(iq, span, dc_hz)
    f, p = signal.welch(iq, RATE, nperseg=4096, return_onesided=False, detrend=False)
    f, p = np.fft.fftshift(f), np.fft.fftshift(p)
    keep = np.abs(f) <= 90000                                      # the stream's own filter falls off beyond this
    return _hump(f[keep], p[keep], span, 500.0, max(6000.0, float(bw or 12500)), dc_hz)


def find_wfm(spec_db, center, fs, freq):
    """Broadcast FM: from the wide spectrum, on the 50 kHz raster."""
    n = len(spec_db)
    f = center + (np.arange(n) - n / 2) * fs / n - freq
    r = _hump(f, 10 ** (np.asarray(spec_db, float) / 10), 150000.0, 100000.0, 200000.0, None, 6.0)
    return None if r is None else (float(round((freq + r[0]) / 50000.0) * 50000 - freq), r[1])


class Job:
    """One press of the button: takes the stream from the radio thread, works on a thread of its own, then calls
    done(offset or None, dB, frequency it was measured at)."""

    def __init__(self, freq, mode, bw, dc_hz, done):
        self.freq, self.mode, self.bw, self.done = int(freq), mode, bw, done
        self.dc_hz = dc_hz if dc_hz is not None and abs(dc_hz) < 100000 else None
        self.parts, self.n = [], 0

    def feed(self, iq240, freq, wide=None):
        """True when this job is over (finished collecting, or the tuning was moved meanwhile)."""
        if int(freq) != self.freq:
            return True
        self.parts.append(np.array(iq240, np.complex64))
        self.n += len(iq240)
        if self.n < RATE * SECS:
            return False
        threading.Thread(target=self._work, args=(wide,), name="centre", daemon=True).start()
        return True

    def _work(self, wide):
        r = None
        try:
            r = find_wfm(*wide, self.freq) if self.mode == "WFM" and wide else find(np.concatenate(self.parts), self.mode, self.bw, self.dc_hz)
        except Exception:                                          # noqa: BLE001
            log.exception("centre")
        self.done(r[0] if r else None, r[1] if r else 0.0, self.freq)


def words(off, db, freq):
    """What to tell the user."""
    if off is None:
        return "warn", "Centre: no steady signal found close to here – tune a little nearer and press it again"
    if abs(off) < 5:
        return "info", "Centre: already on the signal"
    return "info", f"Centre: moved {off / 1000:+.3f} kHz onto the signal ({(freq + off) / 1e6:.5f} MHz, {db:.0f} dB above the noise)"
