"""ISS pictures on 437.550 MHz with the discone, before everything else (28 Dec 2026)."""
import datetime as dt, os, sys, tempfile, threading, time, types
TMP = tempfile.mkdtemp(); os.environ.update(APPDATA=TMP, HOME=TMP, XDG_CONFIG_HOME=TMP)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import numpy as np
from andysdr import satpass, satrx, scheduler, sstv
from andysdr.scheduler import Scheduler, prio_of

fails = []
def check(name, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + name, "" if ok else extra)
    if not ok: fails.append(name)

ISS = 437550000
class S(dict):
    def save(self): pass

# ------------------------------------------------------------------ settings, once
s = S(sat_auto={"iss": {"enabled": False, "days": [0, 1, 3], "track": False}, "goes19": {"enabled": False}})
c = satpass.SatPlanner(s, path=os.path.join(TMP, "t1.json")).cfg()
check("a setup that had the ISS: on, every day, Doppler, 437.550 MHz", c["iss"]["enabled"] and c["iss"]["days"] == [] and c["iss"]["track"] and c["iss"]["freq"] == ISS, c["iss"])
check("nothing else is switched on", not any(v["enabled"] for k, v in c.items() if k not in ("iss", "umka")))
s["sat_auto"]["iss"]["enabled"] = False
check("only once: switched off afterwards, it stays off", not satpass.SatPlanner(s, path=os.path.join(TMP, "t1.json")).cfg()["iss"]["enabled"])
check("a new setup is left alone", not satpass.SatPlanner(S(), path=os.path.join(TMP, "t2.json")).cfg()["iss"]["enabled"])
check("145.800 can still be chosen", satpass.SATELLITES["iss"]["freqs"] == [ISS, 145800000])

# ------------------------------------------------------------------ events
pl = satpass.SatPlanner(S(sat_auto={"iss": {"enabled": True}}), path=os.path.join(TMP, "t3.json"))
at = lambda *a: dt.datetime(*a).timestamp()
low = {"max_el": 14.0, "aos": 0}
check("in the Holidays 2026 event every pass is taken", all(pl.pass_wanted("iss", low, at(*d)) for d in ((2026, 12, 31, 9), (2027, 1, 7, 22))))
check("outside an event only the high ones", not pl.pass_wanted("iss", low, at(2026, 12, 20, 9)) and pl.pass_wanted("iss", {"max_el": 60.0, "aos": 0}, at(2026, 12, 20, 9)))
check("a low pass on the first day is already listed two days before", pl.pass_wanted("iss", dict(low, aos=at(2026, 12, 31, 12)), at(2026, 12, 29, 12)))

# ------------------------------------------------------------------ priorities
check("SSTV beats everything, by hand and GOES too", prio_of({"action": "sstv", "sat": "iss"}, 2) > prio_of({"action": "sstv", "priority": 0}) > prio_of({"action": "wefax"}, 3) > 2 and prio_of({"action": "goes", "sat": "goes19"}, 0) == 0)

class Sats:
    """Passes by hand: the test says what is up."""
    def __init__(self): self.up, self.done, self.seen = [], set(), 0
    def due(self, now, only=None):
        best = None
        for sid, el in self.up:
            d = satpass.SATELLITES[sid]
            if (only is None or only(sid, d)) and f"sat:{sid}" not in self.done:
                r = (satpass.sstv_rank(sid, d), el)
                if best is None or r > best[0]: best = (r, sid, el, d)
        if not best: return None
        _r, sid, el, d = best
        geo = d["kind"] == "geo"
        return sid, {"aos": now - 60, "max_el": el, "geo": geo}, f"sat:{sid}", {"id": f"sat:{sid}", "name": d["name"] + " pass", "sat": sid, "freq": d["freqs"][0], "mode": d["mode"], "action": d["action"], "max_el": el, "geo": geo}, now + 600
    def tuned_freq(self, sid, ts=None): return satpass.SATELLITES[sid]["freqs"][0]
    def look(self, sid, ts): return (40.0, 800.0, 120.0)
    def cfg(self): return {k: {"freq": d["freqs"][0]} for k, d in satpass.SATELLITES.items()}
    def refresh_tles(self): pass
    def observer(self): return None
    def status(self): return {"sats": []}
    def iss_event_seen(self, now=None, sid="iss"): self.seen += 1

class Main:
    """The main radio, and a discone that only notes what happens to it."""
    def __init__(self, disc=True, **st):
        self.s, self.log, self.events = S(rx3_m_gain=30.0, **st), [], []
        self.rx3 = Disc(self) if disc else None; self.satrx = None; self.passlog = None
        self.issrx = satrx.IssRx3(self) if disc else None
    def begin_job(self, j): self.log.append("main " + j["action"])
    def end_job(self, why=None): self.log.append("main end")
    def retune_job(self, f): pass
    def _emit(self, k, v): self.events.append((k, v))
