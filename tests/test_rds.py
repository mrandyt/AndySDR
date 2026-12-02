"""RDS from a synthetic FM multiplex: pilot, audio, noise and a 57 kHz RDS signal 0.5 Hz off, random carrier phase."""
import os
import sys
import numpy as np
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from andysdr import rds  # noqa: E402

fails = []


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)


def block(data, kind):
    return (data << 10) | (rds.checkword(data) ^ rds.OFFSETS[kind])


check("offset A detected", rds.block_kind(block(0xC201, "A")) == "A")
check("damaged block rejected", rds.block_kind(block(0xC201, "A") ^ 0x100) is None)


def groups(pi, ps, rt, pty=10):
    out = []
    for seg in range(4):                                      # 0A: station name, 2 characters each
        b = (0 << 12) | (pty << 5) | seg
        out.append((pi, b, 0xE0CD, (ord(ps[seg * 2]) << 8) | ord(ps[seg * 2 + 1])))
    rt = rt.ljust(64)[:64]
    for seg in range(8):                                       # 2A: radio text, 4 characters each (first 32 chars)
        b = (2 << 12) | (pty << 5) | seg
        c = (ord(rt[seg * 4]) << 8) | ord(rt[seg * 4 + 1])
        d = (ord(rt[seg * 4 + 2]) << 8) | ord(rt[seg * 4 + 3])
        out.append((pi, b, c, d))
    return out


def bits_for(gs):
    bits = []
    for a, b, c, d in gs:
        for data, kind in ((a, "A"), (b, "B"), (c, "C"), (d, "D")):
            w = block(data, kind)
            bits += [(w >> (25 - i)) & 1 for i in range(26)]
    return bits


def mpx(bits, seed=3, off_hz=0.5, snr_noise=0.02):
    rng = np.random.default_rng(seed)
    t_prev, sym = 0, []
    for d in bits:                                             # differential encoding
        t_prev ^= d
        sym.append(t_prev)
    spb = rds.FS_IN / rds.BAUD
    n = int(len(sym) * spb)
    k = np.arange(n)
    pos = k / spb
    idx = np.minimum(pos.astype(int), len(sym) - 1)
    half = (pos - idx) < 0.5
    s = np.where(np.array(sym)[idx] == 1, 1.0, -1.0) * np.where(half, 1.0, -1.0)   # biphase
    t = k / rds.FS_IN
    sub = s * np.cos(2 * np.pi * (57000 + off_hz) * t + 1.1)
    audio = 0.4 * np.sin(2 * np.pi * 1000 * t) + 0.3 * np.sin(2 * np.pi * 7000 * t)
    pilot = 0.1 * np.sin(2 * np.pi * 19000 * t)
    return audio + pilot + 0.05 * sub + rng.normal(0, snr_noise, n)


gs = groups(0xC201, "BBC R2  ", "Ken Bruce with the PopMaster quiz") * 4
x = mpx(bits_for(gs))
dec = rds.RdsDecoder()
for i in range(0, len(x), 24000):
    dec.feed(x[i:i + 24000])
inf = dec.info() or {}
print(inf)
check("PI found", inf.get("pi") == "C201")
check("station name", inf.get("ps") == "BBC R2")
check("radio text", inf.get("rt", "").startswith("Ken Bruce with the PopMaster"))
check("programme type", inf.get("pty") == "Pop music")
check("most groups decoded", inf.get("groups", 0) >= 40)

dec = rds.RdsDecoder()
x = np.random.default_rng(9).normal(0, 0.3, 240000 * 3)
for i in range(0, len(x), 24000):
    dec.feed(x[i:i + 24000])
check("noise gives nothing", dec.info() is None)
print("FAILED: " + ", ".join(fails) if fails else "ALL PASS")
sys.exit(1 if fails else 0)
