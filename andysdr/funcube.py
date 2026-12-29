"""FUNcube-1 (AO-73) telemetry: numbers from a small satellite in orbit, received on 145.935 MHz (Andy, 28 Dec 2026).

AO-73 is a 10 cm cube built by AMSAT-UK, up since November 2013.  It sends one frame every 5 seconds: 1200 baud BPSK with the
AO-40 error correction (Phil Karn KA9Q: 65 sync bits spread through the frame, interleaving, K=7 rate 1/2 convolutional code,
two Reed-Solomon (160,128) code words), so a frame either comes out exactly right or not at all.  Each frame of 256 bytes has
the satellite's readings of that moment, and 200 bytes that take turns: a whole orbit of readings (one a minute for 104 minutes,
with the materials experiment: a black and a silver metal bar warming and cooling), the last minute in detail, and messages.

Field layout: "FUNcube-1 downlink data spec, as flown" (funcube.org.uk).  Conversions to degrees, volts and amps: the same
document's equations as used by gr-satellites (Daniel Estevez EA4GPZ, GPL-3.0), whose decoder this one is checked against.
"""
import csv
import glob
import json
import logging
import os
import queue
import shutil
import threading
import time
import wave

import numpy as np
from scipy import signal

log = logging.getLogger("andysdr.funcube")

FREQ = 145935000
BAUD = 1200
FS_IN = 48000
FS = 9600                                     # working rate: 8 samples per symbol
SPS = FS // BAUD
NSYM = 5200                                   # symbols in a frame
SYNC = np.array([1.0 - 2.0 * int(c) for c in "11111110000111011110010110010010000001000100110001011101011011000"]) * -1.0
WINDOW_S, HOP_S = 10.0, 4.0                   # each look covers 10 s: a frame (4.33 s, every 5 s) is always whole in one of them


# ------------------------------------------------------------------------------------------------- error correction
_POLYS = (0x4F, 0x6D)
_PAR = np.array([bin(i).count("1") & 1 for i in range(128)], np.int8)
# state = the last six bits (newest lowest); a new bit b makes the register (state << 1) | b
_REG = np.arange(128)
_O0 = (1.0 - 2.0 * _PAR[_REG & _POLYS[0]]) * -1.0           # +1 for a sent 1, -1 for a sent 0
_O1 = (1.0 - 2.0 * _PAR[_REG & _POLYS[1]]) * 1.0            # the second one is sent upside down


def conv_encode(bits):
    out, sr = np.empty(2 * len(bits), np.uint8), 0
    for i, b in enumerate(bits):
        sr = ((sr << 1) | int(b)) & 0x7F
        out[2 * i], out[2 * i + 1] = _PAR[sr & _POLYS[0]], 1 - _PAR[sr & _POLYS[1]]
    return out


def viterbi(soft):
    """Soft symbols (positive = 1) -> bits.  The code starts and ends in state 0 (six tail bits, which are dropped)."""
    n = len(soft) // 2
    s = np.asarray(soft, float)[:2 * n].reshape(n, 2)
    metric = np.full(64, -1e9)
    metric[0] = 0.0
    back = np.empty((n, 64), np.uint8)
    new = np.arange(64)                                    # register r = 0..127: from state r >> 1 (6 bits) to state r & 63
    lo, hi = new, new + 64                                 # the two registers that end in each state (oldest bit 0 or 1)
    pl, ph = lo >> 1, hi >> 1
    b0, b1 = np.stack((_O0[lo], _O0[hi])), np.stack((_O1[lo], _O1[hi]))
    for t in range(n):
        gain = s[t, 0] * b0 + s[t, 1] * b1
        a, b = metric[pl] + gain[0], metric[ph] + gain[1]
        up = b > a
        back[t] = up
        metric = np.where(up, b, a)
    st, bits = 0, np.empty(n, np.uint8)
    for t in range(n - 1, -1, -1):
        bits[t] = st & 1
        st = (st | (int(back[t, st]) << 6)) >> 1
    return bits[:-6]


def _scrambler(n):
    sr, out = 0xFF, bytearray()
    for _ in range(n):
        v = 0
        for _b in range(8):
            v = (v << 1) | (sr >> 7)
            sr = ((sr << 1) & 0xFF) | (bin(sr & 0x95).count("1") & 1)
        out.append(v)
    return bytes(out)


SCRAMBLE = np.frombuffer(_scrambler(320), np.uint8)

# GF(256), x^8 + x^7 + x^2 + x + 1; generator roots alpha^(11 (112 + i)), i = 0..31 (the CCSDS code, shortened by 95)
_EXP, _LOG = np.zeros(512, np.int64), np.zeros(256, np.int64)
_v = 1
for _i in range(255):
    _EXP[_i] = _EXP[_i + 255] = _v
    _LOG[_v] = _i
    _v = (_v << 1) ^ (0x187 if _v & 0x80 else 0)
