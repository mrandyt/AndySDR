"""RDS: the station name, radio text and programme type carried on a 57 kHz subcarrier of FM broadcast stations.

Input is the wideband FM discriminator (the "multiplex") at 240 kHz.  The 57 kHz subcarrier is mixed to 0 Hz,
filtered and brought down to 12 kHz; it is BPSK at 1187.5 bit/s, biphase-coded and differentially encoded, so the
carrier phase only needs tracking, not resolving (squaring removes the data, and a flip of 180 degrees does not
matter).  Bits are framed into 26-bit blocks (16 data + 10 check) found by their offset words A, B, C/C', D.
"""
import numpy as np
from scipy import signal

FS_IN = 240000
DEC = 20
FS = FS_IN // DEC                  # 12 kHz
SUB = 57000.0
BAUD = 1187.5
SPB = FS / BAUD                    # samples per bit (~10.1)
POLY = 0x5B9                       # x^10 + x^8 + x^7 + x^5 + x^4 + x^3 + 1
OFFSETS = {"A": 0x0FC, "B": 0x198, "C": 0x168, "C'": 0x350, "D": 0x1B4}
NEXT = {"A": "B", "B": "C", "C": "D", "C'": "D", "D": "A"}
PTY = ("", "News", "Current affairs", "Information", "Sport", "Education", "Drama", "Culture", "Science", "Varied",
       "Pop music", "Rock music", "Easy listening", "Light classical", "Serious classical", "Other music", "Weather",
       "Finance", "Children's", "Social affairs", "Religion", "Phone-in", "Travel", "Leisure", "Jazz", "Country",
       "National music", "Oldies", "Folk", "Documentary", "Alarm test", "Alarm")


def checkword(data16):
    r = data16 << 10
    for i in range(25, 9, -1):
        if r & (1 << i):
            r ^= POLY << (i - 10)
    return r & 0x3FF


def block_kind(block26):
    """Which offset word a 26-bit block carries, or None if it is damaged."""
    off = checkword(block26 >> 10) ^ (block26 & 0x3FF)
    for k, v in OFFSETS.items():
        if v == off:
            return k
    return None


def _char(c):
    return chr(c) if 32 <= c < 127 else " "


