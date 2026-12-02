"""MPT1327: codeword check, message parsing and FFSK decoding of a synthetic control channel with noise."""
import os
import sys
import numpy as np
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from andysdr import mpt1327 as mp  # noqa: E402

fails = []


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)


def cw(info48):
    w = info48 << 16
    return w | mp.checkbits(w)


def gtc(pfix, ident1, chan, ident2):
    return cw((1 << 47) | (pfix << 40) | (ident1 << 27) | (0 << 26) | (0 << 25) | (chan << 15) | (ident2 << 2))


def other(pfix, ident1, cat, typ, func, ident2=0):
    return cw((1 << 47) | (pfix << 40) | (ident1 << 27) | (1 << 26) | (cat << 23) | (typ << 21) | (func << 18) | (ident2 << 5))


g = gtc(12, 1234, 345, 2001)
check("valid codeword passes", mp.valid(g))
check("one flipped bit fails", not mp.valid(g ^ (1 << 30)))
m = mp.parse(g)
check("GTC parsed", m["msg"] == "GTC" and m["pfix"] == 12 and m["ident1"] == 1234 and m["chan"] == 345 and m["ident2"] == 2001)
m = mp.parse(other(12, 100, 0, 1, 0, 2002))
check("ACK parsed", m["msg"] == "ACK" and m["ident2"] == 2002)
check("describe GTC", mp.describe(mp.parse(g)) == ("12/2001", "12/1234", "Call set up on channel 345"))


def bits_of(w, n=64):
    return [(w >> (n - 1 - i)) & 1 for i in range(n)]


rng = np.random.default_rng(4)
stream = [1, 0] * 20 + bits_of(mp.SYNC, 16)
for slot in range(8):                                    # control channel: 128-bit slots, a system codeword then an address codeword
    stream += bits_of(int(rng.integers(0, 2 ** 63)), 64)
    w = other(12, 8191, 0, 0, 0) if slot % 2 == 0 else (gtc(12, 1234, 345, 2001) if slot == 3 else other(12, 77, 0, 2, 0, 2003))
    stream += bits_of(w)
stream += [1, 0] * 20


def ffsk(bits, fs=48000):
    ph, out = 0.0, []
    spb = fs // 1200
    for b in bits:
        f = 1200 if b else 1800
        t = np.arange(spb)
        out.append(np.sin(ph + 2 * np.pi * f * t / fs))
        ph += 2 * np.pi * f * spb / fs
    return np.concatenate(out)


x = 0.3 * ffsk(stream) + rng.normal(0, 0.08, len(stream) * 40)
x = np.concatenate((rng.normal(0, 0.08, 1234), x))
dec = mp.Mpt1327(clock=lambda: 1000.0)
got = []
for i in range(0, len(x), 4800):
    got += dec.feed(x[i:i + 4800])
print([(m["msg"], m.get("chan")) for m in got])
check("GTC decoded", any(m["msg"] == "GTC" and m["chan"] == 345 and m["ident2"] == 2001 for m in got))
check("AHY decoded", any(m["msg"] == "AHY" and m["ident2"] == 2003 for m in got))
check("Aloha marks a control channel, not a message", dec.status()["control"] and not any(m["msg"].startswith("ALH") for m in got))
check("repeats are not reported twice", sum(1 for m in got if m["msg"] == "GTC") == 1)
dec = mp.Mpt1327(clock=lambda: 1000.0)
y = rng.normal(0, 0.3, 48000 * 20)
noise = []
for i in range(0, len(y), 4800):
    noise += dec.feed(y[i:i + 4800])
check("20 s of noise: nothing", noise == [] and not dec.status()["control"])
print("FAILED: " + ", ".join(fails) if fails else "ALL PASS")
sys.exit(1 if fails else 0)