del _v, _i
_FCR, _PRIM, _NROOTS, _PAD = 112, 11, 32, 95


def _mul(a, b):
    return 0 if not a or not b else int(_EXP[_LOG[a] + _LOG[b]])


def _generator():
    g = [1]
    for i in range(_NROOTS):
        r = int(_EXP[(_PRIM * (_FCR + i)) % 255])
        g = [(g[k] if k < len(g) else 0) ^ (_mul(g[k - 1], r) if k else 0) for k in range(len(g) + 1)]
    return g                                              # highest power first


_GEN = _generator()


def rs_encode(data):
    rem = [0] * _NROOTS
    for d in data:
        f = int(d) ^ rem[0]
        rem = rem[1:] + [0]
        if f:
            for k in range(_NROOTS):
                rem[k] ^= _mul(f, _GEN[k + 1])
    return bytes(rem)


def rs_decode(word):
    """160 received bytes -> (128 bytes, number of bytes put right), or None when there are more than 16 wrong ones."""
    w = [int(x) for x in word]
    n = len(w)
    synd = []
    for i in range(_NROOTS):
        r, s = (_PRIM * (_FCR + i)) % 255, 0
        for c in w:
            s = (int(_EXP[(_LOG[s] + r) % 255]) if s else 0) ^ c
        synd.append(s)
    if not any(synd):
        return bytes(w[:n - _NROOTS]), 0
    # Berlekamp-Massey: the polynomial whose roots say where the errors are (lowest power first)
    lam, prev, L, m, b = [1], [1], 0, 1, 1
    for k in range(_NROOTS):
        d = synd[k]
        for i in range(1, L + 1):
            if i < len(lam):
                d ^= _mul(lam[i], synd[k - i])
        if d == 0:
            m += 1
            continue
        c = _mul(d, int(_EXP[(255 - _LOG[b]) % 255]))
        t = lam + [0] * max(0, len(prev) + m - len(lam))
        for i, p in enumerate(prev):
            t[i + m] ^= _mul(c, p)
        if 2 * L <= k:
            prev, L, b, m = lam, k + 1 - L, d, 1
        else:
            m += 1
        lam = t
    while len(lam) > 1 and lam[-1] == 0:
        lam.pop()
    if len(lam) - 1 != L or L > _NROOTS // 2:
        return None
    omega = [0] * _NROOTS                                  # error values (Forney)
    for i, a in enumerate(lam):
        for j, s in enumerate(synd):
            if i + j < _NROOTS:
                omega[i + j] ^= _mul(a, s)
    at = lambda poly, e: _xor(_mul(c, int(_EXP[(e * i) % 255])) for i, c in enumerate(poly))
    found = 0
    for pos in range(n):
        power = n - 1 - pos
        e = (-_PRIM * power) % 255                         # 1 / X
        if at(lam, e):
            continue
        dlam = _xor(_mul(c, int(_EXP[(e * (i - 1)) % 255])) for i, c in enumerate(lam) if i & 1)
        if not dlam:
            return None
        num = _mul(at(omega, e), int(_EXP[(_PRIM * power * (1 - _FCR)) % 255]))
        w[pos] ^= _mul(num, int(_EXP[(255 - _LOG[dlam]) % 255]))
        found += 1
    if found != L:
        return None
    return bytes(w[:n - _NROOTS]), found


def _xor(it):
    v = 0
    for x in it:
        v ^= x
    return v


def decode_symbols(soft):
    """5200 soft symbols of one frame -> (256 bytes, bytes put right) or None."""
    d = np.asarray(soft, float).reshape(65, 80).T.ravel()[65:65 + 5132]
    d = d / (np.abs(d).mean() + 1e-12)
    raw = np.packbits(viterbi(np.clip(d, -3, 3))) ^ SCRAMBLE
    out, fixed = np.empty(256, np.uint8), 0
    for k in (0, 1):
        r = rs_decode(raw[k::2])
        if r is None:
            return None
        out[k::2] = np.frombuffer(r[0], np.uint8)
        fixed += r[1]
    return out.tobytes(), fixed


def encode_symbols(frame):
    """256 bytes -> 5200 symbols (0 / 1): the satellite's side, for the tests."""
    f = np.frombuffer(bytes(frame), np.uint8)
    raw = np.empty(320, np.uint8)
    raw[:256] = f
    for k in (0, 1):
        raw[256 + k::2] = np.frombuffer(rs_encode(f[k::2]), np.uint8)
    bits = np.concatenate((np.unpackbits(raw ^ SCRAMBLE), np.zeros(6, np.uint8)))
    m = np.zeros(5200, np.uint8)
    m[:65] = (SYNC > 0)
    m[65:65 + 5132] = conv_encode(bits)
    return m.reshape(80, 65).T.ravel()


