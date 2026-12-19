"""Daily HF survey: one line per station (not one per detection), a count, hour ranges, a best-guess type,
the saved HTML / CSV report, the phone summary, and the clock that starts, pauses, resumes and reports it."""
import os
import sys
import tempfile
import time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ["HOME"] = tempfile.mkdtemp()
os.environ["USERPROFILE"] = os.environ["HOME"]
from andysdr import hfreport  # noqa: E402
from andysdr.engine import Radio  # noqa: E402

fails = []


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)


T0 = 1_800_000_000.0


def row(f, count, peak, hours, first=T0, last=T0 + 3600):
    h = [0] * 24
    for x in hours:
        h[x] = count // max(1, len(hours))
    return {"freq": f, "count": count, "peak": peak, "first": first, "last": last, "hours": h, "off": 0}


# ---- one row per station ------------------------------------------------------------------------------------------
rows = [row(6_195_000, 250, -50, [6, 7, 8, 18, 19]),            # a strong 49 m broadcaster
        row(6_200_000, 40, -66, [7]),                           # 5 kHz away, 16 dB down: splatter of the one above
        row(6_190_000, 230, -52, range(0, 24)),                 # a genuine neighbour at 5 kHz, nearly as strong: kept
        row(14_074_000, 12, -80, [14]), row(14_074_000 + 5000, 3, -83, [15]),    # FT8 drifting onto the next step
        row(10_000_000, 280, -60, range(0, 24)),               # WWV time signal, always on
        row(7_165_000, 20, -75, [20, 21]), row(1_000_000, 500, -45, range(0, 24))]
rep = hfreport.build(rows, sweeps=288, step=5000, t0=T0, t1=T0 + 86400, lo=150_000, hi=28_000_000)
fs = [s["freq"] for s in rep["stations"]]
check("every frequency appears once", len(fs) == len(set(fs)))
check("splatter dropped, real neighbour kept", 6_200_000 not in fs and 6_195_000 in fs and 6_190_000 in fs)
check("drifting FT8 folded into one row with the larger count", 14_074_000 in fs and 14_079_000 not in fs
      and [s for s in rep["stations"] if s["freq"] == 14_074_000][0]["count"] == 12)
check("6 rows kept from 8 hits, 2 folded", len(rep["stations"]) == 6 and rep["folded"] == 2)
by = {s["freq"]: s for s in rep["stations"]}
check("types: broadcast / FT8 / time signal / MW",
      by[6_195_000]["type"].startswith("AM broadcast") and by[14_074_000]["type"].startswith("FT8")
      and by[10_000_000]["type"] == "Time signal" and by[1_000_000]["type"].startswith("AM broadcast"))
check("types: amateur SSB band and always-on percentage", by[7_165_000]["type"].startswith("Amateur") and by[10_000_000]["pct"] == 97.2)
check("hour ranges", hfreport.hour_ranges(by[6_190_000]["hours"]) == "00-23" and hfreport.hour_ranges([0] * 24) == ""
      and by[6_195_000]["hours_text"] == "06-08, 18-19" and by[7_165_000]["hours_text"] == "20-21")
check("sorted by frequency", fs == sorted(fs))
check("what is sent: voice / data / CW / time signal / music",
      by[7_165_000]["mode"] == "Voice (SSB)" and by[14_074_000]["mode"] == "Data (FT8)" and by[10_000_000]["mode"] == "Time signal"
      and by[6_195_000]["mode"].startswith("Music") and hfreport.mode_of(7_020_000, "Amateur radio (SSB / CW / digital)") == "CW (Morse)"
      and hfreport.mode_of(7_880_000, "Weather fax (DWD)").startswith("Fax") and hfreport.mode_of(4_583_000, "Weather teletype (DWD RTTY)").startswith("RTTY"))
check("signal strength: strongest is Strong, weakest Weak, 1-4 bars", by[1_000_000]["strength"] == "Strong" and by[1_000_000]["bars"] == 4
      and by[14_074_000]["strength"] == "Weak" and by[14_074_000]["bars"] == 1)