class Disc:
    m_sq, want_audio, manual, m_freq, _auto_hold, run, error = -60.0, True, True, 144453000, 0.0, True, ""
    def __init__(self, r): self.radio, self.dspec, self.on, self.shown = r, None, {"enabled": True, "device": "D", "gain": 30.0, "job": "showers", "share": False}, []
    def cfg(self): return self.on
    def key(self): return "D"
    def stop(self): self.radio.log.append("discone stop"); self.run = False
    def restart(self): self.radio.log.append("discone back"); self.run = True
    def _push(self): self.shown.append(self.radio.issrx.on_screen())
    def _wf_bytes(self, db): return np.zeros(len(db), np.uint8)
    def _fine(self, x): return {}

def sch(r):
    sc = Scheduler(r, r.s); sc.sats = Sats(); sc._emit = lambda: None; r.scheduler = sc
    return sc
NOW = dt.datetime(2026, 12, 31, 12, 0)

r = Main(disc=False); sc = sch(r)
sc.sats.up = [("goes19", 30.0)]; sc.tick(NOW); a = list(r.log)
sc.sats.up = [("goes19", 30.0), ("meteor_m23", 80.0), ("iss", 12.0)]; sc.tick(NOW)
check("no discone: the main radio leaves GOES for the ISS, even with a higher Meteor pass up", a == ["main goes"] and r.log == ["main goes", "main end", "main sstv"], r.log)
r = Main(disc=False); sc = sch(r)
for j in ({"id": "w", "name": "W", "freq": 4608100, "mode": "USB", "action": "wefax", "start": "11:00", "duration": 5, "priority": 2, "date": "2026-12-31"},
          {"id": "p", "name": "20 m SSTV", "freq": 14230000, "mode": "USB", "action": "sstv", "start": "12:01", "duration": 10, "priority": 0, "date": "2026-12-31"}): sc.save_job(j)
sc.run_now("w"); sc.running["until"] = NOW + dt.timedelta(hours=1); sc.tick(NOW + dt.timedelta(minutes=2))
check("any other SSTV capture takes over too, even from one started by hand", r.log == ["main wefax", "main end", "main sstv"], r.log)

# ------------------------------------------------------------------ a real picture through the real receiver
DUR, OFF = 45.0, 3.0
aud = sstv.encode("Robot 36"); fs = satrx.SAMPLE_RATE
class Dongle:
    """A dongle hearing the ISS: Robot 36 as FM on 437.550 MHz, Doppler from +9 to -9 kHz, moving fastest in the middle."""
    key = "D"; label = "Discone dongle"; index = 0; serial = "D"
    def __init__(self): self.t = 0.0; self.n = 0; self.ph = 0.0; self.rng = np.random.default_rng(3); self.opened = 0; self.gain = 30.0
    def dop(self, t): return -9000 * np.tanh((np.asarray(t) - DUR / 2) / 40.0 * 1.0)
    def open(self): self.opened += 1
    def close(self): self.opened -= 1
    def set_sample_rate(self, x): self.sample_rate = x
    def set_center(self, x): self.center = x
    def set_gain(self, g): self.gain = g
    def set_ppm(self, p): pass
    def gain_range(self): return (0.0, 49.6)
    def read(self, n):
        if self.t > DUR + 2: time.sleep(0.05); return np.zeros(0, np.complex64)
        t = self.t + np.arange(n) / fs
        i = ((t - OFF) * sstv.FS).astype(int); on = (i >= 0) & (i < len(aud))
        a = np.where(on, aud[np.clip(i, 0, len(aud) - 1)], 0.0)
        f = ISS + self.dop(t) - self.center + 3500 * a
        ph = self.ph + 2 * np.pi * np.cumsum(f) / fs; self.ph = ph[-1] % (2 * np.pi)
        x = 0.05 * (self.rng.standard_normal(n) + 1j * self.rng.standard_normal(n)) * 10 ** ((self.gain - 30) / 20)
        self.t += n / fs
        return (x + np.where(on, 0.04, 0.0) * np.exp(1j * ph)).astype(np.complex64)
