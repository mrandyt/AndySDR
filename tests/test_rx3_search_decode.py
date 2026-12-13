"""The discone's search holds on a digital transmission, decodes it, and searches on once it has gone quiet."""
import os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from andysdr import rx3 as R

fails = []
def check(name, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + name, "" if ok else extra)
    if not ok: fails.append(name)

class S(dict):
    def save(self): pass
class Dec:
    def __init__(self): self.active, self.sub = None, "auto"; self.sync = False
    def start(self, d, sub): self.active, self.sub = d, sub; return True
    def stop(self): self.active = None
    def feed(self, o): pass
    def dsd_recent_sync(self, s): return self.sync

def make():
    r = R.Rx3.__new__(R.Rx3)
    r.s = S(auto_identify=True, rx3_job="scan", rx3_scan_sq=-45.0, rx3_scan_mode="NFM")
    r.radio = type("Rd", (), {"decoders": None, "_emit": lambda *a: None})()
    r._push = lambda: None; r.logs = []; r._log = r.logs.append
    r.decoders = Dec(); r._dec = lambda: r.decoders
    r.m_freq, r.m_mode, r.manual, r._retune, r.want_audio = 99e6, "WFM", False, False, True
    r.scan_freq, r.scan_parked = 453100000, True
    r._auto()
    return r

r = make()
r.signal = {"kind": "P25 / DMR", "label": "DMR", "stable": True, "decoder": "dsd", "sub": "auto"}
check("a digital stop: the search holds there", r._scan_autohold() and r.manual and r.m_freq == 453100000 and r._auto_hold)
check("... in the decoder's mode, with the decoder started by Auto", r.m_mode == "DIG" and r.decoders.active == "dsd" and r.auto["owned"])
check("... and it is not saved as 'your channel'", r._manual_state() is None)
r._hold_act = time.time(); r.decoders.sync = True
r._scan_hold_check({"level_db": -80})
check("still locked on the voice (even below squelch): stays", r.manual)
r.decoders.sync = False; r._hold_act = time.time() - R.SCAN_RESUME_S - 1
r._scan_hold_check({"level_db": -80})
check("quiet for the delay: searching again, decoder stopped", not r.manual and r.decoders.active is None and r._resume_from == 453100000)

r2 = make(); r2.signal = {"kind": "FM voice", "label": "FM", "stable": True, "decoder": "", "sub": ""}
check("analogue speech: no hold (it plays as the search stops)", not r2._scan_autohold() and not r2.manual)
r3 = make(); r3.signal = {"kind": "SSTV", "label": "SSTV", "stable": True, "decoder": "sstv", "sub": ""}
check("an HF mode on UHF: no hold", not r3._scan_autohold())
r4 = make(); r4.signal = {"kind": "P25 / DMR", "label": "DMR", "stable": False, "decoder": "dsd", "sub": "auto"}
check("not sure yet (unstable): no hold", not r4._scan_autohold())
r5 = make(); r5.s["auto_identify"] = False; r5.signal = {"kind": "P25 / DMR", "label": "DMR", "stable": True, "decoder": "dsd"}
check("Auto ID switched off: no hold", not r5._scan_autohold())

r6 = make(); r6.signal = {"kind": "Pager", "label": "Pager", "stable": True, "decoder": "pager", "sub": "auto"}
r6._scan_autohold(); r6.manual_tune(freq=None)
check("HOLD pressed (a hand tune): it stays for good, saved as your channel", not r6._auto_hold and r6._manual_state() is not None)
r6._hold_act = 0; r6._scan_hold_check({"level_db": -100})
check("... and a quiet spell no longer moves it on", r6.manual)

print("ALL PASS" if not fails else "FAILED: " + "; ".join(fails))
sys.exit(1 if fails else 0)
