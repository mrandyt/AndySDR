"""13 Dec: an 8.33 kHz search from 118.000 drifted ~7 kHz off the airband channels by 135 MHz (step stored as 8330)."""
import sys
sys.path.insert(0, ".")
from andysdr.config import exact_step, on_grid
from andysdr import rx3 as R
assert abs(exact_step(8330) - 25000 / 3) < 1e-9 and exact_step(12500) == 12500
for got, want in ((126346660, 126350000), (122998000, 123000000), (127946020, 127950000), (125646940, 125650000)):
    assert on_grid(got, 8330) == want, (got, on_grid(got, 8330))
class S(dict):
    def save(self): pass
class Radio:
    def __init__(self, s): self.s = s
    def _emit(self, *a): pass
s = S(rx3_scan_lo=118e6, rx3_scan_hi=137e6, rx3_scan_step=8330.0, rx3_scan_mode="AM", rx3_job="scan")
r = R.Rx3(Radio(s))
c = r.cfg(); st = exact_step(c["scan_step"]); first = on_grid(c["scan_lo"], st)
cent = [int(round(first + k * st)) for k in range(int((c["scan_hi"] - first) // st) + 1)]
assert 135725000 in cent and 132858333 in cent and 121500000 in cent and 136975000 in cent, "real 8.33/25 kHz channels"
assert all(abs(f - on_grid(f, 8330)) <= 1 for f in cent)
print("airband grid ok", len(cent), "channels")