dev = Dongle()
r = Main(); sc = sch(r); sc.sats.up = [("iss", 57.0)]
iss = r.issrx; iss.candidates = lambda force=False: [dev]; iss.DOPPLER_S = 0.01
iss._gain_alive = lambda d: True
seen = threading.Event()
sc._rx3_back_after_pass = lambda rx3, **k: (rx3.restart(), seen.set())
sc.sats.tuned_freq = lambda sid, ts=None: int(ISS + dev.dop(dev.t))
sc.tick(NOW)
check("the ISS takes the discone although it was being listened to by hand", r.log == ["discone stop"] and iss.busy() and sc.running3 and not sc.running, (r.log, sc.running3))
check("... at the gain it is listened with, and says so", iss.job_gain == 30.0 and any("goes back to 144.4530 MHz" in str(v) for k, v in r.events), [v for k, v in r.events if k == "event"])
check("an update does not install meanwhile", "ISS" in str(sc.install_blocker(now=NOW)))
st = sc.status(); check("the scheduler's status shows it", st["running3"]["freq"] == ISS and "running" in st)
t0 = time.time()
while dev.t <= DUR + 2 and time.time() - t0 < 150: time.sleep(0.1)
shown = [x for x in r.rx3.shown if x]
check("the discone's screen shows the pass", shown and shown[-1]["running"] and shown[-1]["mode"] == "sstv" and abs(shown[-1]["m_freq"] - ISS) < 10000 and "ISS" in shown[-1]["detail"], shown[-1:])
kinds = {k for k, _v in r.events}
check("... with its waterfall, sound and level", {"spectrum3", "audio3", "rx3_level"} <= kinds and "satspec" not in kinds, kinds)
sc.tick(NOW + dt.timedelta(minutes=11)); seen.wait(5)
check("afterwards the dongle is closed and the discone goes back", r.log == ["discone stop", "discone back"] and dev.opened == 0 and not iss.busy() and sc.running3 is None, (r.log, dev.opened))
sc.tick(NOW + dt.timedelta(minutes=12)); check("the same pass is not started twice", r.log.count("discone stop") == 1)
rec = iss.passlog.rows[-1]; row = iss.passlog.view(1)[0]
pics = [f for f in os.listdir(iss.decoders.images_dir) if f.endswith("Robot36.png")]
check("one picture, counted once, in the pass report", len(pics) == 1 and rec["images"] == 1 and rec["action"] == "sstv", (pics, rec))
check("... and the report line on screen says it has a picture", row["images"] == 1 and "1" in str(row["result"]), row)
check("a picture means an event is on: every pass from now on", sc.sats.seen == 1)
if pics:
    from PIL import Image
    got = np.asarray(Image.open(os.path.join(iss.decoders.images_dir, pics[0])).convert("RGB")).astype(float); want = sstv.test_pattern(320, 240).astype(float)
    err = float(np.abs(got - want).mean())
    check("the picture is right (Robot 36, Doppler followed)", got.shape == want.shape and err < 25, err)
    if len(sys.argv) > 1: Image.open(os.path.join(iss.decoders.images_dir, pics[0])).save(sys.argv[1])

# ------------------------------------------------------------------ when things go wrong
class Dead(Dongle):
    def open(self): raise OSError("rtlsdr_open -3")
r = Main(); sc = sch(r); sc.sats.up = [("iss", 57.0)]; r.issrx.candidates = lambda force=False: [Dead()]
sc.tick(NOW); check("dongle will not open: the discone goes straight back and the main radio is left alone", r.log == ["discone stop", "discone back"] and not r.issrx.busy() and not sc.running, r.log)
sc.tick(NOW); check("... it does not try again at once", len(r.log) == 2)
sc._iss_retry = 0; d2 = Dongle(); r.issrx.candidates = lambda force=False: [d2]; r.issrx._gain_alive = lambda d: True
sc.tick(NOW); check("... but it does a little later, for the rest of the pass", r.issrx.busy() and sc.running3)
sc._rx3_back_after_pass = lambda rx3, **k: rx3.restart()
r.issrx.end_job("receiver stopped"); sc.tick(NOW); check("a dongle that stops half way: given back, and the pass may be tried again", sc.running3 is None and "sat:iss" not in sc.sats.done and r.log[-1] == "discone back" or time.sleep(0.5) or r.log[-1] == "discone back", r.log)
check("ISS packet radio is not SSTV: not taken by this", sc.sats.due(0, only=scheduler.is_sstv)[0] == "iss" and not scheduler.is_sstv("iss_aprs", satpass.SATELLITES["iss_aprs"]))

# Receiver 3 itself: nothing restarts it while the ISS has its dongle
from andysdr import rx3 as R
x = R.Rx3.__new__(R.Rx3); x.radio = types.SimpleNamespace(issrx=types.SimpleNamespace(busy=lambda: True, on_screen=lambda: {"mode": "sstv"})); x._push = lambda: None
x.stop = lambda: fails.append("stop was called"); x.restart(); x._status = lambda: {"mode": "manual", "gain": 1}
check("Receiver 3 leaves the dongle alone during the pass", x.status() == {"mode": "sstv", "gain": 1} and "stop was called" not in fails)
x.radio.issrx.busy = lambda: False; check("... and is itself again afterwards", x.status()["mode"] == "manual")

print("ALL PASS" if not fails else "FAILED: " + "; ".join(fails)); sys.exit(1 if fails else 0)
