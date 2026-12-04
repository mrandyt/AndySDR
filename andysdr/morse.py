"""Morse (CW) decoder.

Takes the 48 kHz receiver audio, finds the strongest steady tone between 250 Hz and 1.5 kHz, turns it into a
key-down / key-up envelope at 1 ms resolution, measures the dot length as it goes (so it follows any speed from
about 5 to 45 WPM) and turns the dots and dashes into text.

It also judges the "fist" - how the Morse is being sent - from the timing of the last 60 or so marks and gaps:
a computer or beacon keeps every dot, dash and space exactly in step; an electronic keyer (paddle) makes perfect dots
and dashes but the operator's spacing between letters wanders; a bug (semi-automatic key) makes even dots but hand-timed
dashes; a straight key makes everything by hand.
"""
import numpy as np
from scipy import signal

FS = 48000
ENV_DEC = 48            # envelope at 1 kHz -> 1 ms steps
MORSE = {
    ".-": "A", "-...": "B", "-.-.": "C", "-..": "D", ".": "E", "..-.": "F", "--.": "G", "....": "H", "..": "I",
    ".---": "J", "-.-": "K", ".-..": "L", "--": "M", "-.": "N", "---": "O", ".--.": "P", "--.-": "Q", ".-.": "R",
    "...": "S", "-": "T", "..-": "U", "...-": "V", ".--": "W", "-..-": "X", "-.--": "Y", "--..": "Z",
    "-----": "0", ".----": "1", "..---": "2", "...--": "3", "....-": "4", ".....": "5", "-....": "6", "--...": "7",
    "---..": "8", "----.": "9", ".-.-.-": ".", "--..--": ",", "..--..": "?", ".----.": "'", "-.-.--": "!",
    "-..-.": "/", "-.--.": "(", "-.--.-": ")", ".-...": "&", "---...": ":", "-.-.-.": ";", "-...-": "=",
    ".-.-.": "+", "-....-": "-", "..--.-": "_", ".-..-.": '"', "...-..-": "$", ".--.-.": "@",
    "...-.-": "<SK>", "-.-.-": "<KA>", ".-.-": "<AA>", "...-.": "<SN>", "-...-.-": "<BK>", "........": "<ERR>",
}


