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
check("busy before constant, % of sweeps", [x["freq"] for x in rep["rows"]] == [145500000, 144800000] and rep["rows"][0]["pct"] == 60.0
      and rep["rows"][1]["pct"] == 100.0 and rep["rows"][0]["kind"].startswith("busy") and rep["rows"][1]["kind"].startswith("constant"))
check("memory name and busiest hour", rep["rows"][0]["name"] == "S20 calling" and rep["rows"][0]["hour"] == 9 and rep["running"])
from andysdr.engine import survey_audit  # noqa: E402


def row(f, n, peak):
    return {"freq": f, "count": n, "pct": n * 10.0, "peak": peak, "first": 1.0, "last": 2.0, "hour": None, "name": ""}


rows = [row(145500000, 3, -70), row(145510000, 4, -60), row(145520000, 2, -75)]        # one 12.5 kHz station on 3 steps
rows += [row(494000000 + i * 10000, 10, -85) for i in range(800)]                     # a TV multiplex
rows += [row(446006250, 1, -90)]
out, summ = survey_audit(rows, 10000, 10)
check("neighbouring steps merged: one row per transmission", len(out) == 3)
st = [x for x in out if 145.4e6 < x["freq"] < 145.6e6][0]
check("merged row sits on the strongest point, keeps the highest count", st["freq"] == 145510000 and st["count"] == 4)
tv = [x for x in out if x["freq"] > 490e6][0]
check("TV multiplex is one 'digital TV' row covering 494-502 MHz", "digital TV" in tv["kind"] and tv["lo"] == 494000000 and tv["width"] == 8000000)
check("summary counts", summ.get("busy") == 1 and summ.get("occasional") == 1 and summ.get("wide") == 1)
emitted = []
r.scan = {"state": "search"}
r._emit = lambda k, p: emitted.append((k, p))
r._stop_scan()
check("stop: report sent and saved as a spreadsheet", emitted and emitted[0][0] == "survey_report" and emitted[0][1]["file"].endswith(".csv")
      and not emitted[0][1]["running"] and r.survey is None)
path = os.path.join(os.environ["HOME"], ".andysdr", "surveys", emitted[0][1]["file"])
check("spreadsheet: settings line, header and both frequencies", open(path, encoding="utf-8-sig").read().count("\n") == 4)
r.scan = {"state": "manual"}
emitted.clear()
r._stop_scan()
check("stop with no survey: nothing", emitted == [])
hop = 1_930_000
centres = [400_965_000 + i * hop for i in range(36)]


def hrow(f, c, n, pk):
    return {"freq": f, "off": f - c, "count": n, "pct": n / 2.22, "peak": pk, "first": 1.0, "last": 2.0, "hour": None, "name": ""}


rows = []
for c in centres[:10]:
    rows += [hrow(c - 365000, c, 30, -85.5), hrow(c + 365000, c, 30, -85.3)]
rows += [hrow(400_960_000, centres[0], 64, -70.2), hrow(454_100_000, centres[27], 10, -80.2)]
out, summ = survey_audit(rows, 10000, 222, hop)
check("spur filter: the 20 repeating spurs found, the 2 real stations kept",
      summ.get("spur") == 20 and sorted(x["freq"] for x in out if x["cat"] != "spur") == [400_960_000, 454_100_000])
check("spurs listed last", all(x["cat"] == "spur" for x in out[2:]))
out, summ = survey_audit(rows[:4] + rows[-2:], 10000, 222, hop)
check("only two hops alike: not called spurs", "spur" not in summ)
# --- timer and planned start
class S2(dict):
    def save(self):
        pass


r2 = Radio.__new__(Radio)
r2.job = None
r2.s = S2(search_threshold_db=15)
r2.scan = {"state": "search"}
events, started = [], []
r2._emit = lambda k, p: events.append((k, p))
r2._push_state = lambda *a: None
r2.memory = Mem()
r2.start_search = lambda *a: started.append(a)
r2.survey = {"t0": 0.0, "lo": 1, "hi": 2, "step": 5000, "mode": "AM", "sweeps": 3, "visits": 4, "rows": {}, "until": 100.0}
r2._survey_clock(99.0)
check("timed survey keeps going before its time", r2.survey is not None)
r2._survey_clock(100.5)
check("timed survey stops at its time, with a report", r2.survey is None and any(k == "survey_report" for k, _ in events))
r2.s["survey_plan"] = {"at": "02:00", "next": 1000.0, "dur": 3600, "lo": 1000000, "hi": 30000000, "step": 5000, "mode": "AM",
                       "thr": 12, "daily": True}
r2._survey_clock(999.0)
check("plan waits for its time", started == [])
r2._survey_clock(1000.5)
check("plan starts the survey with its range, length and sensitivity",
      started == [(1000000, 30000000, 5000, "AM", "log", 3600)] and r2.s["search_threshold_db"] == 12)
check("every day: next start is tomorrow", r2.s["survey_plan"]["next"] == 1000.0 + 86400)
r2.s["survey_plan"]["daily"] = False
r2.s["survey_plan"]["next"] = 2000.0
r2._survey_clock(2001.0)
check("once: plan cleared after it starts", r2.s["survey_plan"] is None)
r2.job = {"id": "pass"}
r2.s["survey_plan"] = {"at": "02:00", "next": 3000.0, "dur": 60, "lo": 1, "hi": 2, "step": 5000, "daily": False}
started.clear()
r2._survey_clock(3001.0)
check("waits while a satellite pass has the receiver", started == [])
print("FAILED: " + ", ".join(fails) if fails else "ALL PASS")
sys.exit(1 if fails else 0)