gr = hfreport.groups(rep)
names = [g[0] for g in gr]
check("grouped by band, lowest first, one group per band", names[0] == "MW broadcast" and names[1] == "49 m broadcast"
      and names.index("40 m amateur") < names.index("20 m amateur") and len(names) == len(set(names))
      and sum(len(g[1]) for g in gr) == len(rep["stations"]) and gr[1][1][0]["freq"] == 6_190_000)
check("spurs are left out", all(s["freq"] != 9_999_000 for s in hfreport.build(
    rows + [row(9_999_000, 288, -70, [1])], 288, 5000, T0, T0 + 1, 0, 1, spurs={9_999_000})["stations"]))
csv_text = hfreport.to_csv(rep)
check("csv: header + one line per station", csv_text.count("\n") == 1 + len(rep["stations"]) and "6.1950" in csv_text)
page = hfreport.to_html(rep)
check("html: one table row per station, summary list", page.count("<tr><td class=f>") == len(rep["stations"]) and page.count("<tr class=b>") == len(gr) and "49 m broadcast" in page and "Voice" in page)
txt = hfreport.summary_text(rep)
check("phone summary is short and names the strongest", len(txt) <= 300 and txt.startswith("6 stations:") and "music" in txt and "Strongest: 1.000 MHz" in txt)
check("empty report text", hfreport.summary_text({"stations": [], "summary": {}}).startswith("No signals"))
check("unknown frequency is 'Utility / unidentified'", hfreport.classify(16_000_000, 5, 288)[0].startswith("Utility"))
check("weather fax channel", hfreport.classify(7_880_000, 3, 288)[0] == "Weather fax (DWD)")


# ---- the daily clock ----------------------------------------------------------------------------------------------
class Settings(dict):
    def save(self):
        self["_saved"] = self.get("_saved", 0) + 1


class Mem:
    def scan_list(self):
        return []


class Dec:
    active = None


class F8:
    on = False


def make():
    r = Radio.__new__(Radio)
    r.s = Settings(hf_daily={"on": True, "at": "08:00"})
    r.memory, r.decoders, r.ft8hop = Mem(), Dec(), F8()
    r.dev, r.job, r.rec, r.survey = object(), None, None, None
    r.scan = {"state": "manual"}
    r.last_user = 0.0
    r.scheduler_busy = lambda: False
    r.call = lambda fn: fn()
    r._push_state = lambda *a, **k: None
    r.events = []
    r._emit = lambda k, p: r.events.append((k, p))
    r.started = []

    def start(lo, hi, step, mode, sm, dur, tag=None, resume=None):
        r.started.append((lo, hi, step, mode, sm, tag, resume))
        r.survey = resume or {"tag": tag, "t0": time.time(), "lo": lo, "hi": hi, "step": step, "mode": mode, "sweeps": 0,
                              "visits": 0, "rows": {}, "hops": [lo, lo + 8_000_000], "gain": 20, "thr": 8, "antenna": ""}
    r.start_search = start
    return r


r = make()
now = time.time()
r._hf_clock(now)
check("idle radio: the HF survey starts with the 0.15-28 MHz defaults",
      r.started and r.started[0][:5] == (150000, 28000000, 5000, "AM", "log") and r.started[0][5] == "hf")
r2 = make()
r2.last_user = now - 60
r2._hf_clock(now)
check("you used the radio a minute ago: it does not start", not r2.started)
r3 = make()
r3.decoders.active = "hfdl"
r3._hf_clock(now)
check("a decoder running: it does not start", not r3.started)
r4 = make()
r4.s["hf_daily"]["on"] = False
r4._hf_clock(now)
check("switched off: nothing", not r4.started)

# you take the radio -> set aside, not reported; idle again -> the same survey carries on with its rows
r._stop_scan = Radio._stop_scan.__get__(r)
sv = r.survey
sv["rows"][6_195_000] = {"count": 5, "peak": -55.0, "first": now, "last": now, "hours": [0] * 24, "off": 0}
sv["sweeps"] = 7
r._stop_scan()
check("you stop the scan: the HF survey is set aside, no pop-up report", r.survey is None and r._hf_stash is sv
      and not [e for e in r.events if e[0] == "survey_report"])
r._hf_try = 0
r._hf_clock(now + 5)
check("radio idle again: the same survey (same rows) carries on", len(r.started) == 2 and r.started[1][6] is sv and r.survey is sv)
r._hf_stash = None

