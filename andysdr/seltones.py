"""In-band signalling tones on FM: DTMF digits and five-tone selective calling (selcall).

DTMF      the keypad tones (two at once, one from each group) sent by radios, repeaters and phone patches: 0-9 * # A-D.
Selcall   a fixed sequence of single tones (usually five) that opens a radio's squelch or identifies the sender:
          ZVEI-1 (70 ms tones) is the common one in UK PMR, CCIR (100 ms) and EEA (40 ms) share one tone table.
          A repeated digit is sent as the "repeat" tone E, which is turned back into the digit here.

Both work on the 48 kHz FM audio, decimated to 8 kHz, with Goertzel filters.  Each finished sequence is reported once.
"""
import numpy as np
from scipy import signal

FS_IN, FS = 48000, 8000

DTMF_LOW = (697.0, 770.0, 852.0, 941.0)
DTMF_HIGH = (1209.0, 1336.0, 1477.0, 1633.0)
DTMF_KEYS = ("123A", "456B", "789C", "*0#D")
DTMF_FRAME = 205                 # 25.6 ms at 8 kHz: the classic DTMF Goertzel length
DTMF_GAP_S = 1.5                 # a pause this long ends a sequence

SELCALL = {
    "ZVEI-1": {"0": 2400, "1": 1060, "2": 1160, "3": 1270, "4": 1400, "5": 1530, "6": 1670, "7": 1830, "8": 2000,
               "9": 2200, "E": 2600},
    "CCIR": {"0": 1981, "1": 1124, "2": 1197, "3": 1275, "4": 1358, "5": 1446, "6": 1540, "7": 1640, "8": 1747,
             "9": 1860, "E": 2110},
}
SEL_HOP = 80                     # 10 ms
SEL_WIN = 160                    # 20 ms
SEL_MIN_S = 0.030                # a tone has to last this long to count
SEL_GAP_S = 0.060                # silence this long ends a sequence
SEL_MIN_TONES = 4


def goertzel(x, f, fs=FS):
    n = np.arange(len(x))
    return float(np.abs(np.dot(x, np.exp(-2j * np.pi * f / fs * n))) ** 2) / max(1, len(x)) ** 2


class _Decimator:
    def __init__(self):
        self.sos = signal.butter(8, 3400, "lowpass", fs=FS_IN, output="sos")
        self.zi = signal.sosfilt_zi(self.sos) * 0
        self.phase = 0

    def __call__(self, a):
        y, self.zi = signal.sosfilt(self.sos, np.asarray(a, dtype=np.float64), zi=self.zi)
        step = FS_IN // FS
        out = y[(-self.phase) % step::step]
        self.phase = (self.phase + len(a)) % step
        return out


class Dtmf:
    def __init__(self):
        self.buf = np.zeros(0)
        self.cur = None          # digit in the last frame
        self.held = None         # digit already taken for this key press
        self.digits = ""
        self.t = 0.0             # stream time (s)
        self.last_digit_t = -1e9

    def _frame(self, x):
        x = x - np.mean(x)
        e = float(np.mean(x ** 2))
        if e < 1e-9:
            return None
        lo = [goertzel(x, f) for f in DTMF_LOW]
        hi = [goertzel(x, f) for f in DTMF_HIGH]
        i, j = int(np.argmax(lo)), int(np.argmax(hi))
        pl, ph = lo[i], hi[j]
        if (pl + ph) * 2 < 0.55 * e:                     # the two tones must carry most of the sound (a sine's Goertzel power is A²/4)
            return None
        if not 0.16 < pl / (ph + 1e-30) < 6.3:           # twist within 8 dB
            return None
        if sorted(lo)[-2] * 8 > pl or sorted(hi)[-2] * 8 > ph:   # the other tones in each group well below
            return None
        return DTMF_KEYS[i][j]

    def feed(self, x8):
        """8 kHz audio.  Returns a finished sequence (str) or None."""
        self.buf = np.concatenate((self.buf, x8))
        done = None
        while len(self.buf) >= DTMF_FRAME:
            fr, self.buf = self.buf[:DTMF_FRAME], self.buf[DTMF_FRAME:]
            self.t += DTMF_FRAME / FS
            d = self._frame(fr)
            if d is not None and d == self.cur and d != self.held:   # two frames in a row: a key press
                self.digits += d
                self.held = d
                self.last_digit_t = self.t
            if d is None and self.cur is None:
                self.held = None                                     # released: the same key can be pressed again
            self.cur = d
            if self.digits and d is None and self.t - self.last_digit_t >= DTMF_GAP_S:
                done, self.digits = self.digits, ""
        return done


