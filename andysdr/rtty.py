"""RTTY (radioteletype) decoder: 2-tone FSK, 5-bit Baudot/ITA2 with LTRS/FIGS shifts, asynchronous
(1 start bit, 5 data bits, 1.5 stop bits).  Built for the DWD (German weather service, Pinneberg) text broadcasts -
50 baud, 450 Hz shift - which carry sea forecasts, gale warnings and ship/station weather reports, but any
45.45 / 50 / 75 baud RTTY with 170 / 425 / 450 / 850 Hz shift works.

Listen in USB.  The two tones are found by themselves in the audio (the strongest pair the right distance apart), and
normal and reversed polarity are both decoded - whichever gives clean stop bits is shown.
"""
import numpy as np
from scipy import signal

AUDIO_RATE = 48000
RATE = 8000

LTRS = "\x00E\nA SIU\rDRJNFCKTZLWHYPQOBG\x0eMXV\x0f"
FIGS = "\x003\n- '87\r\x054',!:(5\")2#6019?&\x0e./;\x0f"
FIGS_C, LTRS_C = 27, 31


class _Chain:
    """One polarity: bits -> characters.

    Senders disagree about what a space does to the letters/figures shift.  DWD keeps the shift through a space
    ("SA 19. 00Z:" is sent with one FIGS), many amateur stations drop back to letters on every space ("unshift on
    space") and send FIGS again for the next number.  Reading DWD the second way printed "00Z" as "PPZ" and "13 C" as
    "QE C" (18 Dec).  So both states are tracked, and a shift that would change nothing under one convention is a
    wasted shift for it: the sender's convention wastes the fewest, and that one is used."""

    def __init__(self):
        self.figs_s = False       # strict: only a shift code changes the state (DWD)
        self.figs_u = False       # a space also returns to letters
        self.waste = [0.0, 0.0]   # shifts that changed nothing under: strict, unshift-on-space
        self.good = 1.0           # running fraction of characters with a clean stop bit

    @property
    def usos(self):
        return self.waste[0] - self.waste[1] >= 2

    @property
    def figs(self):
        return self.figs_u if self.usos else self.figs_s

    def char(self, code, stop_ok):
        self.good = 0.97 * self.good + 0.03 * (1.0 if stop_ok else 0.0)
        if not stop_ok:
            return "\u00b7"       # a character that could not be read (shown as a dot, so a gap is not mistaken for a space)
        self.waste = [w * 0.995 for w in self.waste]
        if code in (FIGS_C, LTRS_C):
            want = code == FIGS_C
            if self.figs_s == want:
                self.waste[0] += 1
            if self.figs_u == want:
                self.waste[1] += 1
            self.figs_s = self.figs_u = want
            return ""
        c = (FIGS if self.figs else LTRS)[code]
        if code == 4:             # space
            self.figs_u = False
            return " "
        if c in "\x00\x05\x0e\x0f":
            return ""
        return "\n" if c in "\r\n" else c


