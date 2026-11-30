"""CTCSS tone finder: which sub-audible tone (67.0 - 254.1 Hz) an FM station sends under its voice.

Works on the FM discriminator output before the 250 Hz audio high-pass filter: low-pass and decimate to 1 kHz,
then a Goertzel filter per standard tone over the last ~1.5 s.  A tone is reported when one standard tone stands
well clear of the others twice in a row.
"""
import numpy as np
from scipy import signal

CTCSS = [67.0, 69.3, 71.9, 74.4, 77.0, 79.7, 82.5, 85.4, 88.5, 91.5, 94.8, 97.4, 100.0, 103.5, 107.2, 110.9, 114.8,
         118.8, 123.0, 127.3, 131.8, 136.5, 141.3, 146.2, 150.0, 151.4, 156.7, 159.8, 162.2, 165.5, 167.9, 171.3, 173.8,
         177.3, 179.9, 183.5, 186.2, 189.9, 192.8, 196.6, 199.5, 203.5, 206.5, 210.7, 218.1, 225.7, 229.1, 233.6, 241.8,
         250.3, 254.1]
FS_IN, FS = 48000, 1000
WINDOW_S = 1.5


def goertzel_power(x, f, fs=FS):
    n = np.arange(len(x))
    return float(np.abs(np.dot(x, np.exp(-2j * np.pi * f / fs * n))) ** 2) / max(1, len(x)) ** 2


class ToneFinder:
    def __init__(self):
        self.sos = signal.butter(6, 280, "lowpass", fs=FS_IN, output="sos")
        self.zi = signal.sosfilt_zi(self.sos) * 0
        self.buf = np.zeros(0, dtype=np.float32)
        self.phase = 0
        self.cand = None
        self.tone = None          # the tone found, in Hz, or None
        self.since = 0            # samples since the last decision

    def reset(self):
        self.buf = np.zeros(0, dtype=np.float32)
        self.cand = None
        self.tone = None
        self.zi = signal.sosfilt_zi(self.sos) * 0

    def feed(self, disc):
        """disc: discriminator samples at 48 kHz.  Returns the current tone (Hz) or None."""
        y, self.zi = signal.sosfilt(self.sos, np.asarray(disc, dtype=np.float64), zi=self.zi)
        step = FS_IN // FS
        y = y[(-self.phase) % step::step]
        self.phase = (self.phase + len(disc)) % step
        self.buf = np.concatenate((self.buf, y.astype(np.float32)))[-int(WINDOW_S * FS):]
        self.since += len(y)
        if len(self.buf) >= int(WINDOW_S * FS) and self.since >= FS // 2:
            self.since = 0
            self.decide()
        return self.tone

    def decide(self):
        x = self.buf - np.mean(self.buf)
        p = np.array([goertzel_power(x, f) for f in CTCSS])
        i = int(np.argmax(p))
        rest = np.delete(p, [j for j in (i - 1, i, i + 1) if 0 <= j < len(p)])
        total = float(np.mean(x ** 2)) + 1e-20
        strong = p[i] > 8 * (np.median(rest) + 1e-20) and p[i] / total > 0.05
        found = CTCSS[i] if strong else None
        if found is not None and found == self.cand:
            self.tone = found
        elif found is None and self.cand is None:
            self.tone = None
        self.cand = found