# ------------------------------------------------------------------------------------------------- radio -> symbols
def _rrc(beta=0.5, span=6, sps=SPS):
    t = np.arange(-span * sps, span * sps + 1) / sps
    with np.errstate(divide="ignore", invalid="ignore"):
        h = (np.sin(np.pi * t * (1 - beta)) + 4 * beta * t * np.cos(np.pi * t * (1 + beta))) / (np.pi * t * (1 - (4 * beta * t) ** 2))
    h[t == 0] = 1 - beta + 4 * beta / np.pi
    k = np.isclose(np.abs(t), 1 / (4 * beta))
    h[k] = beta / np.sqrt(2) * ((1 + 2 / np.pi) * np.sin(np.pi / (4 * beta)) + (1 - 2 / np.pi) * np.cos(np.pi / (4 * beta)))
    return h / np.sqrt((h ** 2).sum())


_MF = _rrc()


def centre_guess(x, half=4000.0):
    """Roughly where the 1.2 kHz wide signal sits (Hz from 0), and how far it stands above the noise (dB)."""
    f, p = signal.welch(x, FS, nperseg=1024, return_onesided=False)
    f, p = np.fft.fftshift(f), np.fft.fftshift(p)
    w = max(3, int(round(1200 / (FS / 1024))))
    s = np.convolve(p, np.ones(w) / w, "same")
    ok = np.abs(f) <= half
    i = int(np.argmax(np.where(ok, s, 0)))
    noise = float(np.median(s[ok]))
    return float(f[i]), 10 * np.log10(s[i] / (noise + 1e-30) + 1e-12)


def _carrier_track(y, f0):
    """The carrier's frequency through the window, from the line at twice the carrier that squared BPSK has."""
    step, size = FS // 4, FS                               # a look every 0.25 s, one second long
    n = 1 << 15
    fr = np.fft.fftfreq(n, 1 / FS)
    near = np.abs(fr) <= 700.0                             # +/- 350 Hz round the guess
    rows, ts = [], []
    for a in range(0, max(1, len(y) - size + 1), step):
        s = y[a:a + size] ** 2
        # a pass overhead sweeps up to 50 Hz a second: try a few slopes and keep the sharpest line
        rows.append(s)
        ts.append((a + size / 2) / FS)
    t = (np.arange(size) - size / 2) / FS
    best = None
    for slope in (0.0, -25.0, 25.0, -50.0, 50.0):
        ch = np.exp(-2j * np.pi * slope * t * t) * np.hanning(size)
        fs_, amp = [], []
        for s in rows:
            m = np.abs(np.fft.fft(s * ch[:len(s)], n)) * near
            i = int(np.argmax(m))
            fs_.append(fr[i] / 2)
            amp.append(m[i])
        score = float(np.sum(amp))
        if best is None or score > best[0] * 1.02:
            best = (score, np.array(fs_), np.array(amp))
    _score, fs_, amp = best
    ts = np.array(ts)
    if len(ts) < 3:
        return ts, fs_
    # a smooth curve through the looks: outliers (noise) are thrown out
    w = amp / amp.max()
    keep = np.ones(len(ts), bool)
    for _ in range(4):
        if keep.sum() < 4:
            break
        c = np.polyfit(ts[keep], fs_[keep], min(2, keep.sum() - 1), w=w[keep])
        r = np.abs(np.polyval(c, ts) - fs_)
        keep = r <= max(6.0, 2.5 * np.median(r[keep]))
    return ts, np.polyval(c, ts)


