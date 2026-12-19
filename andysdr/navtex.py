"""NAVTEX: maritime safety text (weather, gale and navigation warnings) on 518 kHz, 490 kHz and 4209.5 kHz.

Tune 517 kHz USB (or anything that puts the signal in the audio): NAVTEX is SITOR-B, 100 baud FSK with 170 Hz
shift.  The pair of tones is found by itself in the audio, so the dial does not need to be exact, and both tone
polarities (USB / LSB) are tried.  Each character is a CCIR 476 code (7 bits, always four marks) sent twice, the
repeat four characters later, so a character lost in one copy is taken from the other.  A message runs from
ZCZC B1B2B3B4 (B1 = station letter, B2 = subject, B3B4 = number) to NNNN.
"""
import logging
import time

import numpy as np

log = logging.getLogger("andysdr.navtex")

FS_IN = 48000
DEC = 6
FS = FS_IN // DEC              # 8 kHz
BAUD = 100
SPB = FS // BAUD               # 80 samples per bit
SHIFT = 170.0
CHANNELS = ((517000, 519000, 518000), (489000, 491000, 490000), (4208500, 4210500, 4209500))
# The three NAVTEX channels: the dial setting (USB, so the 1 kHz audio tone lands on the channel frequency) and the
# channel frequency itself, which is what a band survey shows.
CHANNEL_LIST = (
    {"id": "518", "name": "NAVTEX 518 kHz (international, English)", "short": "518 kHz", "freq": 517000, "centre": 518000},
    {"id": "490", "name": "NAVTEX 490 kHz (national language)", "short": "490 kHz", "freq": 489000, "centre": 490000},
    {"id": "4209", "name": "NAVTEX 4209.5 kHz (HF, national)", "short": "4209.5 kHz", "freq": 4208500, "centre": 4209500},
)
SURVEY_TOL = 2500             # Hz: how close a band-survey line must be to a channel to count as NAVTEX


def channel_for(freq, tol=SURVEY_TOL):
    """The NAVTEX channel (a CHANNEL_LIST entry) that a survey line at `freq` Hz belongs to, or None."""
    for ch in CHANNEL_LIST:
        if abs(float(freq) - ch["centre"]) <= tol:
            return ch
    return None


SUBJECTS = {"A": "Navigational warning", "B": "Meteorological warning", "C": "Ice report", "D": "Search & rescue",
            "E": "Weather forecast", "F": "Pilot service", "G": "AIS", "H": "LORAN", "J": "Satellite navigation",
            "K": "Other navaid", "L": "Navigational warning", "V": "Special service", "W": "Special service",
            "X": "Special service", "Y": "Special service", "Z": "No messages"}

# CCIR 476, most significant bit sent first, 1 = mark.  The 35 codes with four marks, in rising order.
_VALID = [c for c in range(128) if bin(c).count("1") == 4]
_LTRS = ["SIA", "J", "F", "C", "K", "W", "Y", "P", "Q", "SIB", "G", "FIGS", "M", "X", "V", "A", "S", "I", "U",
         "D", "R", "E", "N", "LTRS", " ", "Z", "L", "RPT", "H", "BLK", "\n", "O", "B", "T", "\r"]
_FIGS = ["SIA", "\a", "!", ":", "(", "2", "6", "0", "1", "SIB", "&", "FIGS", ".", "/", "=", "-", "'", "8", "7",
         "\x05", "4", "3", ",", "LTRS", " ", "+", ")", "RPT", "£", "BLK", "\n", "9", "?", "5", "\r"]
LTRS = dict(zip(_VALID, _LTRS))
FIGS = dict(zip(_VALID, _FIGS))
CODE = {v: k for k, v in LTRS.items() if len(v) == 1}          # letters -> code (used by the tests)
CODE.update({v: k for k, v in FIGS.items() if len(v) == 1 and v not in CODE})


def active(freq, mode):
    return mode in ("USB", "LSB", "CW") and any(lo - 2500 <= freq <= hi for lo, hi, _ in CHANNELS)


