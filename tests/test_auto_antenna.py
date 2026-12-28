"""HF antenna: below 30 MHz the RSP2's Hi-Z port (or whichever input is picked), above it the normal one."""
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
    def __init__(self):
        self.set = []

    def antennas(self):
        return ["Antenna A", "Antenna B", "Hi-Z"]

    def set_antenna(self, a):
        self.set.append(a)


r = Radio.__new__(Radio)
r.dev = Dev()
r._emit = lambda *a: None
r.s = {"antenna": "Antenna B", "antenna_hf": "Hi-Z"}
r._ant_now = "Antenna B"
check("below 30 MHz: Hi-Z", r._auto_antenna(7_878_100) and r.dev.set == ["Hi-Z"])
check("still HF: no switching again", r._auto_antenna(3_853_100) is False and r.dev.set == ["Hi-Z"])
check("back above 30 MHz: Antenna B", r._auto_antenna(434_300_000) and r.dev.set[-1] == "Antenna B")
r.s["antenna_hf"] = ""
check("not set: never switches", r._auto_antenna(7_000_000) is False)
r.s["antenna_hf"] = "Antenna C"
check("an input this radio does not have: ignored", r._auto_antenna(7_000_000) is False)
# 28 Dec: the box on the strip was changed on shortwave, and L-band came back on the HF loop
r.s = {"antenna": "Antenna B", "antenna_hf": "Antenna A", "aero_locks": {}}
r._ant_now, r.freq, r._bias_check = "Antenna B", 1537101782, lambda: None
r._learn_lock(1537101782, 1000)
check("a lock remembers its aerial", r.s["antenna_lband"] == "Antenna B")
r.call = lambda fn: fn()
r._push_state = lambda *a: None
r._emit_device = lambda *a: None
r.freq = 3_560_000
r._auto_antenna(r.freq)


def box(v):
    try:
        r.device_setting("antenna_now", v)
    except AttributeError as e:                              # (the rest of the radio is not here: only the choice matters)
        print("   ", e)


box("Hi-Z")
check("the box on shortwave changes the shortwave aerial only", r.s["antenna_hf"] == "Hi-Z" and r.s["antenna"] == "Antenna B")
r.s["antenna"] = "Antenna A"                                 # whatever happened to the normal one ...
check("... L-band goes back to its own", r._auto_antenna(1537100000) and r._ant_now == "Antenna B")
check("VHF uses the normal one", r._auto_antenna(145_500_000) and r._ant_now == "Antenna A")
r.freq = 1537100000
box("Hi-Z")
check("the box on L-band moves L-band", r.s["antenna_lband"] == "Hi-Z" and r.s["antenna"] == "Hi-Z")
print("FAILED: " + ", ".join(fails) if fails else "ALL PASS")
sys.exit(1 if fails else 0)
