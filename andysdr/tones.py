"""CTCSS / DCS finder: which sub-audible tone (67.0 - 254.1 Hz) or digital code an FM station sends under its voice.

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

# DCS (digital coded squelch): a 23-bit Golay codeword sent over and over at 134.4 bit/s under the voice.
DCS_CODES = ("023 025 026 031 032 036 043 047 051 053 054 065 071 072 073 074 114 115 116 122 125 131 132 134 143 145 "
             "152 155 156 162 165 172 174 205 212 223 225 226 243 244 245 246 251 252 255 261 263 265 266 271 274 306 "
             "311 315 325 331 332 343 346 351 356 364 365 371 411 412 413 423 431 432 445 446 452 454 455 462 464 465 "
             "466 503 506 516 523 526 532 546 565 606 612 624 627 631 632 654 662 664 703 712 723 731 732 734 743 754").split()
DCS_BAUD = 134.4
DCS_MIN_CORR = 0.55


def dcs_word(code):
    """The 23-bit DCS codeword for an octal code like "023": 9 code bits, the fixed bits 100, 11 Golay parity bits."""
    data = int(code, 8) | 0x800
    r = data << 11
    for i in range(22, 10, -1):
        if r & (1 << i):
            r ^= 0xC75 << (i - 11)
    return data | ((r & 0x7FF) << 12)


def dcs_wave(code, n, fs=FS, offset=0.0):
    """+-1 NRZ waveform of the code repeated, n samples, sent least significant bit first."""
    w = dcs_word(code)
    bits = np.array([(w >> i) & 1 for i in range(23)], dtype=np.float32) * 2 - 1
    k = ((np.arange(n) / fs * DCS_BAUD + offset) % 23).astype(int)
    return bits[k]


_DCS_TPL = {}


def _templates(n):
    """Per code: one codeword and a bit more, at every whole-sample start; correlated against the buffer."""
    if n not in _DCS_TPL:
        per = FS / DCS_BAUD * 23                      # samples in one codeword (~171)
        span = int(per) + 2
        _DCS_TPL[n] = {c: dcs_wave(c, n + span) for c in DCS_CODES}
    return _DCS_TPL[n]


def dcs_detect(x):
    """x: 1 kHz low-passed discriminator.  ("023", "N"/"I", correlation) of the best code, or None."""
    x = np.asarray(x, dtype=np.float64)
    x = x - np.mean(x)
    nx = float(np.sqrt(np.sum(x ** 2)))
    if nx <= 0:
        return None
    x = x / nx
    bn, bi = None, None
    for code, t in _templates(len(x)).items():
        c = np.correlate(t, x, "valid") / np.sqrt(len(x))
        hi, lo = float(np.max(c)), float(np.min(c))
        if bn is None or hi > bn[2]:
            bn = (code, "N", hi)
        if bi is None or -lo > -bi[2]:
            bi = (code, "I", lo)
    # Every inverted code is the same waveform as another code sent normally (023I = 047N, 226I = 411N ...), so the two
    # readings tie; the normal one is reported, as radios list them.
    best = bn if bn[2] >= -bi[2] - 0.05 else bi
    return best if abs(best[2]) >= DCS_MIN_CORR else None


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
        self.dcs = None           # or the DCS code found, e.g. "023N"
        self.dcs_cand = None
        self.since = 0            # samples since the last decision

    def reset(self):
        self.buf = np.zeros(0, dtype=np.float32)
        self.cand = None
        self.tone = None
        self.dcs = self.dcs_cand = None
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
        return self.tone if self.tone is not None else self.dcs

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
        if self.tone is None and found is None:           # no CTCSS: is it DCS?
            d = dcs_detect(self.buf)
            code = d[0] + d[1] if d else None
            if code is not None and code == self.dcs_cand:
                self.dcs = code
            elif code is None and self.dcs_cand is None:
                self.dcs = None
            self.dcs_cand = code
        elif self.tone is not None:
            self.dcs = self.dcs_cand = None
