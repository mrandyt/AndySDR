"""24 Dec 2026, "Stop only for": the discone's search stops only for the types of signal that are ticked. Uses the real
classifier on made-up signals, and the real scan code with a fake dongle and decoder."""
import os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
import autoid_signals as G
from andysdr import rx3 as R
from andysdr.autodetect import SignalClassifier

fails = []
def check(name, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + name, "" if ok else extra)
    if not ok: fails.append(name)

# 1. what the classifier says about each real type of signal, put through the filter
rng = np.random.default_rng(3)
for name, make, types in (("DMR handset", G.dmr_burst, {"dmr"}), ("P25", G.p25_cont, {"p25"}), ("NXDN", G.nxdn48, {"nxdn"}),
                          ("pager", G.pocsag, {"pager"}), ("FM voice", G.fm_voice, {"analogue"}), ("TETRA", G.tetra, set())):
    got = make(rng, 25)
    iq = got[0] if isinstance(got, tuple) else got
    audio = got[1] if isinstance(got, tuple) and len(got) > 1 and hasattr(got[1], "__len__") and not isinstance(got[1], str) else G._fm_demod(iq)
    res = SignalClassifier().classify(iq, audio, "NFM", 460e6)
    sig = dict(res or {}, stable=True)
    for w in R.SCAN_WANTS:
        v = R.want_verdict([w], sig, 1.0)
        if w in types:
            check(f"{name}: stops when {w} is ticked", v == "yes", sig.get("kind"))
        elif not (w in ("dmr", "p25") and types & {"dmr", "p25"}):        # those two may need the decoder: tested below
            check(f"{name}: passed over when only {w} is ticked", v == "no", sig.get("kind"))
check("nothing ticked: any signal", R.want_verdict([], None, 0) == "yes")
check("still working it out: waits", R.want_verdict(["dmr"], None, 1) == "wait" and R.want_verdict(["dmr"], {"stable": False, "kind": "DMR"}, 1) == "wait")
check("never recognised: gives up", R.want_verdict(["dmr"], None, 6) == "no")

# 2. the scan loop
class S(dict):
    def save(self): pass
class Dec:
    def __init__(self): self.active, self.sub = None, "auto"; self.sync = False
    def start(self, d, sub): self.active, self.sub = d, sub; return True
    def stop(self): self.active = None
    def feed(self, o): pass
    def dsd_recent_sync(self, s): return self.sync
class Dev:
    def read(self, n): return np.full(4800, 0.1, np.complex64)
    def set_center(self, f): pass
class Rx:
    mode = "NFM"
    def process(self, x, off): return {"level_db": -20.0, "audio": np.zeros(240, np.float32), "squelch_open": True}
    def set_mode(self, m): pass

def make(want, **kw):
    r = R.Rx3.__new__(R.Rx3)
    r.s = S(auto_identify=True, rx3_job="scan", rx3_scan_sq=-45.0, rx3_scan_mode="NFM", rx3_scan_want=want, **kw)
    r.sound = []
    r.radio = type("Rd", (), {"decoders": None, "lastheard": None, "_emit": lambda s, k, d: r.sound.append(k)})()
    r._push = lambda: None; r.logs = []; r._log = r.logs.append; r._emit_wf = lambda *a: None
    r.decoders = Dec(); r._dec = lambda: r.decoders
    r.m_freq, r.m_mode, r.manual, r._retune, r.want_audio = 99e6, "WFM", False, False, True
    r.dev, r.mrx, r.discard, r.error, r.fs = Dev(), Rx(), 0, "", R.FS
    r.scan_windows, r.scan_centres, r.scan_wi, r.scan_pass = [453e6, 454e6], [453100000], 0, 0
    r.scan_freq, r.scan_parked, r.center, r.scan_floor = 453100000, True, 453350000, -60.0
    r.scan_since = r.scan_hold = time.time(); r.scan_hits = [{"freq": 453100000, "t": r.scan_since, "db": 20}]
    r._auto(); r._auto_feed = lambda *a, **k: None; r.signal = None
    return r

def sig(kind, dec="", sub="auto"): return {"kind": kind, "label": kind, "stable": True, "decoder": dec, "sub": sub}

