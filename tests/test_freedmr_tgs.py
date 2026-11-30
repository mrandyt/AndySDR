"""FreeDMR talkgroup list for AndySDR's own hotspot (same shape as the BrandMeister one)."""
import os
import sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from andysdr import freedmr  # noqa: E402

fails = []


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)


class S(dict):
    saved = 0

    def save(self):
        S.saved += 1


s = S(freedmr_tgs="91,2350", bm_id="235618401")
p = freedmr.profile(s)
check("profile lists the talkgroups with names", p["net"] == "FreeDMR" and [x["tg"] for x in p["static"]] == [91, 2350]
      and p["static"][1]["name"] == "UK Central")
check("add: new list, needs a new login", freedmr.change(s, "add", 222) and s["freedmr_tgs"] == "91,2350,222" and S.saved == 1)
check("add again: nothing changes", freedmr.change(s, "add", 222) is False)
check("remove with park: kept in the list as OFF", freedmr.change(s, "remove", 91, park=True)
      and freedmr.profile(s)["parked"] == [{"tg": 91, "name": "Worldwide English"}])
check("switching a parked one back on", freedmr.change(s, "add", 91) and freedmr.profile(s)["parked"] == [])
freedmr.change(s, "remove", 284, park=True)
check("forget: off the list", freedmr.change(s, "forget", 284) is False and freedmr.profile(s)["parked"] == [])
check("catalogue is [number, name] pairs", [91, "Worldwide English"] in freedmr.all_groups())
print("FAILED: " + ", ".join(fails) if fails else "ALL PASS")
sys.exit(1 if fails else 0)
