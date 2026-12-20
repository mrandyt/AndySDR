"""A channel where DSD-FME really locked this run counts as known digital voice: Auto stops swapping DMR <-> TETRA there and
no longer drops the decoder between calls (453.100 MHz, 20 Dec 2026)."""
import os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from andysdr import rx3 as R

fails = []
def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok: fails.append(name)

class D:
    active = "dsd"
    def __init__(self, sync): self.sync = sync
    def dsd_recent_sync(self, s=30.0): return self.sync

r = R.Rx3.__new__(R.Rx3)
r.m_freq = 453_100_000
r.s = {}
check("unknown channel is not known", not r._dsd_known_here())
r._note_dsd_lock(D(False))
check("a decoder with no lock does not make the channel known", not r._dsd_known_here())
r._note_dsd_lock(D(True))
check("a real lock makes it known", r._dsd_known_here())
r.m_freq = 453_200_000
check("... only that channel", not r._dsd_known_here())
r.m_freq = 453_100_000
r._dsd_seen[453100] = time.time() - R.Rx3.SEEN_DSD_S - 5
check("... and only for 30 minutes", not r._dsd_known_here())
r.s = {"dsd_memory": {"453100": ["-fd"]}}
check("the stored memory still counts", r._dsd_known_here())
print("ALL PASS" if not fails else "FAILED: " + "; ".join(fails)); sys.exit(1 if fails else 0)
