"""ADS-B keeps its own RF gain: the receiver's highest until you pick one, your normal gain back when ADS-B stops."""
import os
import sys
import tempfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ["HOME"] = tempfile.mkdtemp()
from andysdr.engine import Radio  # noqa: E402

fails = []


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)


class Dev:
    agc = False
    key = "sdrplay:180800E611"

    def __init__(self):
        self.g = []

    def set_gain(self, g):
        self.g.append(g)

    def gain_range(self):
        return (0.0, 100.0)


class Dec:
    active = None


r = Radio.__new__(Radio)
r.dev = Dev()
r.decoders = Dec()
r.job = None
r._on_hot = False
r.s = {"rf_gain": 46.0, "agc": False}
r._push_state = lambda *a: None
r.call = lambda fn: fn()

r._adsb_gain()
check("no ADS-B: nothing changes", r.dev.g == [] and r.s["rf_gain"] == 46.0)
r.decoders.active = "adsb"
r._adsb_gain()
check("ADS-B starts: the receiver's highest gain (nothing saved yet)", r.s["rf_gain"] == 100.0 and r.dev.g == [100.0])
r._adsb_gain()
check("still on ADS-B: nothing changes", r.dev.g == [100.0])
r.set_gain(85.0)
check("turning the knob on ADS-B remembers it for this receiver", r.s["adsb_gain"] == {"sdrplay:180800E611": 85.0})
r.decoders.active = "lrpt"
r._adsb_gain()
check("ADS-B stops: your normal gain back", r.s["rf_gain"] == 46.0 and r.dev.g[-1] == 46.0)
r.set_gain(30.0)
check("knob off ADS-B does not touch the ADS-B gain", r.s["adsb_gain"] == {"sdrplay:180800E611": 85.0})
r.decoders.active = "adsb"
r._adsb_gain()
check("next time: the ADS-B gain you picked", r.s["rf_gain"] == 85.0)
r.decoders.active = None
r._adsb_gain()
check("and back to 30 afterwards", r.s["rf_gain"] == 30.0)
r.s["agc"] = True
n = len(r.dev.g)
r.decoders.active = "adsb"
r._adsb_gain()
check("hardware AGC on: the receiver's gain is left to the AGC", len(r.dev.g) == n)
r.s["agc"] = False
r.decoders.active = None
r._adsb_gain()
r.decoders.active = "adsb"
r._adsb_gain()
r.job = {"action": "lrpt"}
r.decoders.active = "lrpt"
n = len(r.dev.g)
r._adsb_gain()
check("a pass taking over from ADS-B keeps the pass's own gain on the receiver", len(r.dev.g) == n)
print("FAILED: " + ", ".join(fails) if fails else "ALL PASS")
sys.exit(1 if fails else 0)
