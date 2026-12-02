"""Meteor scatter: short 1 kHz pings in noise are counted with their length, strength and Doppler; noise is not."""
import os
import sys
import tempfile
import numpy as np
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from andysdr import meteorscatter as ms  # noqa: E402

fails = []


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)


check("active only near 143.050 in USB/CW", ms.active(143049000, "USB") and not ms.active(143049000, "NFM") and not ms.active(145e6, "USB"))
t = [1_800_000_000.0]
d = tempfile.mkdtemp()
mc = ms.MeteorCounter(d, clock=lambda: t[0])
rng = np.random.default_rng(2)
pings = []
fs = 48000
plan = [(2.0, 0.3, 1080.0), (5.0, 1.5, 950.0), (9.0, 0.2, 1010.0)]     # (start s, length s, tone Hz)
n = fs * 12
x = rng.normal(0, 0.05, n)
tt = np.arange(n) / fs
for st, ln, f in plan:
    m = (tt >= st) & (tt < st + ln)
    x[m] += 0.05 * np.sin(2 * np.pi * f * tt[m])
for i in range(0, n, 2400):
    t[0] = 1_800_000_000.0 + i / fs
    pings += mc.feed(x[i:i + 2400], 143049000)
print(pings)
check("three pings counted", len(pings) == 3)
check("lengths about right", len(pings) == 3 and abs(pings[1]["secs"] - 1.5) <= 0.25 and pings[0]["secs"] <= 0.5)
check("Doppler from the 1 kHz carrier", len(pings) == 3 and abs(pings[0]["doppler"] - 80) <= 15 and abs(pings[1]["doppler"] + 50) <= 15)
check("hour count", mc.counts()["hour"] == 3)
files = os.listdir(d)
check("daily spreadsheet written", len(files) == 1 and open(os.path.join(d, files[0])).read().count("\n") == 4)
mc2 = ms.MeteorCounter(None, clock=lambda: t[0])
y = rng.normal(0, 0.05, fs * 10)
got = []
for i in range(0, len(y), 2400):
    got += mc2.feed(y[i:i + 2400], 143049000)
check("noise alone: no pings", got == [])
print("FAILED: " + ", ".join(fails) if fails else "ALL PASS")
sys.exit(1 if fails else 0)
