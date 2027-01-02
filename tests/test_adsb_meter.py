"""The ADS-B signal meter: steady, and as strong as the aircraft are (2 Jan 2027)."""
import os, sys, tempfile, types
os.environ["APPDATA"] = os.environ["HOME"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import numpy as np
from andysdr.adsbrx import AdsbRx
from andysdr.adsb import Tracker
from andysdr.receivers import _calm
fails = 0
def check(n, ok, extra=""):
    global fails; print(("PASS " if ok else "FAIL ") + n, "" if ok else extra); fails += 0 if ok else 1
rng = np.random.default_rng(1)
def rx(strength):
    r = AdsbRx.__new__(AdsbRx); r.level = r.snr = r._noise = r._strong = None; r._m_t = 0.0
    r.radio = types.SimpleNamespace(adsb=types.SimpleNamespace(tracker=types.SimpleNamespace(strength=lambda now: strength[0]))); return r
def block(noise_db, bursts, amp_db, n=65536):
    x = (rng.normal(size=n) + 1j * rng.normal(size=n)) * 10 ** (noise_db / 20) / np.sqrt(2) + 0.02
    for _ in range(bursts):
        i = rng.integers(0, n - 240); x[i:i + 240] += 10 ** (amp_db / 20) * (rng.random(240) > .5)
    return x.astype(np.complex64)
s = [-4.0]; r = rx(s); raw, out = [], []
for i in range(100):
    b = block(-24, int(rng.integers(0, 40)), -4); raw.append(10 * np.log10(np.mean(np.abs(b) ** 2))); r._meter(b, 1000 + i * .1); out.append(r.snr)
check("one block after the other jumps by many dB", max(raw) - min(raw) > 5, max(raw) - min(raw))
check("the meter stands still", max(out[30:]) - min(out[30:]) < 1, (min(out[30:]), max(out[30:])))
check("and reads the aircraft over the noise: 20 dB", abs(r.snr - 20) < 1.5 and r.level == -4.0, (r.snr, r.level))
s[0] = None
for i in range(200): r._meter(block(-24, 0, 0), 1010 + i * .1)
check("nobody heard: down to nothing within 20 s", r.snr < 0.5, r.snr)
t = Tracker({}, lambda *a: None); A = lambda rssi, seen: types.SimpleNamespace(rssi=rssi, seen=seen)
check("no aircraft", t.strength(100) is None)
t.ac = {i: A(v, seen) for i, (v, seen) in enumerate([(-3, 99), (-5, 98), (-30, 99), (-1, 50)])}
check("the strongest ones heard just now count", abs(t.strength(100, top=2) + 4) < 1e-9, t.strength(100, top=2))
check("rates are readable", [_calm(x) for x in (831.6, 47.3, None, 0)] == [830, 47, 0, 0])
print("ALL PASS" if not fails else f"{fails} FAILED"); sys.exit(1 if fails else 0)
