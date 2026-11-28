"""The LRPT channel filter is applied only on the 137 MHz Meteor band, and only when the setting allows it."""
import os, sys, types
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import numpy as np
from andysdr import decoders as D
from andysdr import lrptfilter as L

fails = 0


def check(name, ok, extra=""):
    global fails
    print(("PASS " if ok else "FAIL ") + name, "" if ok else extra)
    fails += 0 if ok else 1


def fake(settings, freq_fn=None):
    return types.SimpleNamespace(settings=settings, freq_fn=freq_fn, _lrpt_filter=L.LrptFilter(240000))


rng = np.random.default_rng(5)
iq = (rng.standard_normal(12000) + 1j * rng.standard_normal(12000)).astype(np.complex64)
meth = D.DecoderManager._lrpt_iq

out_137 = meth(fake({}), {"iq240": iq, "freq": 137.9e6})
check("137.9 MHz: filter applied (output differs)", not np.allclose(out_137, iq))

out_other = meth(fake({}), {"iq240": iq, "freq": 145.5e6})
check("145.5 MHz: samples pass through unchanged", out_other is iq)

out_off = meth(fake({"lrpt_filter": False}), {"iq240": iq, "freq": 137.9e6})
check("setting off: samples pass through unchanged", out_off is iq)

out_fallback = meth(fake({}, freq_fn=lambda: 137.1e6), {"iq240": iq})
check("no freq in the packet: falls back to tuned frequency (137.1 MHz filtered)", not np.allclose(out_fallback, iq))

out_nofreq = meth(fake({}), {"iq240": iq})
check("unknown frequency: left alone", out_nofreq is iq)

print("ALL PASSED" if fails == 0 else f"{fails} FAILED")
sys.exit(1 if fails else 0)
