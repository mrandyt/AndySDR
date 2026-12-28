"""Lock keeper: remembers the last locked L-band channel, restarts a stalled decoder once, never retunes by itself."""
import os, sys, tempfile
os.environ["APPDATA"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from andysdr.engine import Radio
fails = 0
def check(n, ok):
    global fails; print(("PASS " if ok else "FAIL ") + n); fails += 0 if ok else 1
class A:
    def __init__(self): self.stats, self.m = {"lock": False}, (0.0, 9.0)
    def measurement(self): return self.m
class D:
    def __init__(self): self.active, self.sub, self.aero, self.starts = "aero", "stdc", A(), []
    def start(self, i, sub): self.starts.append((i, sub))
class R:
    _lock_keeper = Radio._lock_keeper
    LOCK_KEEP_RESTART_S, LOCK_KEEP_GAP_S, LOCK_AFTER_CENTRE_S = Radio.LOCK_KEEP_RESTART_S, Radio.LOCK_KEEP_GAP_S, Radio.LOCK_AFTER_CENTRE_S
    _learn_lock, _lock_start, _chan5 = Radio._learn_lock, Radio._lock_start, staticmethod(Radio._chan5)
    def __init__(self): self.decoders, self.dev, self.freq, self.s, self.tuned = D(), object(), 1537100000, {}, []
    def call(self, fn): fn()
    def _tune(self, f, *a, **k): self.tuned.append(f)
r = R()
r.decoders.aero.stats["lock"] = True; r._lock_keeper(1000)
check("locked: remembered", (r.s.get("aero_last_lock") or {}).get("freq") == 1537100000)
r.freq = 1537455000; r.decoders.aero.stats["lock"] = False
r._lock_keeper(1010); r._lock_keeper(1100)
check("not restarted before 150 s", not r.decoders.starts)
r._lock_keeper(1170)
check("restarted once after 150 s unlocked", r.decoders.starts == [("aero", "stdc")])
r._lock_keeper(1400)
check("not again within 10 minutes", len(r.decoders.starts) == 1)
check("never retunes by itself", not r.tuned and r.freq == 1537455000)
check("last lock still the old channel", r.s["aero_last_lock"]["freq"] == 1537100000)
r2 = R(); r2.decoders.aero.m = (0.0, 3.0); r2.freq = 1537455000
r2._lock_keeper(0); r2._lock_keeper(400)
check("no carrier (3 dB): no restart", not r2.decoders.starts)
# 28 Dec: moved onto the carrier while searching, then stuck for 3 minutes
r3 = R(); r3._lock_keeper(100); r3._recentre_t = 107; r3._lock_keeper(140)
check("just centred: it gets its 45 s", not r3.decoders.starts)
r3._lock_keeper(153)
check("stuck after the centring: restarted", r3.decoders.starts == [("aero", "stdc")])
r3._lock_keeper(200); r3._lock_keeper(400)
check("...once", len(r3.decoders.starts) == 1)
# the channel button starts where the channel locked last time
r4 = R(); r4.dev = type("Dev", (), {"key": "rsp2"})(); r4.freq = 1537101782; r4.decoders.aero.stats["lock"] = True; r4._lock_keeper(1000)
check("1537.100 starts on 1537.1018", r4._lock_start(1537100000, 2000) == 1537101782)
check("already there: nothing to do", r4._lock_start(1537101790, 2000) is None)
check("another channel is left alone", r4._lock_start(1539455000, 2000) is None)
check("not after two weeks", r4._lock_start(1537100000, 1000 + 15 * 86400) is None)
r4.dev = type("Dev", (), {"key": "other"})()
check("not on another receiver", r4._lock_start(1537100000, 2000) is None)
r5 = R(); r5.dev = type("Dev", (), {"key": "rsp2"})(); r5.s = {"aero_last_lock": {"freq": 1537101782, "t": 1000, "sub": "stdc"}}
check("what an older version remembered counts too", r5._lock_start(1537100000, 2000) == 1537101782)
print("ALL OK" if not fails else "FAILED"); sys.exit(1 if fails else 0)
