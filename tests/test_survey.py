"""Band survey: the sweep bookkeeping and the report made when it stops."""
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


class Mem:
    def scan_list(self):
        return [(0, 1, {"freq": 145500000, "name": "S20 calling"})]


r = Radio.__new__(Radio)
r.memory = Mem()
r.survey = {"t0": 1_800_000_000.0, "lo": 144000000, "hi": 146000000, "step": 12500, "mode": "NFM", "sweeps": 10,
            "visits": 11, "rows": {
                145500000: {"count": 6, "peak": -60.0, "first": 1_800_000_100.0, "last": 1_800_003_600.0,
                            "hours": [0] * 9 + [6] + [0] * 14},
                144800000: {"count": 10, "peak": -70.0, "first": 1_800_000_050.0, "last": 1_800_003_700.0,
                            "hours": [0] * 24}}}
r.survey["rows"][144800000]["hours"][14] = 10
rep = r.survey_report()
check("busiest first, % of sweeps", [x["freq"] for x in rep["rows"]] == [144800000, 145500000] and rep["rows"][0]["pct"] == 100.0
      and rep["rows"][1]["pct"] == 60.0)
check("memory name and busiest hour", rep["rows"][1]["name"] == "S20 calling" and rep["rows"][1]["hour"] == 9 and rep["running"])
emitted = []
r.scan = {"state": "search"}
r._emit = lambda k, p: emitted.append((k, p))
r._stop_scan()
check("stop: report sent and saved as a spreadsheet", emitted and emitted[0][0] == "survey_report" and emitted[0][1]["file"].endswith(".csv")
      and not emitted[0][1]["running"] and r.survey is None)
path = os.path.join(os.environ["HOME"], ".andysdr", "surveys", emitted[0][1]["file"])
check("spreadsheet has both frequencies", open(path, encoding="utf-8-sig").read().count("\n") == 3)
r.scan = {"state": "manual"}
emitted.clear()
r._stop_scan()
check("stop with no survey: nothing", emitted == [])
print("FAILED: " + ", ".join(fails) if fails else "ALL PASS")
sys.exit(1 if fails else 0)