def symbols(x, info=None):
    """Complex samples at 9600 -> soft symbols (undone differential coding), one per symbol, or None when nothing is there."""
    f0, snr = centre_guess(x)
    if info is not None:
        info.update(offset=f0, snr=snr)
    n = np.arange(len(x))
    y = signal.fftconvolve(x * np.exp(-2j * np.pi * f0 * n / FS), signal.firwin(129, 900, fs=FS), "same")
    ts, fs_ = _carrier_track(y, f0)
    f = np.interp(n / FS, ts, fs_) if len(ts) > 1 else np.full(len(n), fs_[0])
    y = x * np.exp(-2j * np.pi * (f0 * n / FS + np.cumsum(f) / FS))
    y = signal.fftconvolve(y, _MF, "same")
    if info is not None:
        info["offset"] = f0 + float(np.mean(f))
    # symbol clock: the line at the symbol rate in the signal's power (a sound card can be 0.2 % out), then its phase, followed slowly
    p = np.abs(y) ** 2
    p = p - p.mean()
    nf = 1 << 19
    sp = np.abs(np.fft.rfft(p * np.hanning(len(p)), nf))
    lo, hi = int((BAUD - 4.0) * nf / FS), int((BAUD + 4.0) * nf / FS)
    baud = (lo + int(np.argmax(sp[lo:hi]))) * FS / nf
    line = p * np.exp(-2j * np.pi * baud * n / FS)
    k = np.hanning(2 * FS)
    ph = np.unwrap(np.angle(signal.fftconvolve(line, k / k.sum(), "same")))
    cyc = baud * n / FS + ph / (2 * np.pi)                 # a whole number where the power peaks: there the symbol is read
    if info is not None:
        info["baud"] = baud
    want = np.arange(np.ceil(cyc[0]), np.floor(cyc[-1]))
    at = np.interp(want, cyc, n)
    z = np.interp(at, n, y.real) + 1j * np.interp(at, n, y.imag)
    # carrier phase, modulo half a turn, from the squared symbols (33 at a time); then the signs are the coded bits
    k = np.hanning(35)[1:-1]
    q = np.convolve(z ** 2, k, "same")
    th = np.unwrap(np.angle(q)) / 2
    c = (z * np.exp(-1j * th)).real
    a = np.abs(c)
    lvl = np.convolve(a, np.ones(65) / 65, "same") + 1e-12
    c = c / lvl
    return -(np.sign(c[1:] * c[:-1]) * np.minimum(np.abs(c[1:]), np.abs(c[:-1])))     # a change of phase = 1


def frames(x, info=None):
    """Every good frame in a piece of signal: [(bytes, bytes put right, second it starts at)]."""
    s = symbols(x, info)
    out = []
    if s is None or len(s) < NSYM:
        return out
    m = len(s) - NSYM + 1
    c = np.zeros(m)
    for j in range(65):
        c += SYNC[j] * s[j * 80:j * 80 + m]
    c /= 65
    if info is not None:
        info["sync"] = float(np.abs(c).max())
    for _ in range(4):
        i = int(np.argmax(np.abs(c)))
        if abs(c[i]) < 0.15:
            break
        r = decode_symbols(s[i:i + NSYM] * np.sign(c[i]))
        if r is not None:
            out.append((r[0], r[1], i / BAUD))
        c[max(0, i - (3000 if r is not None else 3)):i + (3000 if r is not None else 4)] = 0
    return out


# ------------------------------------------------------------------------------------------------- bytes -> readings
class _Bits:
    def __init__(self, data):
        self.v, self.left = int.from_bytes(data, "big"), len(data) * 8

    def __call__(self, n):
        self.left -= n
        return (self.v >> self.left) & ((1 << n) - 1)


def _s8(v):
    return v - 256 if v > 127 else v


PANEL = {"X+": (-0.2073, 158.239), "X-": (-0.2083, 159.227), "Y+": (-0.2076, 158.656), "Y-": (-0.2087, 159.045)}
METAL = (("black_chassis", 75.244), ("silver_chassis", 74.750), ("black_panel", 75.039), ("silver_panel", 75.987))
SATS = {0: "FUNcube-1 engineering model", 1: "FUNcube-2", 2: "FUNcube-1 (AO-73)", 3: "extended"}
KINDS = ["WO%d" % (i + 1) for i in range(12)] + ["HR1", "FM1", "FM2", "FM3", "HR2", "FM4", "FM5", "FM6", "HR3", "FM7", "FM8", "FM9"]
WO_SAMPLES, WO_BYTES = 104, 23                             # a whole orbit: one record a minute


def _orbit_record(b):
    r = _Bits(b)
    out = {k: round(-0.024 * r(12) + c, 1) for k, c in METAL}
    for n, (m, c) in PANEL.items():
        out["panel_" + n] = round(m * r(10) + c, 1)
    out["solar_v"] = [round(r(16) / 1000, 2) for _ in range(3)]
    out["solar_ma"], out["battery_v"], out["system_ma"] = r(16), round(r(16) / 1000, 2), r(16)
    return out


