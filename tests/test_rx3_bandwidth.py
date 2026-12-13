import sys, types
sys.path.insert(0, '.')
from andysdr import rx3 as R
from andysdr.dsp import Receiver
class Sx(dict): pass
o = R.Rx3.__new__(R.Rx3)
o.s = Sx(); o.manual = True; o.m_mode = "NFM"; o.m_sq = -60.0; o._push = lambda: None
o.mrx = Receiver(R.FS); o.mrx.bw_lookup = o._bw_for; o.mrx.set_mode("NFM")
assert o.mrx.bandwidth() == 12000, o.mrx.bandwidth()
o.set_bandwidth(6000)
assert o.mrx.bandwidth() == 6000 and o.s["rx3_bw_modes"] == {"NFM": 6000}
o.mrx.set_mode("AM"); assert o.mrx.bandwidth() == 9000, o.mrx.bandwidth()
o.mrx.set_mode("NFM"); assert o.mrx.bandwidth() == 6000          # remembered per mode
assert o._bw_now() == 6000 and o._bw_for(o._bw_mode()) == 6000
o.set_bandwidth(0); assert o.mrx.bandwidth() == 12000 and "NFM" not in o.s["rx3_bw_modes"]
# a fresh receiver built later picks the remembered width up
o.set_bandwidth(8000); m2 = Receiver(R.FS); m2.bw_lookup = o._bw_for; m2.set_mode("NFM"); m2.set_bandwidth(o._bw_for(m2.mode))
assert m2.bandwidth() == 8000
print("discone BW ok")