r = make(["dmr"]); r._scan_block(r.dev)
check("checking a stop: parked, silent, says so", r.scan_parked and "audio3" not in r.sound and "checking" in r.detail and "DMR" in r.detail, r.detail)
r.signal = sig("NXDN / dPMR", "dsd", "nxdn48"); r._scan_block(r.dev)
check("NXDN found while only DMR is ticked: moves on, no decoder", not r.scan_parked and not r.manual and r.decoders.active is None)
check("... left alone for about a minute, and not listed as a find", 50 < r.scan_skip[453100000] - time.time() < 70 and not r.scan_hits)
r = make(["dmr"]); r.signal = sig("DMR", "dsd", "dmr"); r._scan_block(r.dev)
check("DMR found: holds and decodes", r.manual and r.decoders.active == "dsd" and r._auto_hold)
r = make(["analogue"]); r.signal = sig("FM voice"); r._scan_block(r.dev)
check("analogue voice found: plays", r.scan_parked and "audio3" in r.sound)
r.signal = sig("Unidentified signal"); r._scan_block(r.dev)
check("... and one odd second does not cut it off", r.scan_parked)
r = make([]); r.signal = None; r._scan_block(r.dev)
check("nothing ticked: exactly as before", r.scan_parked and "audio3" in r.sound)
r = make(["dmr"]); r.s["auto_identify"] = False; r._scan_block(r.dev)
check("Auto ID off: the filter stands aside rather than skipping everything", r.scan_parked and "audio3" in r.sound)

# 3. DMR or P25: the decoder decides
for line, stays in (("12:00:00 Sync: +DMR  [slot1]  slot2  | Color Code=01 | VLC", True), ("12:00:00 Sync: +P25p1  NAC: 293", False)):
    r = make(["dmr"]); r.signal = sig("P25 / DMR", "dsd"); r._scan_block(r.dev); r.decoders.sync = True
    for _ in range(5): r._want_line(line)
    r._scan_hold_check({"level_db": -20})
    check(("stays on" if stays else "leaves") + " a signal the decoder says is " + ("DMR" if stays else "P25"), r.manual is stays)
r = make(["dmr"]); r.signal = sig("P25 / DMR", "dsd"); r._scan_block(r.dev)
r._want_line("Sync: +P25p1 (CRC ERR)"); r._auto_hold -= R.WANT_CONFIRM_S + 1; r._scan_hold_check({"level_db": -20})
check("never confirmed: leaves after 15 s", not r.manual)

# 3b. seen live on 167.925: search squelch OPEN, signal -30, noise -44
r = make(["dmr"], ); r.s["rx3_scan_sq"] = -120.0; r.signal = sig("DMR", "dsd", "dmr"); r._scan_block(r.dev)
r._scan_hold_check({"level_db": -30}); r._scan_hold_check({"level_db": -44}); stayed = r.manual
r._hold_act -= R.SCAN_RESUME_S + 1; r._scan_hold_check({"level_db": -44})
check("squelch open: still moves on once the signal has gone", stayed and not r.manual)
r = make(["dmr"]); r.s["rx3_scan_sq"] = -120.0; r.signal = sig("DMR", "dsd", "dmr"); r._scan_block(r.dev)
r._scan_hold_check({"level_db": -30}); r._hold_act -= 60; r._scan_hold_check({"level_db": -33})
check("... and stays while it is there", r.manual)
r = make(["dmr"]); r.scan_centres = list(range(453080000, 453125000, 5000)); r.signal = sig("FM voice"); r._scan_block(r.dev)
check("the next 5 kHz steps of a signal passed over are passed over too", 453105000 in r.scan_skip and 453095000 in r.scan_skip and 453115000 not in r.scan_skip)

# 4. settings
r = make([]); r.scan_skip = {1: 9e9}; r.restart = lambda: fails.append("restarted")
r.configure(scan_want=["pager", "dmr", "rubbish"])
check("ticks are saved in order, nonsense dropped, no restart", r.cfg()["scan_want"] == ["dmr", "pager"] and r.scan_skip == {} and "restarted" not in fails)

print("ALL PASS" if not fails else "FAILED: " + "; ".join(fails))
sys.exit(1 if fails else 0)
