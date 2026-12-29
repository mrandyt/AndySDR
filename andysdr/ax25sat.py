"""Packets from small satellites: 9600 baud G/FSK, G3RUH scrambled AX.25 - here CANVAS (437.250 MHz), built in.

Demodulator.  A whole piece of signal is looked at once.  Its frequency error and its swing (deviation) are measured, then
every bit is decided from the 7 bits around it: the received samples are compared with the 128 waveforms those 7 bits could
have made, whatever the carrier's phase (non-coherent multi-symbol detection).  At the edge of reception this reads packets
about 2 to 3 dB weaker than an ordinary FM detector, which is what a discone needs.  The least certain bits are then turned
over, up to three at a time, where a packet's check sum does not come out.

Packet.  AX.25 addresses, then as a rule a CCSDS space packet (type number, counter, length and the satellite's own clock).
It is kept as it came, in hexadecimal; canvas.py reads what is inside CANVAS's status packets.

Facts from the AX.25 2.2 and CCSDS 133.0-B standards, James Miller G3RUH's 9600 baud paper, and the public descriptions of
the University of Colorado's earlier satellites.  No code was taken from other decoders.
"""
import binascii
import csv
import itertools
import json
import logging
import os
import queue
import re
import threading
import time

import numpy as np
from scipy import signal

from . import canvas

log = logging.getLogger(__name__)

FS, BAUD = 48000, 9600
SPS = FS // BAUD
WINDOW_S, HOP_S = 3.0, 1.75                                # a packet of up to 1.2 s is always whole in one of the looks
SWINGS = (0.5, 0.75, 1.0)                                  # modulation index: 2400, 3600 and 4800 Hz of deviation
NBITS = 7
REPAIR_S = 0.6                                             # no longer than this on mending, so interference cannot tie up the PC
GATE_DB = 1.5                                              # this much more power in 12 kHz than beside it: worth a look
REACH_HZ = 14000                                           # looked at on both sides: at 437 MHz Doppler alone is 10 kHz
J2000 = 946728000                                          # 2000-01-01 12:00 UTC
GPS0 = 315964800                                           # 1980-01-06
CALL = re.compile(r"^[A-Z0-9][A-Z0-9/-]{1,5}$")             # ("CQ" and names such as GS-H20 are used in orbit)
_REV = bytes(int("{:08b}".format(i)[::-1], 2) for i in range(256))


# ------------------------------------------------------------------------------------------------- waveforms
def pulse(bt=0.5, span=3):
    """The frequency pulse of one bit, `span` bits long, sum 1 (a square bit through a Gaussian filter)."""
    os_ = 8
    n = span * SPS * os_
    t = (np.arange(n) - (n - 1) / 2) / (SPS * os_)
    s = np.sqrt(np.log(2)) / (2 * np.pi * bt)
    g = np.convolve((np.abs(t) < 0.5).astype(float), np.exp(-t ** 2 / (2 * s * s)), "same")
    return (g / g.sum()).reshape(-1, os_).sum(1)


