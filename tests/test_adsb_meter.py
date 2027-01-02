"""The ADS-B signal meter is steady although aircraft send in bursts (2 Jan 2027)."""
import os, random, sys, tempfile
os.environ["APPDATA"] = os.environ["HOME"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from andysdr.adsbrx import AdsbRx
from andysdr.receivers import _calm
fails = 0
def check(n, ok, extra=""):
    global fails; print(("PASS " if ok else "FAIL ") + n, "" if ok else extra); fails += 0 if ok else 1
import math
rx = AdsbRx.__new__(AdsbRx); rx.level = None; rnd = random.Random(1); raw, out = [], []
for i in range(600):
    p = 10 ** (-2.2) * (1 + rnd.choice([0, 0, 0.3, 1.5, 3])); raw.append(10 * math.log10(p)); rx.level = rx._smooth_level(p, 100 + i * 0.1); out.append(rx.level)
step = max(abs(a - b) for a, b in zip(out[100::10], out[110::10]))
check("raw blocks jump by several dB", max(raw) - min(raw) > 5); check("the meter moves less than 1 dB from second to second", step < 1.0, step)
for i in range(200): rx.level = rx._smooth_level(1e-5, 200 + i * 0.1)
check("a real change still shows within 20 s", rx.level < -45, rx.level)
rx.level = None; check("a fresh start begins at the real level", rx._smooth_level(1e-3, 500) == -30.0)
check("rates are readable", [_calm(x) for x in (831.6, 47.3, None, 0)] == [830, 47, 0, 0])
print("ALL PASS" if not fails else f"{fails} FAILED"); sys.exit(1 if fails else 0)
