"""Every squawk digit decodes, including D1. The D1 bit was dropped, so G-RUKJ squawking 7501 showed as 7500 -
a false hijack alert (10 Dec 2026, adsb.lol showed 7501)."""
import os, sys, itertools
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from andysdr import adsb

ORDER = ["C1", "A1", "C2", "A2", "C4", "A4", "X", "B1", "D1", "B2", "D2", "B4", "D4"]

def encode(code):
    A, B, C, D = (int(ch) for ch in code)
    v = {"X": 0}
    for name, n in (("A", A), ("B", B), ("C", C), ("D", D)):
        for i, w in enumerate((1, 2, 4)):
            v[f"{name}{w}"] = (n >> i) & 1
    f = 0
    for k in ORDER:
        f = (f << 1) | v[k]
    return f

bad = [c for c in ("".join(t) for t in itertools.product("01234567", repeat=4))
       if adsb.squawk_from_id13(encode(c)) != c]
assert not bad, f"{len(bad)} squawks decode wrongly, e.g. {bad[:5]}"
print("PASS all 4096 squawks decode (7501 is 7501, not 7500)")
print("ALL OK")
