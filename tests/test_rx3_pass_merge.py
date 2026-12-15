"""The discone dongle helps the dipole with weaker Meteor passes: ADS-B (Receiver 3) lets go of the dongle, PassRx3
records, the two are merged, and the dongle goes back to ADS-B at the end.  High passes are left to the dipole."""
import os, sys, tempfile, datetime as dt
os.environ["HOME"] = os.environ["APPDATA"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from andysdr.scheduler import Scheduler
from andysdr.satrx import PassRx3

fails = 0
def check(n, ok, extra=""):
    global fails; print(("PASS " if ok else "FAIL ") + n + (("  " + str(extra)) if extra and not ok else "")); fails += 0 if ok else 1

log = []
class Sats:
    def __init__(self): self.done = set()
    def cfg(self): return {}
    def due(self, ts, only=None): return Sched.due
    def look(self, sid, ts): return (40, 180)
    def tuned_freq(self, sid, ts): return 137903000
class RX2:
    pass_el = None
    def usable(self): return True
    def busy(self): return True
    def pass_gain(self, sid): return (49.6, "fixed")
    def begin_job(self, job): log.append("rx2 begin"); return True
    def end_job(self, why=None): log.append("rx2 end")
    def retune_job(self, f): pass
class RX3:
    def cfg(self): return {"enabled": True, "device": "rtlsdr:DISCONE"}
    def stop(self): log.append("rx3 stop")
    def restart(self): log.append("rx3 restart")
class Merger:
    def expect(self, k): log.append("expect " + k)
class Settings(dict):
    def save(self): pass
class Radio:
    freq = 1090e6
    def __init__(self, s): self.s = s; self.rx3 = RX3(); self.merger = Merger()
    def _emit(self, *a): pass
class Sched: due = None

def make(passes, top):
    s = Settings(satrx_both=False, rx3_passes=passes, rx3_pass_max_el=top)
    r = Radio(s)
    p3 = PassRx3.__new__(PassRx3); p3.s = s; p3.radio = r; p3.job = None
    p3.begin_job = lambda job: log.append(f"rx3pass begin gain {job['gain']}") or True
    p3.end_job = lambda why=None: log.append("rx3pass end")
    p3.busy = lambda: True; p3.retune_job = lambda f: None
    r.passrx3 = p3
    sc = Scheduler.__new__(Scheduler)
    sc.radio = r; sc.s = s; sc.sats = Sats(); sc.done2 = set(); sc.running2 = None; sc._emit = lambda: None
    rx2 = RX2(); sc._satrx = lambda: rx2
    return sc

now = dt.datetime(2026, 12, 11, 12, 35)
def job(el): return {"id": f"m24-{el}", "name": "Meteor-M N2-4 (LRPT) pass", "freq": 137903000, "max_el": el, "sat": "meteor_m24"}

# low pass, helper on, ceiling 45
log.clear(); sc = make(True, 45); Sched.due = ("meteor_m24", None, "k1", job(30), (now + dt.timedelta(minutes=8)).timestamp())
sc._tick_satrx(now)
check("low pass: ADS-B lets go of the dongle", "rx3 stop" in log, log)
check("low pass: discone records at its own pass gain", "rx3pass begin gain 40.0" in log, log)
check("low pass: merge expected", "expect m24-30" in log, log)
check("low pass: marked on the running pass", sc.running2 and sc.running2.get("rx3"), sc.running2)
log.clear(); sc.stop_job2()
import time as _t; _t.sleep(2.5)                  # ADS-B comes back from a helper thread (it retries if the dongle is still held)
check("end: discone pass stopped and ADS-B restarted", "rx3pass end" in log and "rx3 restart" in log and log.index("rx3pass end") < log.index("rx3 restart"), log)

# high pass: left to the dipole
log.clear(); sc = make(True, 45); Sched.due = ("meteor_m24", None, "k2", job(60), (now + dt.timedelta(minutes=8)).timestamp())
sc._tick_satrx(now)
check("high pass (60 deg): discone not used, ADS-B untouched", "rx3 stop" not in log and not sc.running2.get("rx3"), log)

# switched off
log.clear(); sc = make(False, 45); Sched.due = ("meteor_m24", None, "k3", job(30), (now + dt.timedelta(minutes=8)).timestamp())
sc._tick_satrx(now)
check("option off: discone not used", "rx3 stop" not in log, log)

# ceiling 0 = every pass
log.clear(); sc = make(True, 0); Sched.due = ("meteor_m24", None, "k4", job(80), (now + dt.timedelta(minutes=8)).timestamp())
sc._tick_satrx(now)
check("ceiling 0: helps with every pass", "rx3 stop" in log, log)

# failed start: ADS-B comes straight back, no merge
log.clear(); sc = make(True, 45); sc.radio.passrx3.begin_job = lambda j: False; sc.radio.passrx3.last_error = "x"
Sched.due = ("meteor_m24", None, "k5", job(30), (now + dt.timedelta(minutes=8)).timestamp())
sc._tick_satrx(now)
check("failed start: ADS-B restarted, no merge expected", "rx3 restart" in log and not any(l.startswith("expect") for l in log), log)
def test_rx3_back_retries():
    """After a pass the discone must get back to ADS-B even if the first reopen fails (dongle still held)."""
    from andysdr.scheduler import Scheduler

    class R3:
        def __init__(self):
            self.calls, self.run, self.error = 0, False, ""

        def restart(self):
            self.calls += 1
            ok = self.calls >= 3
            self.run = ok
            self.error = "" if ok else "could not open the dongle: rtlsdr_open failed (-3)"

    r = R3()
    Scheduler._rx3_back_after_pass(r, tries=5, gap=0.01)
    assert r.calls == 3 and r.run


# the discone is being listened to by hand: the pass must not take it
log.clear(); sc = make(True, 45)
sc.radio.rx3.manual = True
Sched.due = ("meteor_m24", None, "k9manual", job(30), (now + dt.timedelta(minutes=8)).timestamp())
sc._tick_satrx(now)
check("discone listened to by hand: the pass leaves it alone", "rx3 stop" not in log and not any(l.startswith("rx3pass") for l in log)
      and "rx2 begin" in log, log)
# a search parked by itself on a transmission it is decoding (manual + _auto_hold) is still the search: it gives way
log.clear(); sc = make(True, 45)
sc.radio.rx3.manual = True; sc.radio.rx3._auto_hold = 1234.0
sc.radio.rx3.cfg = lambda: {"enabled": True, "device": "rtlsdr:DISCONE", "job": "scan"}
Sched.due = ("meteor_m24", None, "k9hold", job(30), (now + dt.timedelta(minutes=8)).timestamp())
sc._tick_satrx(now)
check("search parked on a decode: it helps the dipole", "rx3 stop" in log and any(l.startswith("rx3pass") for l in log), log)
# ...but a search gives way: "dipole takes priority" (15 Dec) - the discone helps and searches again afterwards
log.clear(); sc = make(True, 45)
sc.radio.rx3.cfg = lambda: {"enabled": True, "device": "rtlsdr:DISCONE", "job": "scan"}
Sched.due = ("meteor_m24", None, "k9scan", job(30), (now + dt.timedelta(minutes=8)).timestamp())
sc._tick_satrx(now)
check("discone searching: it pauses the search and helps the dipole", "rx3 stop" in log and any(l.startswith("rx3pass") for l in log)
      and "rx2 begin" in log, log)

test_rx3_back_retries()
check("discone retries ADS-B after a pass until it opens", True, "")
print("ALL OK" if not fails else "FAILED"); sys.exit(1 if fails else 0)
