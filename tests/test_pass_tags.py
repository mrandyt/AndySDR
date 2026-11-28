"""Each pass record says whether the 137 MHz filter was on, and whether the pass was worth recording."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from andysdr import passlog

fails = 0


def check(name, ok, extra=""):
    global fails
    print(("PASS " if ok else "FAIL ") + name, "" if ok else extra)
    fails += 0 if ok else 1


t = passlog.pass_tags(57.5, 137.9e6, True)
check("137.9 MHz with filter on: filter flagged", t["lrpt_filter"] is True)
check("57.5 degrees: worth it", t["worth"] is True)
check("filter off: not flagged", passlog.pass_tags(57.5, 137.9e6, False)["lrpt_filter"] is False)
check("outside 137 MHz: not flagged even if on", passlog.pass_tags(57.5, 145.8e6, True)["lrpt_filter"] is False)
check("28.6 degrees: not worth it", passlog.pass_tags(28.6, 137.9e6, True)["worth"] is False)
check("exactly 45 degrees: worth it", passlog.pass_tags(45.0, 137.9e6, True)["worth"] is True)
check("unknown elevation: not worth it", passlog.pass_tags(None, 137.9e6, True)["worth"] is False)
check("garbage elevation: not worth it", passlog.pass_tags("x", 137.9e6, True)["worth"] is False)
check("unknown frequency: not flagged", passlog.pass_tags(57.5, None, True)["lrpt_filter"] is False)

print("ALL PASSED" if fails == 0 else f"{fails} FAILED")
sys.exit(1 if fails else 0)
