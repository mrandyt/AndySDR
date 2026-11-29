import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from andysdr import places
from andysdr.acarsdecode import decode
ok = True
def check(n, c):
    global ok
    print("PASS" if c else "FAIL", n); ok = ok and c
me = (52.668, -2.472)
check("close to a town", places.describe(53.19, -2.89).startswith("near Chester"))
w = places.describe(57.5, -2.0, me)
check("far position names nearest place and direction", "of Aberdeen" in w and "of you" in w and " mi " in w)
check("almost overhead", "almost overhead" in places.describe(52.69, -2.46, me))
check("Atlantic position gets a name", "Rockall" in places.describe(57.8, -14.5) or "Shannon" in places.describe(57.8, -14.5) or " mi " in places.describe(57.8, -14.5))
check("bad input gives nothing", places.describe("x", 1) == "" and places.describe(95, 0) == "")
check("compass", places.compass(0) == "N" and places.compass(90) == "E" and places.compass(225) == "SW")
d = decode("POSA1N55611W  5123,ERKIT  ,112051,339,GOMUP  ,120916,,-55, 81,1427,832", near=me)
print(d)
check("decode keeps the coordinates and adds words", d.get("lat") == 55.611 and "of you" in d.get("where", ""))
print("ALL PASS" if ok else "SOME FAILED")