def modulate(bits, h=0.5, bt=0.5):
    """Channel bits (0/1) -> complex samples at 48 kHz (for the templates and the tests)."""
    x = np.zeros((len(bits) + 2) * SPS)
    x[SPS + SPS // 2:SPS + SPS // 2 + len(bits) * SPS:SPS] = 2.0 * np.asarray(bits) - 1
    f = np.convolve(x, pulse(bt), "same")                  # turns: each bit is worth h/2 of a turn
    return np.exp(1j * np.pi * h * (np.cumsum(f) - f / 2))[SPS:-SPS].astype(np.complex64)


def _templates(h, n):
    out = []
    for p in range(1 << n):
        b = [(p >> (n - 1 - i)) & 1 for i in range(n)]
        w = modulate([1 - b[0]] + b + [1 - b[-1]], h)[SPS:SPS * (n + 1)]
        out.append(np.conj(w))
    t = np.array(out, np.complex64).T / np.sqrt(n * SPS)
    mid = np.array([(p >> (n // 2)) & 1 for p in range(1 << n)], bool)
    return t, mid


_T = {}


def templates(h, n):
    if (h, n) not in _T:
        _T[(h, n)] = _templates(h, n)
    return _T[(h, n)]


# ------------------------------------------------------------------------------------------------- signal -> bits
def _match(x, h, n, step=1, start=0):
    t, mid = templates(h, n)
    w = np.lib.stride_tricks.sliding_window_view(x, n * SPS)[start::step]
    return np.abs(np.ascontiguousarray(w) @ t), mid


def _score(x, h):
    """How well a piece fits the waveform, at its best timing: (0..1, timing in samples)."""
    m, _ = _match(x, h, 5)
    m = m.max(1)
    e = np.convolve(np.abs(x) ** 2, np.ones(5 * SPS), "valid")
    k = len(m) // SPS * SPS
    s = (m[:k] ** 2).reshape(-1, SPS).sum(0) / (e[:k].reshape(-1, SPS).sum(0) + 1e-20)
    return float(s.max()), int(s.argmax())


def _centre(x, near=0.0):
    """The middle of the signal's spectrum around `near`, from its power above the noise."""
    f, p = signal.welch(x, FS, nperseg=512, return_onesided=False)
    here = np.abs(f - near) < 7000
    side = (np.abs(f) < REACH_HZ) & (np.abs(f - near) > 8000)
    q = np.maximum(p[here] - np.median(p[side]) * 1.1, 0)
    return float(np.sum(f[here] * q) / (q.sum() + 1e-30)) if q.sum() > 0 else near


def soft_bits(x, info=None, near=0.0):
    """Complex samples of one transmission -> soft channel bits (above 0 = high tone)."""
    n = np.arange(len(x))
    f0 = _centre(x, near)
    # the strongest half second decides frequency and swing
    if len(x) > FS // 2:
        p = np.convolve(np.abs(x) ** 2, np.ones(FS // 2), "valid")
        a = int(p.argmax())
        y = x[a:a + FS // 2]
    else:
        y = x
    m = np.arange(len(y))
    best = (-1.0, 0.0, SWINGS[0])
    for d in np.arange(-1200, 1201, 300):
        z = y * np.exp(-2j * np.pi * (f0 + d) * m / FS).astype(np.complex64)
        for h in SWINGS:
            best = max(best, (_score(z, h)[0], float(d), h))
    for step in (150, 75, 40):
        for d in (best[1] - step, best[1] + step):
            z = y * np.exp(-2j * np.pi * (f0 + d) * m / FS).astype(np.complex64)
            best = max(best, (_score(z, best[2])[0], float(d), best[2]))
    fit, d, h = best
    z = (x * np.exp(-2j * np.pi * (f0 + d) * n / FS)).astype(np.complex64)
    if info is not None:
        info.update(offset=f0 + d, deviation=h * BAUD / 2, fit=round(fit, 3))
    # the best timing, followed along the transmission (satellite and dongle clocks differ a little)
    m3, _ = _match(z, h, 5)
    m3 = m3.max(1) ** 2
    k = len(m3) // SPS
    g = m3[:k * SPS].reshape(-1, SPS)
    size = min(k, 401)
    if size >= 3:
        w = np.hanning(size + 2)[1:-1]
        g = signal.fftconvolve(g, w[:, None] / w.sum(), "same", axes=0)
    ph = np.angle(g @ np.exp(2j * np.pi * np.arange(SPS) / SPS)) / (2 * np.pi) * SPS
    ph = np.unwrap(ph, period=SPS)
    at = np.arange(k) * SPS + ph + 2 * SPS                 # centre 5 bits -> where that bit begins
    # 7 bits around each: windows that begin 3 bits earlier, moved by a part of a sample
    half = NBITS // 2
    at = at[(at - half * SPS >= 1) & (at + (half + 1) * SPS + 2 < len(z))]
    if not len(at):
        return np.zeros(0), at
    i0 = np.floor(at).astype(int)
    fr = (at - i0)[:, None].astype(np.float32)
    w = np.lib.stride_tricks.sliding_window_view(z, NBITS * SPS)
    v = w[i0 - half * SPS] * (1 - fr) + w[i0 - half * SPS + 1] * fr
    t, mid = templates(h, NBITS)
    r = np.abs(v @ t)
    s = r[:, mid].max(1) - r[:, ~mid].max(1)
    return s / (np.mean(np.abs(s)) + 1e-12), at


# ------------------------------------------------------------------------------------------------- bits -> packets
def crc_ok(b):
    """HDLC check sum over a packet with its two check bytes."""
    return binascii.crc_hqx(b.translate(_REV), 0xFFFF) == 0x1D0F


def crc_bytes(b):
    c = binascii.crc_hqx(b.translate(_REV), 0xFFFF) ^ 0xFFFF
    return bytes((_REV[c >> 8], _REV[c & 255]))


def scramble(bits):
    """Data bits -> channel bits (G3RUH scrambler, then NRZI: a 0 is a change)."""
    reg, lvl, out = [0] * 17, 0, []
    for b in bits:
        s = b ^ reg[11] ^ reg[16]
        reg = [s] + reg[:16]
        if not s:
            lvl ^= 1
        out.append(lvl)
    return np.array(out, np.uint8)


def descramble(ch):
    ch = np.asarray(ch, np.uint8)
    s = np.ones(len(ch), np.uint8)
    s[1:] = 1 ^ ch[1:] ^ ch[:-1]
    d = s.copy()
    d[12:] ^= s[:-12]
    d[17:] ^= s[:-17]
    return d


def packet_bits(data, flags=(20, 4)):
    """A packet without its check sum -> data bits with flags and stuffing (for the tests)."""
    b = np.unpackbits(np.frombuffer(data + crc_bytes(data), np.uint8), bitorder="little").tobytes()
    b = b.replace(b"\1\1\1\1\1", b"\1\1\1\1\1\0")
    f = b"\0\1\1\1\1\1\1\0"
    return list(f * flags[0] + b + f * flags[1])


def _packet(bits):
    """The bits between two flags -> the packet, or None."""
    b = bits.tobytes()
    if b"\1\1\1\1\1\1" in b:
        return None
    b = b.replace(b"\1\1\1\1\1\0", b"\1\1\1\1\1")
    if len(b) % 8 or len(b) < 18 * 8:
        return None
    p = np.packbits(np.frombuffer(b, np.uint8), bitorder="little").tobytes()
    return p[:-2] if crc_ok(p) else None


_ERR = (0, 1, 12, 13, 17, 18)                              # one wrong channel bit makes these data bits wrong


def packets(soft):
    """Soft channel bits -> [(packet, bits turned over, first bit)]."""
    d = descramble(soft > 0)
    raw = d.tobytes()
    fl, i = [], raw.find(b"\0\1\1\1\1\1\1\0")
    while i >= 0:
        fl.append(i)
        i = raw.find(b"\0\1\1\1\1\1\1\0", i + 1)
    out, done, until = [], 0, time.monotonic() + REPAIR_S
    for a, s in enumerate(fl):
        if s < done:
            continue
        ends = [e for e in fl[a + 1:a + 14] if e - s >= 150 and e - s < 12000][:6]
        if not ends or fl[a + 1] - s <= 8:                 # (another flag follows at once: not the start yet)
            continue
        got = next(((p, 0, e) for e in ends for p in (_packet(d[s + 8:e]),) if p is not None and header(p)), None)
        if got is None and time.monotonic() < until:
            got = _repair(d, soft, s + 8, ends[:3])
        if got is not None:
            out.append((got[0], got[1], s))
            done = got[2]
    return out


def _repair(d, soft, a, ends):
    for e in ends:
        lo = max(0, a - 18)
        weak = lo + np.argsort(np.abs(soft[lo:e]))[:16]
        for n in (1, 2, 3):
            for c in itertools.combinations(weak[:16 if n < 3 else 12], n):
                b = d[a:e].copy()
                for w in c:
                    for k in _ERR:
                        if a <= w + k < e:
                            b[w + k - a] ^= 1
                p = _packet(b)
                if p is not None and header(p):
                    return p, n, e
    return None


def frames(x, info=None):
    """Every packet in a piece of signal at 48 kHz: [(bytes, bits turned over, second it starts at)]."""
    info = {} if info is None else info
    out = []
    n = int(0.05 * FS)
    k = len(x) // n
    if k < 3:
        return out
    sp = np.abs(np.fft.fft(x[:k * n].reshape(k, n), axis=1)) ** 2
    w = n // 48                                            # 1 kHz strips, from -REACH to +REACH
    m = REACH_HZ // 1000
    strips = np.fft.fftshift(sp, axes=1)[:, n // 2 - m * w:n // 2 + m * w].reshape(k, 2 * m, w).mean(2)
    c = np.concatenate((np.zeros((k, 1)), np.cumsum(strips, 1)), 1)
    win = (c[:, 12:] - c[:, :-12]) / 12                    # power in every 12 kHz wide place the signal could be in
    at = win.argmax(1)
    inside = win[np.arange(k), at]
    side = (c[:, -1] - 12 * inside) / (2 * m - 12)
    db = 10 * np.log10((inside + 1e-20) / (side + 1e-20))
    info["snr"] = round(float(10 * np.log10(max(10 ** (min(db.max(), 60) / 10) - 1, 0.01))), 1)
    on = db > GATE_DB
    on = on | np.append(on[1:], False) | np.insert(on[:-1], 0, False)
    i = 0
    while i < k:
        if not on[i]:
            i += 1
            continue
        j = i
        while j < k and on[j]:
            j += 1
        if j - i >= 3:
            top = i + int(db[i:j].argmax())
            s, where = soft_bits(x[i * n:j * n].astype(np.complex64), info, (at[top] + 6 - m) * 1000.0)
            for p, fixed, b in packets(s) if len(s) > 200 else ():
                out.append((p, fixed, (i * n + float(where[b])) / FS))
        i = j
    return out


# ------------------------------------------------------------------------------------------------- packet -> what it says
def _call(b):
    s = "".join(chr(c >> 1) for c in b[:6]).strip()
    ssid = (b[6] >> 1) & 15
    if not CALL.match(s):                                  # some satellites forget to shift the letters
        s = b[:6].decode("latin-1").strip()
        if not CALL.match(s):
            return None
    return s + (f"-{ssid}" if ssid else "")


def header(p):
    """AX.25 addresses -> (from, to, where the contents start), or None."""
    if len(p) < 16:
        return None
    to, fr = _call(p[0:7]), _call(p[7:14])
    if to is None or fr is None:
        return None
    i = 14
    while not p[i - 1] & 1 and i + 7 <= len(p) - 1 and i < 70:       # relayed: more addresses follow
        if _call(p[i:i + 7]) is None:
            break
        i += 7
    return fr, to, i + (2 if p[i] & 3 == 3 else 1)


def parse(p, now=None):
    """A packet -> {"from", "to", "size", "type", "count", "part", "clock", "text", "hex"} (type to clock only for a space packet)."""
    h = header(p)
    if h is None:
        return None
    body = p[h[2]:]
    out = {"from": h[0], "to": h[1], "size": len(body), "type": None, "count": None, "part": "", "clock": None, "text": "", "hex": body.hex()}
    if len(body) >= 8 and body[0] >> 5 == 0:
        n = int.from_bytes(body[4:6], "big") + 7           # the length written in it against the length it has
        if n == len(body) or 0 <= len(body) - n <= 4:
            w = int.from_bytes(body[:2], "big")
            out["type"], out["count"] = w & 0x7FF, int.from_bytes(body[2:4], "big") & 0x3FFF
            out["part"] = ("middle", "first", "last", "whole")[body[2] >> 6]
            if w & 0x800 and len(body) >= 12:
                now = now or time.time()
                for order in ("big", "little"):
                    t = int.from_bytes(body[6:10], order)
                    c = min((t + e for e in (J2000, GPS0, 0, 946684800)), key=lambda c: abs(c - now))
                    if abs(c - now) < 400 * 86400 and out["clock"] is None:
                        out["clock"] = c
    runs = re.findall(rb"[\x20-\x7e]{8,}", body)
    runs = [r.decode() for r in runs if sum(chr(c).isalnum() or c == 32 for c in r) >= 0.8 * len(r)]
    out["text"] = " | ".join(runs)[:300]
    return out


# ------------------------------------------------------------------------------------------------- kept on the PC
class PacketLog:
    """What came down, kept: the newest packets, how many of each type, and a spreadsheet that only grows (space/canvas_packets.csv)."""
    KEEP = 60

    def __init__(self, folder, emit=None, name="canvas"):
        self.dir, self.emit, self.name = os.path.join(folder, "space"), emit or (lambda *a: None), name
        self.lock = threading.RLock()
        self.total, self.first_t, self.last_t = 0, None, None
        self.recent, self.types = [], {}
        self.live = {"on": False}
        self._save_t = 0.0
        try:
            with open(self._path(".json"), encoding="utf-8") as f:
                d = json.load(f)
            self.total, self.first_t, self.last_t = int(d["total"]), d.get("first_t"), d.get("last_t")
            self.recent, self.types = list(d["recent"]), dict(d["types"])
        except (OSError, ValueError, KeyError, TypeError):
            pass

    def _path(self, end):
        return os.path.join(self.dir, self.name + end)

    def save(self):
        with self.lock:
            try:
                os.makedirs(self.dir, exist_ok=True)
                with open(self._path(".json.tmp"), "w", encoding="utf-8") as f:
                    json.dump({"total": self.total, "first_t": self.first_t, "last_t": self.last_t, "recent": self.recent, "types": self.types}, f)
                os.replace(self._path(".json.tmp"), self._path(".json"))
                self._save_t = time.time()
            except OSError as e:
                log.warning("satellite packets not saved: %s", e)

    def add(self, packet, fixed=0, t=None, rx="", snr=None):
        t = t or time.time()
        d = parse(packet, t)
        if d is None:
            return None
        with self.lock:
            if any(r["hex"] == d["hex"] and abs(r["t"] - t) < 3 for r in self.recent[:8]):
                return None                                # the same packet, seen in two looks
            self.total += 1
            self.first_t, self.last_t = self.first_t or t, t
            k = f"{d['from']} type {d['type']}" if d["type"] is not None else d["from"]
            n = self.types.get(k) or {"n": 0, "from": d["from"], "type": d["type"]}
            self.types[k] = dict(n, n=n["n"] + 1, t=t, size=d["size"])
            if len(self.types) > 60:
                self.types = dict(sorted(self.types.items(), key=lambda x: -x[1]["t"])[:60])
            self.recent = [dict(d, t=t, fixed=fixed, rx=rx, snr=snr)] + self.recent[:self.KEEP - 1]
            when = lambda x: time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(x))
            p = self._path("_packets.csv")
            try:
                os.makedirs(self.dir, exist_ok=True)
                new = not os.path.exists(p)
                with open(p, "a", newline="", encoding="utf-8-sig" if new else "utf-8") as f:
                    w = csv.writer(f)
                    if new:
                        w.writerow(["UTC", "from", "to", "bytes", "packet type", "counter", "part", "satellite clock UTC", "readable text", "bits corrected", "signal dB", "receiver", "contents (hex)"])
                    w.writerow([when(t), d["from"], d["to"], d["size"], d["type"] if d["type"] is not None else "", d["count"] if d["count"] is not None else "", d["part"],
                                when(d["clock"]) if d["clock"] else "", ("'" + d["text"]) if d["text"][:1] in "=+-@" and d["text"] else d["text"], fixed, "" if snr is None else round(snr, 1), rx, d["hex"]])
            except OSError as e:                           # open in Excel: the packets are still on screen
                log.warning("packet list not written: %s", e)
            if t - self._save_t > 20:
                self.save()
        self.emit("packets", self.status())
        return d

    def set_live(self, **kw):
        self.live = dict(kw)
        self.emit("packets_live", self.live)

    def status(self):
        with self.lock:
            return {"total": self.total, "first_t": self.first_t, "last_t": self.last_t, "live": self.live, "labels": canvas.LABELS,
                    "recent": [dict(r, read=canvas.summary(bytes.fromhex(r["hex"]))) for r in self.recent[:12]],
                    "types": sorted(self.types.values(), key=lambda v: -v["n"])[:20], "folder": self.dir}


# ------------------------------------------------------------------------------------------------- live
class PacketDecoder:
    """Fed with 48 kHz complex samples; looks at the last 3 seconds every 1.75, in its own thread."""

    def __init__(self, on_frame, on_status=None):
        self.on_frame, self.on_status = on_frame, on_status or (lambda *a: None)
        self.buf, self.fed, self.new = [], 0, 0
        self.good = self.looks = 0
        self.info, self.recent = {}, {}
        self.q = queue.Queue(maxsize=4)
        self.alive = True
        self.thread = threading.Thread(target=self._worker, name="ax25sat", daemon=True)
        self.thread.start()

    def _window(self):
        x = np.concatenate(self.buf)[-int(WINDOW_S * FS):] if self.buf else np.zeros(0, np.complex64)
        self.buf = [x]
        return self.fed, x

    def process(self, iq48):
        x = np.array(iq48, np.complex64)
        self.buf.append(x)
        self.fed += len(x)
        self.new += len(x)
        if self.new >= HOP_S * FS:
            self.new = 0
            try:
                self.q.put_nowait((time.time(), *self._window()))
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

    def _look(self, t, end, x):
        info = {}
        try:
            got = frames(x, info)
        except Exception:                                  # noqa: BLE001
            log.exception("satellite packet decoder")
            return
        self.looks += 1
        self.info = info
        for p, fixed, at in got:
            pos = end - len(x) + int(at * FS)              # where in the whole reception: two looks see the same packet at the same place
            if p in self.recent and abs(pos - self.recent[p]) < FS // 10:
                continue
            self.recent[p] = pos
            self.good += 1
            try:
                self.on_frame(p, fixed, t - (len(x) / FS - at), info.get("snr"))
            except Exception:                              # noqa: BLE001
                log.exception("satellite packet")
        self.recent = {p: s for p, s in self.recent.items() if end - s < 30 * FS}
        self.on_status(self.status())

    def status(self):
        i = self.info
        return {"good": self.good, "looks": self.looks, "snr": i.get("snr"), "offset": None if i.get("offset") is None else int(i["offset"]),
                "deviation": None if i.get("deviation") is None else int(i["deviation"])}

    def finish(self):
        """What is still in the buffer gets one last look, then the thread ends."""
        try:
            if self.new > FS // 10:
                self.q.put((time.time(), *self._window()), timeout=0.5)
        except queue.Full:
            pass
        try:
            self.q.put(None, timeout=2)
        except queue.Full:
            self.alive = False
        self.thread_done(3)                                # so the last packets are counted with this pass

    def thread_done(self, wait=0.0):
        if self.thread is not threading.current_thread():
            self.thread.join(wait)
        return not self.thread.is_alive()
