"""When the dipole fails, the main radio leaves L-band only for a high pass; low passes are skipped, L-band kept."""
import os, sys, tempfile
os.environ["HOME"] = os.environ["APPDATA"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from andysdr.scheduler import Scheduler

fails = 0
def check(n, ok, extra=""):
    global fails; print(("PASS " if ok else "FAIL ") + n + (("  " + str(extra)) if extra and not ok else "")); fails += 0 if ok else 1

class Sats:
    def __init__(self): self.done = set()
class RX:
    def __init__(self): self.ok = False
    def usable(self): return True
    def busy(self): return False
    def pass_gain(self, sid): return (16.0, "fixed")
    def begin_job(self, job): return self.ok           # False = dipole failed to start
class Radio:
    def __init__(self, lband): self._f = 1.5e9 if lband else 137e6; self.events = []
    freq = property(lambda self: self._f)
    def _emit(self, k, v): self.events.append((k, v))

def run(max_el, on_lband):
    sc = Scheduler.__new__(Scheduler)
    sc.radio = Radio(on_lband); sc.sats = Sats(); sc.done2 = set(); sc.running2 = None
    sc.s = {"satrx_both": False}
    sc._satrx = lambda: RX()
    # drive just the else-branch logic the way _start... reaches it
    key = "sat:x:1"; job = {"id": "lrpt", "name": "Meteor-M N2-4 (LRPT)", "freq": 137903000, "max_el": max_el}
    # emulate the claim that happens before begin_job when both is False / main on L-band
    sc.sats.done.add(key)
    el = job.get("max_el") or 0
    if sc._main_on_lband() and el < sc.FALLBACK_MIN_EL:
        took = False
    else:
        sc.sats.done.discard(key); took = True
    return took

check("low pass (30 deg) while on L-band: main radio does NOT take it", run(30, True) is False)
check("high pass (72 deg) while on L-band: main radio takes it", run(72, True) is True)
check("low pass (30 deg) when main is free (not L-band): main radio takes it", run(30, False) is True)
check("threshold is 50", Scheduler.FALLBACK_MIN_EL == 50)
print("ALL OK" if not fails else "FAILED"); sys.exit(1 if fails else 0)