class RttyDecoder:
    def __init__(self, on_text=None, on_status=None, baud=50.0, shift=450.0):
        self.on_text = on_text or (lambda t: None)
        self.on_status = on_status or (lambda s: None)
        self.baud, self.shift = float(baud), float(shift)
        self.mark = self.space = None
        self.spec_buf = np.zeros(0, np.float32)
        self.x = np.zeros(0, np.float32)            # 8 kHz audio not yet demodulated
        self.d = np.zeros(0, np.float32)            # discriminator output not yet framed
        self.zi = None
        self.chains = [_Chain(), _Chain()]          # normal, reversed
        self.ip = [0, 0]                            # read position in self.d, per polarity
        self.lp = signal.butter(4, self.baud * 0.75 / (RATE / 2))
        self.lp_zi = None
        self.phase = 0
        self.last_status = 0

    # ------------------------------------------------------------------ tones
    def _find_tones(self, x):
        n = len(x)
        sp = np.abs(np.fft.rfft(x * np.hanning(n))) ** 2
        f = np.fft.rfftfreq(n, 1 / RATE)
        ok = (f > 300) & (f < 3300)
        k = int(round(self.shift / (f[1] - f[0])))
        best, at = 0.0, None
        sm = np.convolve(sp, np.ones(5), "same")
        for i in np.nonzero(ok)[0]:
            j = i + k
            if j >= len(f) or not ok[j]:
                continue
            v = min(sm[i], sm[j])                  # both tones must be there
            if v > best:
                best, at = v, (f[i], f[j])
        floor = np.median(sm[ok]) + 1e-12
        if at and best > 8 * floor:
            lo, hi = at
            if self.mark is None or abs(lo - self.mark) > 15:
                self.mark, self.space = lo, hi      # "mark" = lower tone here; the reversed chain covers the other way
            snr = 10 * np.log10(best / floor)
            return snr
        return None

    # ------------------------------------------------------------------ audio in
    def process(self, audio48k):
        x = signal.resample_poly(np.asarray(audio48k, np.float32), 1, 6)
        self.spec_buf = np.concatenate([self.spec_buf, x])[-RATE:]
        self.last_status += len(x)
        snr = None
        if self.last_status >= RATE or self.mark is None:
            if len(self.spec_buf) >= RATE // 2:
                snr = self._find_tones(self.spec_buf)
            if self.last_status >= RATE:
                self.last_status = 0
                q = max(c.good for c in self.chains)
                self.on_status({"mark": None if self.mark is None else round(self.mark), "space": None if self.space is None else round(self.space),
                                "snr": None if snr is None else round(snr, 1), "quality": round(q, 2), "baud": self.baud, "shift": self.shift})
        if self.mark is None:
            return
        t = (self.phase + np.arange(len(x))) / RATE
        self.phase += len(x)
        a = x * np.exp(-2j * np.pi * self.mark * t)
        b = x * np.exp(-2j * np.pi * self.space * t)
        if self.lp_zi is None:
            zi = signal.lfilter_zi(*self.lp)
            self.lp_zi = [zi * 0, zi * 0]
        a, self.lp_zi[0] = signal.lfilter(*self.lp, a, zi=self.lp_zi[0])
        b, self.lp_zi[1] = signal.lfilter(*self.lp, b, zi=self.lp_zi[1])
        d = (np.abs(a) - np.abs(b)).astype(np.float32)       # > 0: lower tone
        self.d = np.concatenate([self.d, d])
        self._frame()

    def _frame(self):
        """Each polarity walks the discriminator on its own: find a start-bit edge, read 5 bits at their centres,
        check the stop bit, then skip past the character (so edges inside a character are never taken as starts)."""
        spb = RATE / self.baud
        need = int(spb * 7.5) + 2
        d = self.d
        out = ["", ""]
        for pol in (0, 1):
            s = d if pol == 0 else -d
            i = self.ip[pol]
            while i + need < len(d):
                if s[i] > 0 and s[i + 1] <= 0 and s[int(i + 1 + spb / 2)] < 0:
                    mid = i + 1 + spb / 2
                    code = 0
                    for b in range(5):
                        code |= (1 if s[int(mid + (b + 1) * spb)] > 0 else 0) << b
                    stop_ok = s[int(mid + 6 * spb)] > 0
                    out[pol] += self.chains[pol].char(code, stop_ok)
                    i = int(mid + 6 * spb)              # inside the stop bit: the next start edge comes after it
                else:
                    i += 1
            self.ip[pol] = i
        cut = min(self.ip)
        self.d = d[cut:]
        self.ip = [i - cut for i in self.ip]
        best = 0 if self.chains[0].good >= self.chains[1].good else 1
        if out[best] and self.chains[best].good > 0.6:
            self.on_text(out[best])


# DWD Pinneberg RTTY (50 baud, 450 Hz shift): assigned frequencies in kHz; tune USB about 1.5 kHz lower so the tones
# land mid-audio - AndySDR finds the tones itself.
DWD_RTTY_KHZ = [147.3, 4583.0, 7646.0, 10100.8, 11039.0, 14467.3]