def parse(frame):
    """One frame of 256 bytes -> {"sat", "kind", "seq", "now": readings of this moment, and what the frame carried besides}, or None
    for a satellite whose layout is not known here."""
    if len(frame) != 256 or frame[0] >> 6 not in (0, 2):
        return None
    ft = frame[0] & 63
    r = _Bits(frame[1:56])
    n = {"solar_v": [round(r(16) / 1000, 2) for _ in range(3)], "solar_ma": r(16), "battery_v": round(r(16) / 1000, 2), "system_ma": r(16),
         "reboots": r(16), "eps_errors": r(16), "converter_c": [_s8(r(8)) for _ in range(3)], "battery_c": _s8(r(8)),
         "latch_5v": r(8), "latch_3v3": r(8), "reset_cause": r(8), "tracking": r(8), "sun": [r(10) for _ in range(3)]}
    n["panel_c"] = {k: round(m * r(10) + c, 1) for k, (m, c) in PANEL.items()}
    n["bus3v3_v"], n["bus3v3_ma"], n["bus5_v"] = round(r(10) * 0.004, 2), r(10), round(r(10) * 0.006, 2)
    n["rx_doppler_raw"], n["rx_rssi_raw"], n["radio_c"] = r(8), r(8), round(-0.857 * r(8) + 193.672, 1)
    n["rx_ma"], n["tx3v3_ma"], n["tx5v_ma"] = round(0.636 * r(8), 1), round(0.636 * r(8), 1), round(1.272 * r(8), 1)
    n["reflected_mw"], n["power_mw"] = round(5e-3 * r(8) ** 2.0629, 1), round(5e-3 * r(8) ** 2.0629, 1)
    n["amp_raw"], n["amp_ma"] = r(8), round(0.5496 * r(8) + 2.5435, 1)
    n["antenna_raw"], n["antennas"] = [r(8), r(8)], [r(1) for _ in range(4)]
    seq = r(24)
    r(12)                                                  # ground commands
    n["valid"] = [r(1) for _ in range(7)]
    n["eclipse"], n["safe_mode"] = bool(r(1)), bool(r(1))
    out = {"sat": SATS[frame[0] >> 6], "type": ft, "kind": KINDS[ft] if ft < 24 else "?", "seq": seq, "now": n}
    body = frame[56:]
    if ft < 12:
        out["orbit_part"] = body
    elif out["kind"].startswith("HR"):
        k, rows = int(out["kind"][2]) - 1, []
        b = _Bits(body)
        for i in range(20):
            rows.append({"s": k * 20 + i, "sun": [b(10) for _ in range(5)], "solar_ma": b(15), "battery_v": round(b(15) / 1000, 2)})
        out["detail"] = rows
    elif out["kind"].startswith("FM"):
        raw = body.split(b"\x00")[0]
        text = "".join(chr(c) if 32 <= c < 127 else "\n" if c in (10, 13) else " " for c in raw).strip()
        out["message"] = {"slot": int(out["kind"][2]), "text": text}
    return out


