"""13 Dec: the discone's hand-set gain is kept over a restart; with none saved it starts at 29 dB (not 50)."""
import sys
sys.path.insert(0, ".")
from andysdr import rx3 as R
class S(dict):
    def save(self): pass
class Radio:
    def __init__(self, s): self.s = s
    def _emit(self, *a): pass
s = S()
r = R.Rx3(Radio(s)); r._push = lambda: None
assert r.m_gain == 29.0, r.m_gain
r.manual_set(gain=28)
assert s["rx3_m_gain"] == 28.0
r2 = R.Rx3(Radio(s)); assert r2.m_gain == 28.0, r2.m_gain
r2._push = lambda: None; r2.manual_set(gain="auto"); assert s["rx3_m_gain"] == "auto"
r3 = R.Rx3(Radio(s)); assert r3.m_gain is None
print("rx3 gain remembered ok")
