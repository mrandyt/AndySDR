"""FreeDMR talkgroup list: the FreeDMR server file format is read, cached, and merged with the built-in names."""
import json
import os
import sys
import tempfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ["APPDATA"] = os.environ["HOME"] = tempfile.mkdtemp()
from andysdr import freedmr  # noqa: E402
from andysdr.config import data_dir  # noqa: E402

fails = []


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)


d = {"count": 3, "results": [{"id": 2350, "callsign": "UK Central"}, {"id": 23526, "callsign": "Shropshire"},
                              {"id": "x", "callsign": "bad"}, {"id": 91, "callsign": ""}]}
check("parse the FreeDMR file", freedmr.parse_tg_file(d) == {2350: "UK Central", 23526: "Shropshire"})
os.makedirs(data_dir(), exist_ok=True)
with open(os.path.join(data_dir(), "freedmr_talkgroups.json"), "w") as fh:
    json.dump({"23526": "Shropshire", "2350": "UK Central (FreeDMR)"}, fh)
g = dict(map(tuple, freedmr.all_groups()))
check("cached list used and merged", g.get(23526) == "Shropshire" and g.get(91) == "Worldwide English" and g[2350] == "UK Central (FreeDMR)")
check("names come from the list", freedmr.name(23526) == "Shropshire")
print("FAILED: " + ", ".join(fails) if fails else "ALL PASS")
sys.exit(1 if fails else 0)