def orbit_samples(part, body, before=b""):
    """The whole 23-byte records in part 0..11 of a whole-orbit picture: [(record number 0..103, readings)].  `before` is the end of
    the part before it (same sequence), which holds the start of the record cut in two; without it that record is left out."""
    start = part * 200
    first = -(-start // WO_BYTES)
    out = []
    if before and start % WO_BYTES:
        have = start % WO_BYTES
        if len(before) >= have:
            out.append((start // WO_BYTES, _orbit_record(before[-have:] + body[:WO_BYTES - have])))
    for i in range(first, WO_SAMPLES):
        a = i * WO_BYTES - start
        if a + WO_BYTES > len(body):
            break
        out.append((i, _orbit_record(body[a:a + WO_BYTES])))
    return out


# ------------------------------------------------------------------------------------------------- kept on the PC
class SpaceLog:
    """What came down, kept: the last readings, the orbit's curve minute by minute, the messages, and two spreadsheets that only grow
    (space/ao73_frames.csv, one line per frame, and space/ao73_orbit.csv, one line per minute of the satellite's life)."""
    KEEP_MIN = 3 * 24 * 60                                 # minutes of curve kept for the screen

    def __init__(self, folder, emit=None):
        self.dir, self.emit = os.path.join(folder, "space"), emit or (lambda *a: None)
        self.lock = threading.RLock()
        self.last = None                                   # {"t", "seq", "kind", "now", "rx"}
        self.minutes = {}                                  # unix minute -> readings
        self.detail = {"seq": None, "t": 0, "rows": {}}
        self.messages = {}                                 # text -> {"t", "slot"}
        self.total = 0
        self.first_t = None
        self.seen = {}                                     # (seq, type) -> time: two looks at the same frame count once
        self.parts = {}                                    # (seq, part) -> bytes
        self.seq_base = {}                                 # seq -> the minute its record 0 belongs to
        self.live = {"on": False}
        self._csv_min = set()
        self._save_t = 0.0
        self._load()

    def _path(self, n):
        return os.path.join(self.dir, n)

    def _load(self):
        import json
        try:
            with open(self._path("ao73.json"), encoding="utf-8") as f:
                d = json.load(f)
            self.last, self.total, self.first_t = d.get("last"), int(d.get("total") or 0), d.get("first_t")
            self.minutes = {int(k): v for k, v in (d.get("minutes") or {}).items()}
            self.messages = d.get("messages") or {}
            self.detail = {"seq": d["detail"]["seq"], "t": d["detail"]["t"], "rows": {int(k): v for k, v in d["detail"]["rows"].items()}} if d.get("detail") else self.detail
            self._csv_min = set(self.minutes)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass

    def save(self):
        import json
        with self.lock:
            d = {"last": self.last, "total": self.total, "first_t": self.first_t, "minutes": self.minutes, "messages": self.messages, "detail": self.detail}
            try:
                os.makedirs(self.dir, exist_ok=True)
                with open(self._path("ao73.json.tmp"), "w", encoding="utf-8") as f:
                    json.dump(d, f)
                os.replace(self._path("ao73.json.tmp"), self._path("ao73.json"))
                self._save_t = time.time()
            except OSError as e:
                log.warning("space data not saved: %s", e)

    def _csv(self, name, head, rows):
        p = self._path(name)
        try:
            os.makedirs(self.dir, exist_ok=True)
            new = not os.path.exists(p)
            with open(p, "a", newline="", encoding="utf-8-sig" if new else "utf-8") as f:
                w = csv.writer(f)
                if new:
                    w.writerow(head)
                w.writerows(rows)
        except OSError as e:                               # open in Excel: the readings are still on screen
            log.warning("%s not written: %s", name, e)
            return False
        return True

    def add(self, frame, fixed=0, t=None, rx="", snr=None):
        """A good frame.  Returns what it said, or None when it is not new or not this satellite's layout."""
        t = t or time.time()
        d = parse(frame)
        if d is None:
            log.info("FUNcube frame from another satellite (first byte %02x) - not shown", frame[0] if frame else 0)
            return None
        with self.lock:
            k = (d["seq"], d["type"])
            if k in self.seen:
                return None
            self.seen[k] = t
            if len(self.seen) > 600:
                self.seen = dict(list(self.seen.items())[-300:])
            self.total += 1
            self.first_t = self.first_t or t
            n = d["now"]
            self.last = {"t": t, "seq": d["seq"], "kind": d["kind"], "sat": d["sat"], "rx": rx, "fixed": fixed, "now": n}
            when = lambda x: time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(x))
            self._csv("ao73_frames.csv",
                      ["UTC", "sequence", "frame", "sunlight", "battery V", "battery C", "solar mA", "system mA", "solar X V", "solar Y V", "solar Z V",
                       "panel X+ C", "panel X- C", "panel Y+ C", "panel Y- C", "radio C", "transmit mW", "reflected mW", "amplifier mA",
                       "sun sensor X", "sun sensor Y", "sun sensor Z", "reboots", "bytes corrected", "signal dB", "receiver"],
                      [[when(t), d["seq"], d["kind"], "no" if n["eclipse"] else "yes", n["battery_v"], n["battery_c"], n["solar_ma"], n["system_ma"], *n["solar_v"],
                        *[n["panel_c"][p] for p in ("X+", "X-", "Y+", "Y-")], n["radio_c"], n["power_mw"], n["reflected_mw"], n["amp_ma"], *n["sun"],
                        n["reboots"], fixed, "" if snr is None else round(snr, 1), rx]])
            if "orbit_part" in d:
                self._orbit(d, t, when)
            if "detail" in d:
                if self.detail["seq"] != d["seq"]:
                    self.detail = {"seq": d["seq"], "t": t, "rows": {}}
                self.detail["rows"].update({r["s"]: r for r in d["detail"]})
            m = d.get("message")
            if m and sum(c.isalnum() for c in m["text"]) >= 3:
                new = m["text"] not in self.messages
                self.messages[m["text"]] = {"t": t, "slot": m["slot"]}
                if len(self.messages) > 60:
                    self.messages = dict(sorted(self.messages.items(), key=lambda x: x[1]["t"])[-60:])
                d["new_message"] = new
            if t - self._save_t > 20:
                self.save()
        self.emit("space", self.status())
        return d

    def _orbit(self, d, t, when):
        part, body = d["type"], d["orbit_part"]
        self.parts[(d["seq"], part)] = body
        if len(self.parts) > 60:
            self.parts = dict(list(self.parts.items())[-36:])
        got = orbit_samples(part, body, self.parts.get((d["seq"], part - 1), b""))
        after = self.parts.get((d["seq"], part + 1))
        if after is not None:
            got += orbit_samples(part + 1, after, body)[:1]
        # record 0 is the oldest, 103 minutes before the newest; the picture is taken when its sequence starts
        got = [(i, rec) for i, rec in got if any(rec["solar_v"]) or rec["battery_v"]]       # (a slot not filled yet since a restart is all 0)
        # the next sequence, 2 minutes on, sends nearly all the same readings again: line them up by what they say, as the two
        # clocks can round to different minutes.  All frames of one sequence go by its first one.
        base = self.seq_base.get(d["seq"])
        if base is None:
            base = int(round((t - 5.0 * part) / 60.0)) - WO_SAMPLES
            fit = {s: sum(self.minutes.get(base + s + i) == rec for i, rec in got) for s in (0, -1, 1)}
            s = max(fit, key=fit.get)
            if fit[s] > fit[0] and fit[s] >= max(3, 0.6 * len(got)):
                base += s
            self.seq_base = dict(list(self.seq_base.items())[-10:] + [(d["seq"], base)])
        rows = []
        for i, rec in got:
            mn = base + i
            self.minutes[mn] = rec
            if mn not in self._csv_min:
                self._csv_min.add(mn)
                rows.append([when(mn * 60), *[rec[k] for k, _c in METAL], *[rec["panel_" + p] for p in PANEL], *rec["solar_v"], rec["solar_ma"], rec["battery_v"], rec["system_ma"]])
        old = max(self.minutes) - self.KEEP_MIN if self.minutes else 0
        for k in [k for k in self.minutes if k < old]:
            del self.minutes[k]
        self._csv_min = {k for k in self._csv_min if k >= old}
        if rows:
            self._csv("ao73_orbit.csv", ["UTC", "black bar on chassis C", "silver bar on chassis C", "black bar on panel C", "silver bar on panel C",
                                         "panel X+ C", "panel X- C", "panel Y+ C", "panel Y- C", "solar X V", "solar Y V", "solar Z V", "solar mA", "battery V", "system mA"], rows)

    def set_live(self, **kw):
        self.live = dict(kw)
        self.emit("space_live", self.live)

    def status(self):
        with self.lock:
            ks = sorted(self.minutes)[-420:]               # the last few orbits received, not the empty hours between
            return {"last": self.last, "total": self.total, "first_t": self.first_t, "live": self.live,
                    "orbit": [[k * 60, *[self.minutes[k][m] for m, _c in METAL], self.minutes[k]["battery_v"], self.minutes[k]["solar_ma"]] for k in ks],
                    "detail": {"t": self.detail["t"], "rows": [self.detail["rows"][s] for s in sorted(self.detail["rows"])]},
                    "messages": sorted(({"text": x, **v} for x, v in self.messages.items()), key=lambda m: -m["t"])[:20], "folder": self.dir}


# ------------------------------------------------------------------------------------------------- live
class PassRecording:
    """The signal of an AO-73 pass as it came (48 kHz, I and Q), kept only when nothing could be read from it (Andy, 29 Dec 2026: a pass in
    full sunlight gave nothing, and there was no telling whether the satellite, the aerial or the noise was to blame).  About 80 MB a pass;
    the newest KEEP stay.  Beside it a small .json file: the pass, and how each look of the decoder went."""
    KEEP, MAX_S, FREE = 3, 900, 2_000_000_000

    def __init__(self, folder):
        self.folder, self.path, self.w, self.scale, self.n, self.t0 = folder, None, None, None, 0, time.time()
        try:
            if shutil.disk_usage(folder).free < self.FREE:
                log.warning("AO-73 pass: not recorded - less than 2 GB free on the disk")
                return
            self.path = os.path.join(folder, time.strftime("ao73_%Y%m%d_%H%M%S_48k.wav"))
            self.w = wave.open(self.path, "wb")
            self.w.setnchannels(2)
            self.w.setsampwidth(2)
            self.w.setframerate(FS_IN)
        except OSError:
            log.exception("AO-73 pass recording")
            self.w = None

    def process(self, iq48):
        if self.w is None or self.n >= self.MAX_S * FS_IN or not len(iq48):
            return
        x = np.asarray(iq48, np.complex64)
        if self.scale is None:                             # one scale for the whole pass: the noise at 1/30 of full scale leaves 30 dB for a signal
            rms = float(np.sqrt(np.mean(np.abs(x) ** 2)))
            if rms <= 0:
                return
            self.scale = 32767 / 30.0 / rms
        y = np.empty(2 * len(x), np.float32)
        y[::2], y[1::2] = x.real, x.imag
        try:
            self.w.writeframes(np.clip(y * self.scale, -32767, 32767).astype("<i2").tobytes())
            self.n += len(x)
        except OSError:                                    # the disk is full or gone: the pass itself goes on
            log.exception("AO-73 pass recording")
            self.close(False)

    def close(self, keep, **about):
        """-> the file's name when it was kept."""
        w, self.w = self.w, None
        if w is None:
            return None
        try:
            w.close()
        except OSError:
            keep = False
        if not keep or self.n < 30 * FS_IN:
            try:
                os.remove(self.path)
            except OSError:
                pass
            return None
        try:
            with open(self.path[:-4] + ".json", "w", encoding="utf-8") as f:
                json.dump({"start": round(self.t0, 1), "seconds": round(self.n / FS_IN, 1), "rate": FS_IN, "scale": self.scale, "doppler": "already taken out", **about}, f)
            old = sorted(glob.glob(os.path.join(self.folder, "ao73_*_48k.wav")), key=os.path.getmtime, reverse=True)
            for p in old[self.KEEP:]:
                os.remove(p)
            for p in glob.glob(os.path.join(self.folder, "ao73_*_48k.json")):
                if not os.path.exists(p[:-5] + ".wav"):
                    os.remove(p)
        except OSError:
            log.exception("AO-73 pass recording")
        return os.path.basename(self.path)


class FuncubeDecoder:
    """Fed with 48 kHz complex samples; looks at the last 10 seconds every 4, in its own thread."""

    def __init__(self, on_frame, on_status=None):
        self.on_frame, self.on_status = on_frame, on_status or (lambda *a: None)
        self.dec_zi = None
        self.h = signal.firwin(81, 4200, fs=FS_IN).astype(np.float32)
        self.buf = np.zeros(0, np.complex64)
        self.tail = np.zeros(0, np.complex64)
        self.new = 0
        self.good = self.looks = 0
        self.rows = []                                     # each look: [unix time, dB above the noise, Hz off, how well the sync bits fit]
        self.info = {}
        self.q = queue.Queue(maxsize=3)
        self.alive = True
        self.recent = {}
        self.thread = threading.Thread(target=self._worker, name="funcube", daemon=True)
        self.thread.start()

    def process(self, iq48):
        x = np.asarray(iq48, np.complex64)
        if self.dec_zi is None:
            self.dec_zi = np.zeros(len(self.h) - 1, np.complex64)
        y, self.dec_zi = signal.lfilter(self.h, 1.0, x, zi=self.dec_zi)
        y = np.concatenate((self.tail, y.astype(np.complex64)))
        k = len(y) // 5 * 5
        self.tail = y[k:]
        self.buf = np.concatenate((self.buf, y[:k:5]))[-int(WINDOW_S * FS):]
        self.new += k // 5
        if self.new >= HOP_S * FS and len(self.buf) >= (NSYM + 300) * SPS:
            self.new = 0
            try:
                self.q.put_nowait((time.time(), self.buf.copy()))
            except queue.Full:
                pass

    def _worker(self):
        while self.alive:
            try:
                item = self.q.get(timeout=1.0)
            except queue.Empty:
                continue
            if item is None:
                break
            self._look(*item)

    def _look(self, t, x):
        info = {}
        try:
            got = frames(x, info)
        except Exception:                                  # noqa: BLE001
            log.exception("FUNcube decoder")
            return
        self.looks += 1
        self.info = info
        self.rows = self.rows[-400:] + [[round(t, 1), round(float(info.get("snr") or 0), 2), int(info.get("offset") or 0), round(float(info.get("sync") or 0), 2)]]
        dur = len(x) / FS
        for b, fixed, at in got:
            if b in self.recent and t - self.recent[b] < 30:
                continue
            self.recent[b] = t
            self.good += 1
            try:
                self.on_frame(b, fixed, t - dur + at + NSYM / BAUD, float(info.get("snr") or 0))
            except Exception:                              # noqa: BLE001
                log.exception("FUNcube frame")
        self.recent = {b: s for b, s in self.recent.items() if t - s < 60}
        self.on_status(self.status())

    def status(self):
        i = self.info
        return {"good": self.good, "looks": self.looks, "snr": None if i.get("snr") is None else round(float(i["snr"]), 1),
                "offset": None if i.get("offset") is None else int(i["offset"]), "sync": round(float(i.get("sync") or 0), 2)}

    def summary(self):
        """How near it came, for the log.  With only noise the looks give up to 0.2 dB; about 3.3 dB is enough for a frame."""
        if not self.rows:
            return "never got to look"
        r = max(self.rows, key=lambda x: x[1])
        return f"{len(self.rows)} looks, strongest {r[1]:.1f} dB at {r[2]:+d} Hz (sync {r[3]:.2f}), usual {np.median([x[1] for x in self.rows]):.1f} dB; a frame needs about 3.3 dB"

    def finish(self):
        """What is still in the buffer gets one last look, then the thread ends."""
        if self.new > FS and len(self.buf) >= (NSYM + 300) * SPS:
            try:
                self.q.put((time.time(), self.buf.copy()), timeout=0.5)
            except queue.Full:
                pass
        try:
            self.q.put(None, timeout=2)
        except queue.Full:
            self.alive = False
        self.thread_done(3)                                # so the last frames are counted with this pass

    def thread_done(self, wait=0.0):
        if self.thread is not threading.current_thread():
            self.thread.join(wait)
        return not self.thread.is_alive()
