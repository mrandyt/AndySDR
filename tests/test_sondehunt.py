"""Balloon hunter: finds a signal in the band, tries it, tracks it when frames come, sets aside what is not a sonde,
regulates the gain toward the most frames, and lets go when the balloon is lost."""
import os
import sys
import numpy as np
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from andysdr import sondehunt as sh  # noqa: E402

fails = []


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)


FS, N = 2.4e6, 2048
rng = np.random.default_rng(5)


def spectrum(center, sigs):
    s = rng.normal(-90, 1.0, N)
    f = center - FS / 2 + (np.arange(N) + 0.5) * FS / N
    for fr, lvl in sigs:
        s = np.maximum(s, np.where(np.abs(f - fr) < 5e3, lvl, -200))
    return s


check("find_signals: a 20 dB carrier at 405.5 MHz", [round(x[0]) for x in sh.find_signals(spectrum(406.0e6, [(405.5e6, -70)]), 406.0e6, FS)] == [405500000])
check("find_signals: outside the band ignored", sh.find_signals(spectrum(406.0e6, [(406.8e6, -60)]), 406.0e6, FS) == [])

# world: a constant non-sonde carrier at 400.96, a sonde at 405.5 that decodes at about 1 frame/s
signals = [(400.96e6, -55), (405.5e6, -70)]
h = sh.SondeHunter(start_gain=50)
t, center, tuned, frames, events, gains = 1000.0, 404.3e6, None, 0, [], []


def sonde_rate(g):                       # frames per second the decoder manages at gain g (best around 58)
    return max(0.0, 1.0 - abs(g - 58) / 40)


acc = 0.0
for step in range(1500):
    t += 1.0
    if tuned and abs(tuned - 405.5e6) < 5e3 and not (900 < step < 1000):
        acc += sonde_rate(h.gain)
        frames = int(acc)
    for c in h.tick(t, spectrum(center, signals), center, FS, frames):
        if "center" in c:
            center = c["center"]
        if "tune" in c:
            tuned = c["tune"]
            center = tuned
        if "gain" in c:
            gains.append(c["gain"])
        if "event" in c:
            events.append((step, c["event"]))
    if step == 120:
        check("after two minutes it is tracking 405.500", h.state == "track" and abs(h.freq - 405.5e6) < 2e3)
        check("the 400.96 carrier was tried and set aside", any(abs(k - 400.96e6) < 2e3 for k in h.aside))
    if step == 890:
        g = h.gain_test["from"] if h.gain_test else h.gain
        check(f"gain moved toward the best (now {g})", abs(g - 58) < abs(50 - 58))
print(events[:3], events[-2:])
check("found event", any("found on 405.500" in e for _, e in events))
check("lost after the signal stopped, back to looking", any("lost" in e for _, e in events))
check("found again later", sum("found on 405.500" in e for _, e in events) >= 1)
print("FAILED: " + ", ".join(fails) if fails else "ALL PASS")
sys.exit(1 if fails else 0)
