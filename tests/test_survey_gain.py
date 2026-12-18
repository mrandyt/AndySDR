"""Daily HF survey: the RF gain eases down by itself while the receiver reports ADC overloads, and climbs back when it is quiet."""
import os, sys, types
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from andysdr import engine as E

fails = []
def check(name, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + name, "" if ok else extra)
    if not ok: fails.append(name)

class Dev:
    agc = False
    def __init__(s): s.sets = []; s.overloads = 0
    def gain_range(s): return (0.0, 100.0)
    def set_gain(s, g): s.sets.append(g)

def radio(gain=86.0, tag="hf", auto=False, agc=False, state="search"):
    r = types.SimpleNamespace(dev=Dev(), s={"rf_gain": gain, "agc": agc, "auto_gain": auto}, scan={"state": state},
                              freq=9_000_000, level_db=-80.0, ag_cur=None, ag_freq=None, ag_over=0, ag_t=0.0, ag_log_t=0.0, job_gain=None,
                              ag_quiet_t=None, ag_raised_t=0.0, ag_hold_t=0.0, ag_ovl_seen=0, ag_ovl_t=0.0,
                              sv_gain=None, sv_ovl_seen=None, sv_ovl_t=0.0, sv_t=0.0, sv_log_t=0.0,
                              survey={"tag": tag} if tag else None)
    r._knob = lambda: E.Radio._knob(r)
    r._ag_step = E.Radio._ag_step
    r._survey_gain_tick = lambda now: E.Radio._survey_gain_tick(r, now)
    r.decoders = types.SimpleNamespace(active=None)
    return r
tick = lambda r, t: E.Radio._autogain_tick(r, t)

# 1. a quiet survey never touches the gain
r = radio(); t = 1000.0
for _ in range(100):
    t += 0.05; tick(r, t)
check("no overloads: gain left alone", r.dev.sets == [] and r.ag_cur == 86.0, r.dev.sets)

# 2. overloads ease it down, one gentle step at a time, with a pause between steps
r.dev.overloads += 5
t += 0.05; tick(r, t)
check("an overload lowers the gain by 3 dB", r.dev.sets == [83.0], r.dev.sets)
r.dev.overloads += 5
t += 0.05; tick(r, t)
check("...and then waits for the radio to settle", r.dev.sets == [83.0], r.dev.sets)
for _ in range(60):
    r.dev.overloads += 3
    t += 0.5; tick(r, t)
check("steps continue while it keeps overloading", r.dev.sets[:3] == [83.0, 80.0, 77.0], r.dev.sets[:3])
check("but never more than 20 dB below the knob", min(r.dev.sets) == 66.0 and r.ag_cur == 66.0, (min(r.dev.sets), r.ag_cur))
check("and never above it", max(r.dev.sets) <= 86.0)
check("the gain it reached is remembered for the next sweep", r.sv_gain == 66.0)

# 3. quiet again: climbs back one step per two minutes, never above the knob
n = len(r.dev.sets)
for _ in range(20):
    t += 5; tick(r, t)
check("a quiet minute or so changes nothing", len(r.dev.sets) == n, r.dev.sets[n:])
t += 130; tick(r, t)
check("after two quiet minutes it climbs one step", r.dev.sets[n:] == [69.0], r.dev.sets[n:])
for _ in range(20):
    t += 130; tick(r, t)
check("...up to the knob and no further", r.ag_cur == 86.0 and max(r.dev.sets) == 86.0, (r.ag_cur, r.dev.sets[-3:]))

# 4. survey ends: the ordinary rules put the knob back
r.dev.overloads += 50
t += 3; tick(r, t)
low = r.dev.sets[-1]
check("eased down again by a new overload", low == 83.0, r.dev.sets[-3:])
r.survey = None; r.scan["state"] = "manual"
t += 0.05; tick(r, t)
check("the survey over: the knob's value comes back", r.dev.sets[-1] == 86.0 and r.ag_cur is None, (r.dev.sets[-2:], r.ag_cur))
check("and the overload count starts afresh next time", r.sv_ovl_seen is None)

# 5. next sweep starts from the remembered gain, and overloads counted in between do not count
r.dev.overloads += 500
r.survey = {"tag": "hf"}; r.scan["state"] = "search"
t += 0.05; tick(r, t)
check("a new sweep starts from the gain it had reached", r.dev.sets[-1] == 83.0 and r.ag_cur == 83.0, (r.dev.sets[-2:], r.ag_cur))
n = len(r.dev.sets)
for _ in range(20):
    t += 0.05; tick(r, t)
check("overloads from before it started are not counted", len(r.dev.sets) == n)

# 6. not for other scans, jobs, or the software AGC
for name, kw in (("an ordinary band survey", dict(tag="")), ("the software AGC", dict(agc=True))):
    r2 = radio(**kw); r2.dev.overloads = 0
    t2 = 5000.0
    for _ in range(5):
        t2 += 1; tick(r2, t2)
    r2.dev.overloads += 100
    for _ in range(5):
        t2 += 3; tick(r2, t2)
    check(name + ": gain untouched", r2.dev.sets == [], r2.dev.sets)
r3 = radio(); r3.job_gain = 40.0
r3.dev.overloads = 0; t3 = 6000.0
for _ in range(3):
    t3 += 1; tick(r3, t3)
r3.dev.overloads += 100
for _ in range(5):
    t3 += 3; tick(r3, t3)
check("a satellite pass's own gain is left alone", r3.dev.sets == [], r3.dev.sets)

# 7. the receiver re-opened (its count starts again from 0)
r4 = radio(); t4 = 7000.0
r4.dev.overloads = 900
t4 += 1; tick(r4, t4)
r4.dev.overloads = 0
t4 += 3; tick(r4, t4)
check("a receiver re-opened does not look like an overload", r4.dev.sets == [], r4.dev.sets)

print("ALL OK" if not fails else "FAILED: %s" % fails)
sys.exit(1 if fails else 0)