class Navtex:
    def __init__(self, clock=time.time):
        self.clock = clock
        self.reset()

    def reset(self):
        self.raw = np.zeros(0, dtype=np.float32)      # 48 kHz audio waiting to be decimated
        self.spec = np.zeros(0, dtype=np.float32)     # last 2 s at 8 kHz, for finding the tones
        self.centre = None
        self._ph = 0.0
        self._prev = 0j
        self._lp = None
        self.disc = np.zeros(0, dtype=np.float32)     # discriminator output not yet cut into bits
        self.trans = np.zeros(SPB)                    # where in the bit the level changes (clock recovery)
        self.bits = []
        self.text = ""
        self.msg = None                               # message being received
        self.last = None                              # last finished message
        self.chars = 0
        self._t_find = 0.0
        self.last_tones = 0.0                         # when the two tones were last seen (0 = never since tuning)

    def partial(self):
        """The message that was being received when the signal went, if enough of it arrived to be worth keeping."""
        m = self.msg
        if not m or len(m["body"]) < 40:
            return None
        hid = m["id"]
        st, subj = (hid[:1], hid[1:2]) if len(hid) >= 2 else ("?", "?")
        self.msg = None
        return {"id": hid, "station": st, "subject": SUBJECTS.get(subj, subj) + " (incomplete)",
                "text": m["body"].strip(), "t": m["start"]}

    # ---- tones -----------------------------------------------------------------------------------------------
    def _find_centre(self):
        x = self.spec[-2 * FS:]
        if len(x) < FS:
            return
        n = 4096
        segs = [x[i:i + n] * np.hanning(n) for i in range(0, len(x) - n + 1, n // 2)]
        p = np.mean([np.abs(np.fft.rfft(s)) ** 2 for s in segs], axis=0)
        f = np.fft.rfftfreq(n, 1 / FS)
        k = int(round(SHIFT / 2 / (f[1] - f[0])))
        ok = (f > 300) & (f < 3200)
        score = np.zeros_like(p)
        score[k:-k] = np.sqrt(p[:-2 * k] * p[2 * k:])                 # both tones must be there
        score[~ok] = 0
        i = int(np.argmax(score))
        noise = np.median(p[ok]) + 1e-20
        if score[i] > 8 * noise:
            if self.centre is not None:
                # the tones are still where they were: stay put.  (A 2 s look can find a stronger-looking pair a
                # little way off while one tone dominates, and moving the centre in the middle of a message garbles it.)
                c = int(round(self.centre / (f[1] - f[0])))
                s_cur = score[max(0, c - 2):c + 3].max() if 0 <= c < len(score) else 0.0
                if s_cur > 8 * noise and (self.msg is not None or s_cur * 4 >= score[i]):
                    self.last_tones = self.clock()
                    return
            if self.centre is None or abs(self.centre - f[i]) > 30:
                log.info("NAVTEX tones found at %.0f Hz (%.1f dB above the noise)", f[i], 10 * np.log10(score[i] / noise))
            self.centre = float(f[i])
            self.last_tones = self.clock()

    # ---- audio in ---------------------------------------------------------------------------------------------
    def feed(self, audio):
        """48 kHz audio in; returns a list of finished messages (dicts)."""
        a = np.concatenate([self.raw, np.asarray(audio, dtype=np.float32)])
        m = len(a) // DEC * DEC
        self.raw = a[m:]
        x = a[:m].reshape(-1, DEC).mean(axis=1)
        if not len(x):
            return []
        self.spec = np.concatenate([self.spec, x])[-3 * FS:]
        now = self.clock()
        if self.centre is None or now - self._t_find > 5:
            self._t_find = now
            self._find_centre()
        if self.centre is None:
            return []
        t = (np.arange(len(x)) + self._ph) / FS
        self._ph += len(x)
        bb = x * np.exp(-2j * np.pi * self.centre * t)
        if self._lp is None:
            from scipy import signal
            self._lp = signal.butter(4, 120, fs=FS)
            self._zi = signal.lfilter_zi(*self._lp) * 0
        from scipy import signal
        bb, self._zi = signal.lfilter(*self._lp, bb, zi=self._zi)
        z = np.concatenate([[self._prev], bb])
        self._prev = bb[-1]
        d = np.angle(z[1:] * np.conj(z[:-1])).astype(np.float32)
        return self._slice(np.concatenate([self.disc, d]))

    def _slice(self, d):
        start = int(self._ph) - len(d)               # absolute sample number of d[0]
        s = np.sign(d)
        ch = np.nonzero(s[1:] != s[:-1])[0] + 1
        self.trans *= 0.995
        np.add.at(self.trans, (start + ch) % SPB, 1.0)
        # smooth over the circle and sample half a bit after the most common change point
        k = np.convolve(np.concatenate([self.trans[-5:], self.trans, self.trans[:5]]), np.ones(11), "valid")
        mid = (int(np.argmax(k)) + SPB // 2) % SPB
        first = (mid - start) % SPB
        idx = np.arange(first, len(d), SPB)
        w = SPB // 4
        idx = idx[idx + w < len(d)]
        if len(idx):
            # each bit is the average of the middle half of it, not one sample: that is what lets it stand some noise
            cs = np.concatenate([[0.0], np.cumsum(d, dtype=np.float64)])
            m = cs[idx + w + 1] - cs[np.maximum(idx - w, 0)]
            self.bits.extend((m > 0).astype(np.int8).tolist())
            self.disc = d[idx[-1] + 1:]
        else:
            self.disc = d
        return self._chars()

    # ---- bits to characters -------------------------------------------------------------------------------------
    def _chars(self):
        out = []
        while len(self.bits) >= 7 * 40:
            best = None
            for pol in (0, 1):
                for off in range(7):
                    b = np.array(self.bits[off:off + 7 * 38]) ^ pol
                    codes = (b.reshape(-1, 7) * (1 << np.arange(6, -1, -1))).sum(axis=1)
                    good = sum(1 for c in codes if c in LTRS)
                    if best is None or good > best[0]:
                        best = (good, pol, off, codes)
            good, pol, off, codes = best
            if good >= 30 and not getattr(self, "_synced", False):
                log.info("NAVTEX: in step with the characters")
            self._synced = good >= 30
            if good < 30:                           # no SITOR here: drop a little and keep looking
                del self.bits[:7]
                continue
            out += self._fec(list(codes))
            del self.bits[:off + 7 * 30]
        return out

    def _fec(self, codes):
        # repeat is four slots after (DX, RX interleaved): try both parities and delays 2..4 slots
        best = None
        for par in (0, 1):
            a, b = codes[par::2], codes[1 - par::2]
            for k in (1, 2, 3):
                n = min(len(a), len(b) - k)
                same = sum(1 for i in range(n) if a[i] == b[i + k] and a[i] in LTRS)
                if best is None or same > best[0]:
                    best = (same, a, b, k)
        _, a, b, k = best
        out = []
        for i in range(15):
            c = a[i] if a[i] in LTRS else (b[i + k] if i + k < len(b) and b[i + k] in LTRS else None)
            if c is None:
                self._put("*")
                continue
            out += self._code(c)
        return out

    def _code(self, c):
        name = LTRS[c]
        if name in ("SIA", "SIB", "RPT", "BLK", "\r"):
            return []
        if name == "LTRS":
            self.shift = "L"
            return []
        if name == "FIGS":
            self.shift = "F"
            return []
        ch = (FIGS if getattr(self, "shift", "L") == "F" else LTRS)[c]
        if len(ch) != 1 or ch in "\a\x05":
            return []
        return self._put(ch)

    def _put(self, ch):
        self.chars += 1
        self.text = (self.text + ch)[-400:]
        out = []
        if self.msg is None:
            i = self.text.find("ZCZC")
            if i >= 0 and len(self.text) - i >= 10:
                hdr = self.text[i + 4:i + 10].strip()
                self.msg = {"id": hdr[:4], "start": self.clock(), "body": ""}
                log.info("NAVTEX message starting: %s", hdr[:4])
                self.text = ""
        else:
            self.msg["body"] += ch
            if self.msg["body"].endswith("NNNN") or len(self.msg["body"]) > 6000:
                out.append(self._finish())
        return out

    def _finish(self):
        m, self.msg = self.msg, None
        body = m["body"][:-4] if m["body"].endswith("NNNN") else m["body"]
        hid = m["id"]
        st, subj = (hid[:1], hid[1:2]) if len(hid) >= 2 else ("?", "?")
        self.last = {"id": hid, "station": st, "subject": SUBJECTS.get(subj, subj), "text": body.strip(),
                     "t": m["start"]}
        return self.last

    def status(self):
        if self.msg:
            return {"state": f"receiving {self.msg['id']}", "chars": self.chars}
        if self.last:
            return {"state": f"last {self.last['id']} {self.last['subject']}", "chars": self.chars}
        return {"state": "listening" if self.centre else "no NAVTEX tones", "chars": self.chars}

    def tones_now(self, secs=10.0):
        """True while the two NAVTEX tones have been heard within the last `secs` seconds."""
        return bool(self.last_tones) and self.clock() - self.last_tones <= secs


# ---- test signal ---------------------------------------------------------------------------------------------
def encode(text, centre=1000.0, noise=0.0, seed=1, lead=16):
    """48 kHz audio of `text` sent as NAVTEX FEC (for the tests).  `lead` is the number of phasing characters first
    (a real station sends about ten seconds of them, which is 70)."""
    seq = ["SIA"] * lead
    for ch in text:
        seq.append(ch)
    seq += ["SIA"] * 16
    codes = []
    shift = "L"
    for ch in seq:
        if ch == "SIA":
            codes.append(_VALID[0])
            continue
        if ch in LTRS.values() or ch in (" ", "\n", "\r"):
            want = "L"
            c = [k for k, v in LTRS.items() if v == ch][0]
        else:
            want = "F"
            c = [k for k, v in FIGS.items() if v == ch][0]
        if ch not in (" ", "\n", "\r") and want != shift:
            codes.append([k for k, v in LTRS.items() if v == ("FIGS" if want == "F" else "LTRS")][0])
            shift = want
        codes.append(c)
    rx_delay = 2
    slots = []
    for i in range(len(codes) + rx_delay):
        slots.append(codes[i] if i < len(codes) else _VALID[9])                     # DX
        slots.append(codes[i - rx_delay] if i >= rx_delay else _VALID[9])          # RX (repeat)
    bits = [(c >> (6 - j)) & 1 for c in slots for j in range(7)]
    spb = FS_IN // BAUD
    f = np.repeat([centre + (SHIFT / 2 if b else -SHIFT / 2) for b in bits], spb)
    ph = 2 * np.pi * np.cumsum(f) / FS_IN
    a = 0.3 * np.sin(ph)
    if noise:
        a = a + np.random.default_rng(seed).normal(0, noise, len(a))
    return a.astype(np.float32)