class RdsDecoder:
    def __init__(self):
        self.reset()

    def reset(self):
        self.sos1 = signal.butter(6, 4000, "lowpass", fs=FS_IN, output="sos")
        self.zi1 = signal.sosfilt_zi(self.sos1).astype(complex) * 0
        self.fir = signal.firwin(81, 2000, fs=FS)
        self.fir_state = np.zeros(len(self.fir) - 1, dtype=complex)
        self.n = 0                     # input samples so far (mixer phase)
        self.dphase = 0                # decimation phase
        self.z = np.zeros(0, dtype=complex)
        self.ph_prev = None
        self.ph_acc = 0.0
        self.bitpos = 0.0              # where the next bit starts in self.z
        self.prev_raw = 0
        self.bits = []                 # differential-decoded bits waiting to be framed
        self.synced = None             # expected next block kind when in sync
        self.bad = 0
        self.group = {}
        self.pi = None
        self.pty = None
        self.ps = [" "] * 8
        self.ps_seen = [False] * 4
        self.rt = [" "] * 64
        self.rt_ab = None
        self.rt_seen = set()
        self.groups = 0
        self.changed = False

    # ------------------------------------------------------------------ signal
    def feed(self, mpx):
        """MPX samples at 240 kHz.  Returns True when the station info changed."""
        x = np.asarray(mpx, dtype=np.float64)
        if not len(x):
            return False
        n = self.n + np.arange(len(x))
        self.n += len(x)
        m = x * np.exp(-2j * np.pi * SUB / FS_IN * (n % FS_IN))
        y, self.zi1 = signal.sosfilt(self.sos1, m, zi=self.zi1)
        y = y[(-self.dphase) % DEC::DEC]
        self.dphase = (self.dphase + len(x)) % DEC
        y, self.fir_state = signal.lfilter(self.fir, 1.0, y, zi=self.fir_state)
        self.z = np.concatenate((self.z, y))
        self.changed = False
        self._demod()
        return self.changed

    def _demod(self):
        blk = int(SPB * 48)                            # ~0.04 s per carrier / timing estimate
        while len(self.z) - int(self.bitpos) >= blk + 2 * int(SPB) + 2:
            start = int(self.bitpos)
            seg = self.z[start:start + blk + 2 * int(SPB) + 2]
            ph2 = np.angle(np.sum(seg[:blk] ** 2))      # squaring removes the BPSK data
            if self.ph_prev is not None:
                d = (ph2 - self.ph_prev + np.pi) % (2 * np.pi) - np.pi
                self.ph_acc += d
            else:
                self.ph_acc = ph2
            self.ph_prev = ph2
            r = np.real(seg * np.exp(-0.5j * self.ph_acc))
            c = np.concatenate(([0.0], np.cumsum(r)))

            def area(a, b):
                return np.interp(b, np.arange(len(c)), c) - np.interp(a, np.arange(len(c)), c)

            frac = self.bitpos - start
            nb = int(blk / SPB)
            best, best_t = -1.0, 0.0
            for t in np.linspace(-0.4 * SPB, 0.4 * SPB, 17):   # fine timing: where the biphase halves line up best
                k = frac + t + np.arange(nb) * SPB
                if k[0] < 0 or k[-1] + SPB >= len(c) - 1:
                    continue
                s = area(k, k + SPB / 2) - area(k + SPB / 2, k + SPB)
                v = float(np.mean(np.abs(s)))
                if v > best:
                    best, best_t = v, t
            k = frac + best_t + np.arange(nb) * SPB
            k = k[(k >= 0) & (k + SPB < len(c) - 1)]
            s = area(k, k + SPB / 2) - area(k + SPB / 2, k + SPB)
            for v in s:
                raw = 1 if v > 0 else 0
                self.bits.append(raw ^ self.prev_raw)
                self.prev_raw = raw
            self.bitpos = start + frac + best_t + len(s) * SPB
            drop = int(self.bitpos) - 1
            if drop > 0:
                self.z = self.z[drop:]
                self.bitpos -= drop
            self._frame()

    # ------------------------------------------------------------------ blocks
    def _frame(self):
        b = self.bits
        i = 0
        while len(b) - i >= 26:
            word = 0
            for x in b[i:i + 26]:
                word = (word << 1) | x
            kind = block_kind(word)
            if self.synced is None:
                if kind is not None and len(b) - i >= 52:
                    w2 = 0
                    for x in b[i + 26:i + 52]:
                        w2 = (w2 << 1) | x
                    k2 = block_kind(w2)
                    if k2 is not None and (k2 == NEXT[kind] or (kind == "B" and k2 in ("C", "C'"))):
                        self.synced = kind
                        self.bad = 0
                        continue
                elif kind is not None:
                    break                                     # wait for the next block to confirm
                i += 1
                continue
            exp = self.synced
            ok = kind == exp or (exp == "C" and kind == "C'")
            if ok:
                self.bad = 0
                self._block(kind, word >> 10)
            else:
                self.bad += 1
                self.group = {}
                if self.bad >= 8:
                    self.synced = None
                    i += 1
                    continue
            self.synced = NEXT["C" if exp == "C" else exp]
            i += 26
        del b[:i]

    def _block(self, kind, data):
        if kind == "A":
            self.group = {"A": data}
            return
        if kind == "B" and "A" in self.group:
            self.group["B"] = data
            return
        if kind in ("C", "C'") and "B" in self.group:
            self.group["C"] = data
            return
        if kind == "D" and "B" in self.group:
            g = self.group
            g["D"] = data
            self.group = {}
            self._group(g.get("A"), g["B"], g.get("C"), g["D"])

    def _group(self, a, b, c, d):
        self.groups += 1
        if a is not None and a != self.pi:
            if self.pi is not None:
                self.reset_station()
            self.pi = a
            self.changed = True
        gtype, ver = b >> 12, (b >> 11) & 1
        pty = (b >> 5) & 0x1F
        if pty != self.pty:
            self.pty = pty
            self.changed = True
        if gtype == 0:
            seg = b & 3
            for j, ch in enumerate((d >> 8, d & 0xFF)):
                self.ps[seg * 2 + j] = _char(ch)
            self.ps_seen[seg] = True
            self.changed = True
        elif gtype == 2:
            ab = (b >> 4) & 1
            if self.rt_ab is not None and ab != self.rt_ab:
                self.rt = [" "] * 64
                self.rt_seen = set()
            self.rt_ab = ab
            seg = b & 0xF
            chars = ((c >> 8, c & 0xFF, d >> 8, d & 0xFF) if ver == 0 and c is not None else (d >> 8, d & 0xFF))
            w = len(chars)
            for j, ch in enumerate(chars):
                if ch == 0x0D:                                # end of text
                    self.rt[seg * w + j:] = [" "] * (64 - seg * w - j)
                    break
                if seg * w + j < 64:
                    self.rt[seg * w + j] = _char(ch)
            self.rt_seen.add(seg)
            self.changed = True

    def reset_station(self):
        self.ps = [" "] * 8
        self.ps_seen = [False] * 4
        self.rt = [" "] * 64
        self.rt_ab = None
        self.rt_seen = set()
        self.pty = None

    def info(self):
        if self.pi is None:
            return None
        return {"pi": f"{self.pi:04X}", "ps": "".join(self.ps).strip() if all(self.ps_seen) else "",
                "rt": " ".join("".join(self.rt).split()) if len(self.rt_seen) >= 2 else "",
                "pty": PTY[self.pty] if self.pty else "", "groups": self.groups}
