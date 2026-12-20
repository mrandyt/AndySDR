"""Stepping the discone along a band tunes in software while the channel stays inside the dongle's stream: no retune,
no samples thrown away (each step used to retune the dongle and drop 0.3 s - the waterfall froze while stepping)."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from andysdr import rx3 as R

fails = []
def check(name, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + name, "" if ok else extra)
    if not ok: fails.append(name)

class Dev:
    def __init__(self): self.center = None; self.retunes = 0; self.gains = []
    def set_center(self, f): self.center = f; self.retunes += 1
    def set_gain(self, g): self.gains.append(g)

class MRX:
    mode = "NFM"
    def set_mode(self, m): self.mode = m

r = R.Rx3.__new__(R.Rx3)
r.m_freq = 165_050_000; r.m_mode = "NFM"; r.m_gain = 33; r.mrx = MRX(); r.center = 0; r.discard = 0; r._retune = True
r.cfg = lambda: {"gain": 33}
d = Dev()
r._man_apply_tune(d)
check("first tune retunes the dongle (channel 250 kHz off its centre)", d.retunes == 1 and d.center == 165_300_000 and r.discard == 3)
r.discard = 0
for i in list(range(1, 13)) + list(range(11, -17, -1)):   # down 12 channels, then up 28 (150 kHz down, 200 kHz up)
    r.m_freq = 165_050_000 - i * 12500; r._man_apply_tune(d)
check("40 steps inside the stream: no retune, nothing discarded", d.retunes == 1 and r.discard == 0, (d.retunes, r.discard))
check("... and the gain is not re-sent each step", len(d.gains) == 1)
r.m_freq = 164_700_000; r._man_apply_tune(d)            # 600 kHz from the centre: outside the stream
check("a channel outside the stream retunes", d.retunes == 2 and d.center == 164_950_000 and r.discard == 3)
r.discard = 0
r.m_freq = d.center - 20000; r._man_apply_tune(d)       # right on the DC spike
check("a channel on the dongle's DC spike retunes (never listen on the spike)", d.retunes == 3 and abs(r.m_freq - d.center) >= R.MAN_KEEP_MIN)
r.discard = 0
r.m_gain = 20; r.m_freq = d.center - 200000; r._man_apply_tune(d)
check("a gain change is applied (and the settling samples skipped) without a retune", d.retunes == 3 and d.gains[-1] == 20 and r.discard == 3)
d.center = 100_000_000                                  # another job (ADS-B, a pass) moved the dongle meanwhile
r.discard = 0; r.m_freq = 164_900_000; r._man_apply_tune(d)
check("the dongle moved by another job: it is retuned, not trusted", d.retunes == 4 and d.center != 100_000_000 and abs(r.m_freq - d.center) >= R.MAN_KEEP_MIN and abs(r.m_freq - d.center) <= R.MAN_KEEP_MAX, (d.retunes, d.center))
r.mrx = MRX(); r.m_freq = d.center - 100000; r._man_apply_tune(d)
check("a new manual receiver (manual mode restarted): retuned once", d.retunes == 5)
d2 = Dev(); r.m_freq = d.center - 100000 if d.center else 165e6; r._man_apply_tune(d2)
check("a different dongle object (reopened): retuned", d2.retunes == 1)

# Scrolling must use the WHOLE picture (20 Dec: the marker only travelled across the left half).
def fresh(f0):
    q = R.Rx3.__new__(R.Rx3)
    q.m_freq = f0; q.m_mode = "NFM"; q.m_gain = 33; q.mrx = MRX(); q.center = 0; q.discard = 0; q._retune = True
    q.cfg = lambda: {"gain": 33}
    dv = Dev(); q._man_apply_tune(dv); return q, dv
def sweep(q, dv, step, n):
    offs = []
    for _ in range(n):
        q.m_freq += step; q._man_apply_tune(dv); offs.append(q.m_freq - dv.center)
    return offs
q, dv = fresh(165_050_000)
check("a fresh start still puts the channel 250 kHz below the centre", q.m_freq - dv.center == -R.MAN_OFFSET)
up = sweep(q, dv, 12500, 140)
check("scrolling up: the marker reaches the right-hand side", max(up) >= 300000, max(up))
check("scrolling up: ... and the left-hand side", min(up) <= -300000, min(up))
check("scrolling up: it never sits on the DC spike", all(abs(o) >= R.MAN_KEEP_MIN for o in up), [o for o in up if abs(o) < R.MAN_KEEP_MIN])
check("scrolling up: each recentre is rare (a few retunes, not one per step)", dv.retunes <= 10, dv.retunes)
down = sweep(q, dv, -12500, 140)
check("scrolling down: the marker reaches both sides", max(down) >= 300000 and min(down) <= -300000, (min(down), max(down)))
check("scrolling down: it never sits on the DC spike", all(abs(o) >= R.MAN_KEEP_MIN for o in down))
q2, dv2 = fresh(165_050_000)
q2.m_freq = 120_000_000; q2._man_apply_tune(dv2)
check("a big jump (typed frequency) keeps the old 250 kHz-below placement", q2.m_freq - dv2.center == -R.MAN_OFFSET)
q3, dv3 = fresh(165_050_000); q3.center = 0
dv3.center = 0
q3.m_freq = 165_050_000 + 400_000; q3._man_apply_tune(dv3)
check("a 400 kHz jump counts as a jump, not a step", q3.m_freq - dv3.center == -R.MAN_OFFSET)

print("ALL PASS" if not fails else "FAILED: " + "; ".join(fails))
sys.exit(1 if fails else 0)
