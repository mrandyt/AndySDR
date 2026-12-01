"""Your own hotspot: its own RF gain on its frequency (it is right next to the receiver), your normal gain elsewhere."""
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

    def __init__(self):
        self.g = []

    def set_gain(self, g):
        self.g.append(g)


r = Radio.__new__(Radio)
r.dev = Dev()
r.job = None
r.s = {"hotspot_freq": 434300000, "rf_gain": 17.0, "agc": False}
r._hotspot_gain(434300000)
check("arriving on the hotspot: 1 dB (nothing saved yet)", r.s["rf_gain"] == 1.0 and r.dev.g == [1.0])
r._hotspot_gain(434300500)
check("still on it: nothing changes", r.dev.g == [1.0])
r._hotspot_gain(145500000)
check("tuning away: your gain back", r.s["rf_gain"] == 17.0 and r.dev.g[-1] == 17.0)
r.s["hotspot_gain"] = 4.0
r._hotspot_gain(434300000)
check("next time: the hotspot gain you picked", r.s["rf_gain"] == 4.0)
r._hotspot_gain(7000000)
r.job = {"id": "pass"}
r._hotspot_gain(434300000)
check("not during a satellite pass", r.s["rf_gain"] == 17.0)
print("FAILED: " + ", ".join(fails) if fails else "ALL PASS")
sys.exit(1 if fails else 0)