class MorseDecoder:
    def __init__(self, on_text=None, on_status=None):
        self.on_text, self.on_status = on_text, on_status
        self.buf = np.zeros(0, np.float32)
        self.tone = 700.0
        self.phase = 0.0
        self.unit = 60.0            # dot length in ms (20 WPM to start with)
        self.marks = 0
        self.recent = []
        self.key = False
        self.run = 0                # ms spent in the current key state
        self.sym_ms = []
        self.space_sent = True
        self.noise = 1e-4
        self.t = 0
        self.peak = 1e-3
        self.since_tone = 0
        self.lp = signal.firwin(255, 90, fs=FS).astype(np.float32)
        self.zi = np.zeros(len(self.lp) - 1, np.complex64)
        self.tone_hist = []
        self.last_status = 0
        self.text_total = 0
        self.snr_db = 0.0
        self.fist_marks = []        # recent mark lengths (ms)
        self.fist_egaps = []        # recent gaps inside a letter (ms)
        self.fist_lgaps = []        # recent gaps between letters (ms)
        self.fist = None

    # ------------------------------------------------------------------ tone finding
    def _find_tone(self, x):
        n = len(x)
        w = np.hanning(n)
        sp = np.abs(np.fft.rfft(x * w))
        f = np.fft.rfftfreq(n, 1 / FS)
        sel = (f > 250) & (f < 1500)
        s, ff = sp[sel], f[sel]
        k = int(np.argmax(s))
        med = float(np.median(s)) + 1e-12
        return float(ff[k]), float(s[k] / med)

    def process(self, audio):
        """Feed one block of audio (any length); returns nothing – text and status go to the callbacks."""
        x = np.asarray(audio, np.float32)
        self.buf = np.concatenate((self.buf, x))[-FS:]
        self.since_tone += len(x)
        if self.since_tone >= FS // 4 and len(self.buf) >= FS // 2:       # re-check the pitch four times a second
            self.since_tone = 0
            f, q = self._find_tone(self.buf[-FS // 2:])
            if q > 12:                                                      # a clear tone, not just noise
                self.tone_hist = (self.tone_hist + [f])[-4:]
                self.tone = float(np.median(self.tone_hist))
        # mix the tone to zero Hz, low-pass, take the envelope
        n = np.arange(len(x))
        w = -2 * np.pi * self.tone / FS
        osc = np.exp(1j * (self.phase + w * n)).astype(np.complex64)
        self.phase = (self.phase + w * len(x)) % (2 * np.pi)
        y, self.zi = signal.lfilter(self.lp, 1.0, x * osc, zi=self.zi)
        env = np.abs(y)
        k = len(env) // ENV_DEC
        if k == 0:
            return
        env = env[:k * ENV_DEC].reshape(k, ENV_DEC).mean(axis=1)           # 1 ms steps
        for v in env:
            self._step(float(v))
        self._status()

    # ------------------------------------------------------------------ keying
    def _step(self, v):
        # noise floor follows the quiet parts, peak follows the strong parts
        self.t += 1
        if not self.key:                                     # the noise floor is the average of the quiet parts
            rate = 0.02 if self.t < 600 else 0.001
            self.noise += (v - self.noise) * rate
        self.noise = max(self.noise, 1e-7)
        self.peak = v if v > self.peak else self.peak * 0.9996 + v * 0.0004
        self.peak = max(self.peak, self.noise * 1.5)
        span = self.peak - self.noise
        hi = self.noise + 0.55 * span if self.key else self.noise + 0.65 * span
        lo = self.noise + 0.40 * span
        down = (v > hi) if not self.key else (v > lo)
        self.snr_db = 20 * np.log10((self.peak + 1e-12) / (self.noise + 1e-12))
        valid = self.snr_db > 12 and self.t > 600
        if not valid:
            down = False
        if down == self.key:
            self.run += 1
            if not self.key:
                self._gap_check()
            return
        # a state change: ignore blips shorter than 8 ms
        if self.run < 8:
            self.run += 1
            return
        if self.key:
            self._mark(self.run)
        else:
            self._space(self.run)
        self.key = down
        self.run = 1

    def _split(self):
        """Duration that separates a dot from a dash, from the marks heard recently."""
        lo, hi = min(self.recent), max(self.recent)
        if len(self.recent) >= 3 and hi > 2.0 * lo:           # both dots and dashes seen: split between them
            return (lo * hi) ** 0.5
        return 2.0 * self.unit

    def _mark(self, ms):
        self.recent = (self.recent + [ms])[-14:]
        self.sym_ms.append(ms)
        split = self._split()
        if len(self.recent) >= 3 and max(self.recent) > 2.0 * min(self.recent):
            dots = [m for m in self.recent if m < split]
            self.unit = min(max(0.5 * self.unit + 0.5 * (sum(dots) / len(dots)), 22.0), 240.0)   # 5 .. 55 WPM
        self.marks += 1
        self.space_sent = False
        if self.snr_db > 15:                                  # timing from a weak, noisy signal says nothing about the sender
            self.fist_marks = (self.fist_marks + [ms])[-80:]
        if len(self.sym_ms) > 8:                              # not Morse: reset
            self.sym_ms = []

    def _space(self, ms):
        u = self.unit
        if self.snr_db <= 15 or ms > 4.5 * u:                 # word gaps and pauses vary for everyone: not used
            return
        if ms < 2.0 * u:
            self.fist_egaps = (self.fist_egaps + [ms])[-80:]
        else:
            self.fist_lgaps = (self.fist_lgaps + [ms])[-40:]

    def _gap_check(self):
        u = self.unit
        if len(self.recent) < 3 and self.recent:             # speed not known yet: assume the shortest mark may be a dash
            u = max(u, min(self.recent) / 3.0)
        if self.sym_ms and self.run >= 2.2 * u:
            self._emit_char()
        if not self.space_sent and not self.sym_ms and self.run >= 5.5 * u:
            self.space_sent = True
            self._out(" ")

    def _emit_char(self):
        split = self._split()                                # judged once the whole letter is in, with the latest speed
        sym = "".join("-" if m >= split else "." for m in self.sym_ms)
        self.sym_ms = []
        self._out(MORSE.get(sym, "¿"))

    def _out(self, s):
        self.text_total += len(s)
        if self.on_text:
            self.on_text(s)

    def _status(self):
        self.last_status += 1
        if self.last_status >= 5 and self.on_status:           # about twice a second
            self.last_status = 0
            self.fist = judge_fist(self.fist_marks, self.fist_egaps, self.fist_lgaps)
            self.on_status({"wpm": round(1200.0 / self.unit, 1), "tone": round(self.tone), "key": bool(self.key),
                            "snr": round(float(self.snr_db), 1), "ok": bool(self.snr_db > 12), "fist": self.fist})

    def reset_fist(self):
        """A new station (or a new frequency): forget the last sender's timing."""
        self.fist_marks, self.fist_egaps, self.fist_lgaps, self.fist = [], [], [], None


def _cv(v):
    """Spread of a set of durations as a fraction of their average (0.05 = within about 5 %)."""
    if len(v) < 4:
        return None
    a = np.asarray(v, float)
    m = float(np.median(a))
    if m <= 0:
        return None
    mad = float(np.median(np.abs(a - m))) * 1.4826            # robust: one mis-read mark does not spoil it
    return mad / m


def judge_fist(marks, egaps, lgaps):
    """{'kind', 'label', 'detail', 'ratio', 'jitter'} once enough Morse has been heard, else None.

    kind: machine (computer, beacon, memory keyer) / keyer (operator on a paddle) / bug / straight (straight key)."""
    if len(marks) < 30 or len(egaps) < 15:
        return None
    a = np.asarray(marks, float)
    lo, hi = float(a.min()), float(a.max())
    if hi < 2.0 * lo:                                         # only one length heard so far: dots and dashes not both seen
        return None
    split = (lo * hi) ** 0.5
    dots, dashes = [m for m in marks if m < split], [m for m in marks if m >= split]
    if len(dots) < 8 or len(dashes) < 8:
        return None
    cd, ch, cg = _cv(dots), _cv(dashes), _cv(egaps)
    cl = _cv(lgaps) if len(lgaps) >= 8 else None
    ratio = float(np.median(dashes)) / float(np.median(dots))
    even = cd < 0.08 and ch < 0.08 and cg < 0.12               # the elements themselves are machine-timed
    if even and (cl is None or cl < 0.12) and 2.6 <= ratio <= 3.5:
        kind, label, detail = "machine", "Machine", "computer, beacon or memory keyer – every dot, dash and gap exactly in step"
    elif even:
        kind, label, detail = "keyer", "Operator (paddle)", "electronic keyer: perfect dots and dashes, hand-timed spacing between letters"
    elif cd < 0.10 and ch >= 0.12:
        kind, label, detail = "bug", "Operator (bug)", "semi-automatic key: even dots, hand-made dashes"
    else:
        kind, label, detail = "straight", "Operator (straight key)", "hand keyed – the timing wanders like a person's"
    jit = max(x for x in (cd, ch, cg) if x is not None)
    return {"kind": kind, "label": label, "detail": detail, "ratio": round(ratio, 2), "jitter": round(100 * jit, 1)}
