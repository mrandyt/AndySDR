"""UmKA-1's pictures (437.625 MHz) on the discone: after the ISS, before the rest (1 Jan 2027)."""
import datetime as dt, os, sys, tempfile, time, types
TMP = tempfile.mkdtemp(); os.environ.update(APPDATA=TMP, HOME=TMP, XDG_CONFIG_HOME=TMP)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from andysdr import satpass, satrx, scheduler
from andysdr.scheduler import Scheduler

fails = []
def check(name, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + name, "" if ok else extra)
    if not ok: fails.append(name)
class S(dict):
    def save(self): pass
n = 0
def planner(**s):
    global n; n += 1
    return satpass.SatPlanner(S(**s), path=os.path.join(TMP, f"t{n}.json"))
at = lambda *a: dt.datetime(*a).timestamp()

# settings, once
p = planner(sat_auto={"iss": {"enabled": True, "track": True}}, iss_sstv_437=True); c = p.cfg()["umka"]
check("a setup with the ISS on gets UmKA-1, with Doppler", c["enabled"] and c["track"] and c["freq"] == 437625000, c)
p.set_cfg("umka", enabled=False); p._add_umka()
check("only once: switched off, it stays off", not p.cfg()["umka"]["enabled"])
check("a setup without the ISS is left alone", not planner(sat_auto={"iss": {"enabled": False}}, iss_sstv_437=True).cfg()["umka"]["enabled"] and not planner().cfg()["umka"]["enabled"])

# which passes
p = planner(sat_auto={"umka": {"enabled": True}}); low, high = {"max_el": 25.0, "aos": 0}, {"max_el": 60.0, "aos": 0}
check("1-10 January: every pass", all(p.pass_wanted("umka", low, at(2027, 1, d, 12)) for d in (1, 2, 5, 10)))
check("afterwards only the high ones", not p.pass_wanted("umka", low, at(2027, 1, 12, 12)) and p.pass_wanted("umka", high, at(2027, 1, 12, 12)))
t = at(2027, 2, 1, 12); p.iss_event_seen(t, sid="umka")
check("a picture: every pass for 3 days", p.pass_wanted("umka", low, t + 2 * 86400) and not p.pass_wanted("umka", low, t + 4 * 86400))
check("... and the ISS's own event is untouched", not p.iss_event_on(t) and "iss_sstv_until" not in p.s)

# who comes first, with the real planner
p = planner(sat_auto={k: {"enabled": True} for k in ("iss", "umka", "ao73")}, umka_added=True, iss_sstv_437=True)
els = {"iss": 12.0, "umka": 80.0, "ao73": 85.0}
p.passes = lambda sid, now=None: [{"aos": T - 60, "los": T + 300, "max_el": els[sid]}] if sid in els else []
p.tuned_freq = lambda sid, ts=None: satpass.SATELLITES[sid]["freqs"][0]
p.look = lambda sid, ts: (40.0, 800.0, 120.0); p.observer = lambda: None; p.refresh_tles = lambda *a, **k: None
T = at(2027, 1, 2, 12)
check("the ISS first, even lower in the sky", p.due(T)[0] == "iss")
del els["iss"]; d = p.due(T); check("then UmKA-1, before AO-73", d[0] == "umka" )

# on the discone
class Disc:
    m_sq, want_audio, manual, m_freq, _auto_hold, touched, rec, share = -60.0, False, True, 144453000, 0.0, 0.0, None, False
    def __init__(self): self.log = []
    def cfg(self): return {"enabled": True, "device": "D", "gain": 30.0, "job": "scan", "share": self.share}
    def stop(self): self.log.append("stop")
    def restart(self): self.log.append("back")
    def _push(self): pass
class Rx:
    def __init__(self): self.job = None; self.log = []; self.claimed = False; self.last_error = ""
    def cfg(self): return {"enabled": True, "gain": 30.0}
    def busy(self): return self.job is not None
    def begin_job(self, j): self.job = j; self.log.append(j["sat"]); return True
    def end_job(self, why=None): self.job = None; self.log.append(why or "end")
r = types.SimpleNamespace(s=p.s, rx3=Disc(), issrx=Rx(), satrx=None, passlog=None, _emit=lambda *a: r.ev.append(a), ev=[])
sc = Scheduler(r, p.s); sc.sats = p; sc._emit = lambda: None; sc._rx3_back_after_pass = lambda *a, **k: None
now = lambda: dt.datetime.fromtimestamp(T)
r.rx3.touched = time.time(); r.rx3.rec = object(); r.rx3.share = True; sc._tick_iss(now())
check("it takes the discone while it is being used, recording and shared", r.issrx.log == ["umka"] and "UmKA-1 for pictures" in str(r.ev), (r.issrx.log, r.ev))
els["iss"] = 12.0; sc._tick_iss(now())
check("the ISS rises: UmKA-1 makes way", r.issrx.log == ["umka", "the ISS comes first", "iss"], r.issrx.log)
sc._tick_iss(now()); check("... and does not push the ISS off again", len(r.issrx.log) == 3, r.issrx.log)
del els["iss"]; sc.running3["until"] = now(); sc._tick_iss(now()); sc._tick_iss(now())
check("the ISS has set: UmKA-1 carries on if it is still up", r.issrx.log[-1] == "umka", r.issrx.log)
r.issrx.end_job(); sc.running3 = None; p.done.clear(); els.pop("umka"); r.rx3.touched = 0; r.rx3.rec = None; r.rx3.share = False; sc._tick_iss(now()); els["umka"] = 30.0; sc._tick_iss(now())
check("UmKA-1 takes over from AO-73", r.issrx.log[-3:] == ["ao73", "UmKA-1 comes first", "umka"], r.issrx.log)

print("ALL PASS" if not fails else "FAILED: " + "; ".join(fails)); sys.exit(1 if fails else 0)
