"""A squawk from an unchecked reply (DF5/21) is believed only when heard twice the same within 30 s.
One noise frame raised a false 7500 hijack alert on 9 Dec 2026."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from andysdr import adsb

fails = []
def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok: fails.append(name)

def id13_for(code):                       # find the 13-bit field that decodes to this squawk
    return next(f for f in range(8192) if adsb.squawk_from_id13(f) == code)

def df5(code):                            # a 56-bit DF5 reply; the tracker is given the address as the crc
    f = id13_for(code)
    return bytes([5 << 3, 0, f >> 8, f & 0xFF, 0, 0, 0])

ICAO = 0x4066CE
t = adsb.Tracker({}, lambda *a, **k: None)
t.known[ICAO] = 0.0
t.ac[ICAO] = adsb.Aircraft(ICAO, 0.0)
a = t.ac[ICAO]

t.raw(df5("7500"), ICAO, -20, 100.0)
check("one 7500 frame alone is not believed", a.squawk == "")
t.raw(df5("4650"), ICAO, -20, 101.0)
check("a different code after it: still nothing", a.squawk == "")
t.raw(df5("4650"), ICAO, -20, 102.0)
check("the same code twice is accepted", a.squawk == "4650")
t.raw(df5("7500"), ICAO, -20, 110.0)
check("a lone 7500 does not replace a confirmed code", a.squawk == "4650")
t.raw(df5("7500"), ICAO, -20, 200.0)
check("a second 7500 more than 30 s later does not count", a.squawk == "4650")
t.raw(df5("7500"), ICAO, -20, 205.0)
check("a real 7500, repeated within 30 s, is shown", a.squawk == "7500")

print("ALL OK" if not fails else "FAILED"); sys.exit(1 if fails else 0)