class Selcall:
    def __init__(self):
        self.buf = np.zeros(0)
        self.freqs = sorted({f for t in SELCALL.values() for f in t.values()})
        self.runs = []           # [freq, n hops]
        self.audio = []          # the 8 kHz audio of the sequence being heard, to measure each tone properly at the end
        self.quiet = 0

    def _hop(self, x):
        x = x - np.mean(x)
        e = float(np.mean(x ** 2))
        if e < 1e-9:
            return None
        p = [goertzel(x, f) for f in self.freqs]
        k = int(np.argmax(p))
        return self.freqs[k] if p[k] * 2 > 0.5 * e else None   # one pure tone

    def feed(self, x8):
        """8 kHz audio.  Returns (standard, digits) when a sequence ends, else None."""
        self.buf = np.concatenate((self.buf, x8))
        done = None
        while len(self.buf) >= SEL_WIN:
            win = self.buf[:SEL_WIN]
            self.buf = self.buf[SEL_HOP:]
            f = self._hop(win)
            if f is None:
                self.quiet += 1
                if self.runs and self.quiet * SEL_HOP / FS >= SEL_GAP_S:
                    done = self._finish()
                continue
            self.quiet = 0
            self.audio.append(win[:SEL_HOP])
            if self.runs and abs(self.runs[-1][0] - f) < 40:
                self.runs[-1][1] += 1
            else:
                self.runs.append([f, 1])
        return done

    def _finish(self):
        runs, audio = self.runs, np.concatenate(self.audio) if self.audio else np.zeros(0)
        self.runs, self.audio = [], []
        segs, pos = [], 0
        for f, n in runs:                                  # tones long enough to count, with where they sit in the audio
            if n * SEL_HOP / FS >= SEL_MIN_S:
                segs.append(audio[pos * SEL_HOP:(pos + n) * SEL_HOP])
            pos += n
        if len(segs) < SEL_MIN_TONES:
            return None
        best = None
        for std, table in SELCALL.items():                 # measure each whole tone against each table: best fit wins
            digits, score = "", 0.0
            for seg in segs:
                x = seg - np.mean(seg)
                e = float(np.mean(x ** 2)) + 1e-30
                p = {d: goertzel(x, f) for d, f in table.items()}
                d = max(p, key=p.get)
                score += 2 * p[d] / e
                digits += d
            if best is None or score > best[0]:
                best = (score, std, digits)
        score, std, digits = best
        if score / len(segs) < 0.6:
            return None
        out = ""
        for d in digits:                                   # E repeats the digit before it
            out += (out[-1] if out else "E") if d == "E" else d
        return std, out


class SignallingTones:
    """Both decoders on one FM audio feed; feed() returns a list of findings."""

    def __init__(self):
        self.dec = _Decimator()
        self.dtmf = Dtmf()
        self.sel = Selcall()

    def reset(self):
        self.__init__()

    def feed(self, audio48):
        x8 = self.dec(audio48)
        out = []
        d = self.dtmf.feed(x8)
        if d:
            out.append({"type": "DTMF", "text": d})
        s = self.sel.feed(x8)
        if s:
            out.append({"type": f"Selcall {s[0]}", "text": s[1]})
        return out
