"""13 Dec: with the DMR decoder on, an analogue (FM) signal is heard; digital still mutes the raw audio."""
import sys, time
sys.path.insert(0, ".")
from andysdr import rx3 as R
class D: dsd_sync_t = 0.0
o = R.Rx3.__new__(R.Rx3); d = D()
op = {"squelch_open": True}
assert not o._analogue_through(op, d, "dsd")              # first moment: still muted
o._ana_t0 = time.time() - 1.0
assert o._analogue_through(op, d, "dsd"), "FM with no digital sync for 0.6 s is heard"
d.dsd_sync_t = time.time()
assert not o._analogue_through(op, d, "dsd"), "a digital sync mutes it again"
d.dsd_sync_t = time.time() - 5; o._ana_t0 = time.time() - 1
assert not o._analogue_through({"squelch_open": False}, d, "dsd"), "closed squelch: nothing"
assert not o._analogue_through(op, d, "tetra"), "TETRA / pager / data stay muted"
print("rx3 mixed audio ok")