# a job takes the radio, then it is over
r.job = {"name": "x"}
r.survey = sv
r._hf_stash = None
r._hf_clock(now + 6)
check("a job running: nothing new is started", len(r.started) == 2)

# the report time: files written, event + phone summary, the next day's survey starts
r.job = None
r.survey = sv
r._hf_next = now - 1
r.scan = {"state": "search"}
r._hf_clock(now)
rep_ev = [e for e in r.events if e[0] == "hf_report"]
check("report time: report emitted with one row for the station", len(rep_ev) == 1 and len(rep_ev[0][1]["stations"]) == 1)
folder = os.path.join(os.environ["HOME"], ".andysdr", "surveys", "hf")
files = sorted(os.listdir(folder)) if os.path.isdir(folder) else []
check("report time: HTML and CSV saved", len(files) == 2 and files[0].endswith(".csv") and files[1].endswith(".html"))
check("report time: next day's survey started fresh, last report remembered",
      r.started[-1][6] is None and r.survey is not sv and r.s["hf_last_report"]["stations"] == 1)
check("next report is about a day away", 0 < r._hf_next - now <= 86400 + 5)

# switch off with data: report what there is
r = make()
r._stop_scan = Radio._stop_scan.__get__(r)
r._hf_clock(now)
sv = r.survey
sv["sweeps"] = 3
sv["rows"][14_100_000] = {"count": 2, "peak": -70.0, "first": now, "last": now, "hours": [0] * 24, "off": 0}
r.set_hf_daily({"on": False})
check("switched off: final report made and the survey stopped", [e for e in r.events if e[0] == "hf_report"] and r.survey is None
      and not r.s["hf_daily"]["on"])

# ---- a one-off "stop at" time: the survey switches itself off, with a final report ---------------------------------
check("stop time: empty means none", Radio._hf_stop_time("") == ("", 0) and Radio._hf_stop_time("nonsense") == ("", 0))
lt = time.localtime(now)
noon = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 11, 0, 0, 0, 0, -1))
txt, nxt = Radio._hf_stop_time("11:00", noon - 7200)
check("stop time: 11:00 two hours ahead is today at 11:00", txt == "11:00" and nxt == noon)
txt, nxt = Radio._hf_stop_time("11:00", noon + 60)
check("stop time: 11:00 already past is tomorrow at 11:00", nxt == noon + 86400)
r = make()
r._stop_scan = Radio._stop_scan.__get__(r)
r._hf_clock(now)
sv = r.survey
sv["sweeps"] = 5
sv["rows"][14_100_000] = {"count": 3, "peak": -70.0, "first": now, "last": now, "hours": [0] * 24, "off": 0}
r.set_hf_daily({"stop_at": "11:00"})
c = r.s["hf_daily"]
check("stop time is saved with the survey still on", c["on"] and c["stop_at"] == "11:00" and c["stop_next"] > now)
r._hf_clock(c["stop_next"] - 60)
check("a minute before: still sweeping, nothing reported", r.survey is sv and not [e for e in r.events if e[0] == "hf_report"])
r._hf_clock(c["stop_next"] + 1)
c = r.s["hf_daily"]
check("at the stop time: survey stopped, final report made, switched off, stop time used up",
      r.survey is None and [e for e in r.events if e[0] == "hf_report"] and not c["on"] and c["stop_at"] == "" and not c["stop_next"])
check("an event says so", any("switched off at 11:00" in e[1].get("text", "") for e in r.events if e[0] == "event"))
n = len(r.started)
r._hf_clock(now + 86400 * 2)
check("switched off: it does not start again by itself", len(r.started) == n)
r = make()
r._stop_scan = Radio._stop_scan.__get__(r)
r.set_hf_daily({"stop_at": "11:00"})
r.set_hf_daily({"on": False})
c = r.s["hf_daily"]
check("switching it off by hand clears the stop time", c["stop_at"] == "" and not c["stop_next"])
r.set_hf_daily({"on": True})
r._hf_clock(now)
check("turned on again later: it starts and no old stop time cuts it off", r.started and r.s["hf_daily"]["on"])

print("\n%d failed" % len(fails) if fails else "\nall passed")
sys.exit(1 if fails else 0)
