"""The LRPT software filter: passes the channel, rejects what lies outside it, notches one interferer, and keeps
its memory across blocks so that cutting a stream into pieces gives the same result as filtering it whole."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import numpy as np
from andysdr import lrptfilter as L

fails = 0
FS = 240000.0


def check(name, ok, extra=""):
    global fails
    print(("PASS " if ok else "FAIL ") + name, "" if ok else extra)
    fails += 0 if ok else 1


def tone(f, n, fs=FS):
    t = np.arange(n) / fs
    return np.exp(2j * np.pi * f * t).astype(np.complex64)


def power_db(x):
    return 10 * np.log10(np.mean(np.abs(x) ** 2) + 1e-20)


# 1. response shape
h = L.build_taps(FS)
g = L.response_db(h, FS, [0, 30000, 60000, 110000, 115000])
check("channel centre passes (about 0 dB)", abs(g[0]) < 0.5, str(g))
check("30 kHz off centre still passes", abs(g[1]) < 0.5, str(g))
check("outside the channel (110-115 kHz) is rejected by 40 dB or more", g[3] < -40 and g[4] < -40, str(g))

hn = L.build_taps(FS, notch_hz=20000)
gn = L.response_db(hn, FS, [0, 20000, 30000])
check("notch removes a tone at 20 kHz (below -40 dB)", gn[1] < -40, str(gn))
check("notch leaves the channel centre alone", abs(gn[0]) < 1.0, str(gn))
check("notch leaves 30 kHz alone", abs(gn[2]) < 1.0, str(gn))

# 2. block-wise filtering equals whole-signal filtering
rng = np.random.default_rng(3)
x = (rng.standard_normal(20000) + 1j * rng.standard_normal(20000)).astype(np.complex64)
f1 = L.LrptFilter(FS)
f1.configure(True, 20000)
whole = f1.process(x)
f2 = L.LrptFilter(FS)
f2.configure(True, 20000)
parts = np.concatenate([f2.process(x[i:i + 3000]) for i in range(0, len(x), 3000)])
check("blockwise output matches whole-signal output", np.allclose(whole, parts, atol=1e-4),
      str(np.max(np.abs(whole - parts))))

# 3. off means untouched
f3 = L.LrptFilter(FS)
f3.configure(False)
check("disabled filter returns the samples unchanged", f3.process(x) is x)

# 4. an out-of-band tone is cut, an in-band tone passes
f4 = L.LrptFilter(FS)
f4.configure(True)
n = 48000
inb = f4.process(tone(10000, n))
f4.reset()
oob = f4.process(tone(100000, n))
p_in, p_out = power_db(inb[5000:]), power_db(oob[5000:])
check("in-band tone passes (within 1 dB)", abs(p_in) < 1.0, str(p_in))
check("out-of-band tone is cut by 40 dB or more", p_out < -40, str(p_out))

# 5. changing the notch rebuilds the taps
f5 = L.LrptFilter(FS)
f5.configure(True, None)
h_before = f5._h.copy()
f5.configure(True, 15000)
check("changing the notch rebuilds the taps", len(h_before) != len(f5._h) or not np.allclose(h_before, f5._h))

print("ALL PASSED" if fails == 0 else f"{fails} FAILED")
sys.exit(1 if fails else 0)
