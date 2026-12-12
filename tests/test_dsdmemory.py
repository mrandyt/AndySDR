"""DSD-FME Auto: remember the frame type that locked on each frequency, and do not drop a decoder that just locked."""
import os, sys, time, types
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from andysdr import decoders as D
from andysdr import engine as E

fails = []
def check(name, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + name, "" if ok else extra)
    if not ok: fails.append(name)

class S(dict):
    saves = 0
    def save(self): S.saves += 1

def mgr(freq=167_925_000):
    m = D.DecoderManager.__new__(D.DecoderManager)
    m.settings = S(); m.freq_fn = lambda: freq; m.emit = lambda *a: None; m.active = "dsd"; m.sub = "auto"
    m.dsd_try = 0; m.dsd_sync_t = 0.0; m.dsd_lock_t = 0.0; m.dsd_flags = ['-ft']
    m.dsd_good = D.deque(maxlen=400); m.dsd_saved = False; m.on_dsd_line = None
    return m

m = mgr()
check("a new frequency has nothing remembered", m._dsd_recall() is None)
m.dsd_flags = ['-fn']                          # locked while trying -fn
m._dsd_remember()
check("a lock is remembered for the frequency (and saved)", m.settings["dsd_memory"] == {"167925": ["-fn"]} and S.saves == 1, m.settings)
check("... and recalled as the same place in the list", m._dsd_recall() == 1)
m._dsd_remember(); check("remembering the same thing again does not save again", S.saves == 1)
m2 = mgr(167_925_400); m2.settings = m.settings
check("the same channel (within 0.5 kHz) finds it", m2._dsd_recall() == 1)
m3 = mgr(168_000_000); m3.settings = m.settings
check("another frequency does not", m3._dsd_recall() is None)
m.dsd_flags = ['-ft']; m._dsd_remember()
check("a different lock later replaces the old one", m.settings["dsd_memory"]["167925"] == ["-ft"])
m.settings["dsd_memory"]["167925"] = ["-zz"]
check("a stale or unknown entry is ignored", m._dsd_recall() is None)
for i in range(D.DecoderManager.DSD_MEMORY_MAX + 20):
    mm = mgr(100_000_000 + i * 12_500); mm.settings = m.settings; mm.dsd_flags = ['-fi']; mm._dsd_remember()
check("the memory is capped, dropping the oldest", len(m.settings["dsd_memory"]) == D.DecoderManager.DSD_MEMORY_MAX)
m4 = mgr(0); m4.dsd_flags = ['-fn']; m4._dsd_remember()
check("no frequency known: nothing is stored", "" not in m4.settings.get("dsd_memory", {}))

check("a frame type Auto never tries is not stored", (lambda x: (setattr(x, "dsd_flags", ["-fs"]), x._dsd_remember(), "167925" not in x.settings.get("dsd_memory", {}))[-1])(mgr()))

# which lines count as a lock, and when it is worth remembering
f = mgr(); f.dsd_flags = ["-fi"]
f._dsd_filter("18:11:10 Sync: NXDN48  RTCH Data           UDCH (CRC ERR)")
f._dsd_filter("18:11:10 Sync: +DMR  [slot1]  slot2  | CACH/Burst FEC ERR")
f._dsd_filter("Sync: no sync")
check("lines marked ERR and 'no sync' are not a lock", f.dsd_sync_t == 0.0 and len(f.dsd_good) == 0)
f._dsd_filter("18:11:15 Sync: NXDN48  RDCH V1+F2  RAN 01 PF X/4")
check("one stray clean sync is not a lock", f.dsd_sync_t > 0 and f.dsd_lock_t == 0.0 and not f._dsd_holding())
for _ in range(2): f._dsd_filter("18:11:16 Sync: NXDN48  RDCH V1+F2  RAN 01 PF X/4")
check("three clean frames are a real lock but not yet worth remembering", f._dsd_holding() and f.dsd_lock_t > 0 and not f.dsd_saved and "dsd_memory" not in f.settings)
for _ in range(3): f._dsd_filter("18:11:17 Sync: NXDN48  RDCH V1+F2  RAN 01 PF X/4")
check("six clean frames are still not enough to remember (a wrong frame type manages that)", not f.dsd_saved and "dsd_memory" not in f.settings)
for _ in range(14): f._dsd_filter("18:11:18 Sync: NXDN48  RDCH V1+F2  RAN 01 PF X/4")
check("twenty clean frames in a few seconds are remembered", f.dsd_saved and f.settings["dsd_memory"] == {"167925": ["-fi"]}, f.settings)
f2 = mgr(); f2.dsd_flags = ["-ft"]; f2.settings = f.settings
f2.dsd_good.extend([time.time() - 30] * 10)
f2._dsd_filter("18:11:17 Sync: +DMR  [slot1]  slot2  | Color Code=01 | IDLE")
check("old frames do not add up to a lock", not f2.dsd_saved and f.settings["dsd_memory"] == {"167925": ["-fi"]})
f3 = mgr(); f3.dsd_flags = ["-ft"]; f3.settings = f.settings
for _ in range(22): f3._dsd_filter("18:12:52 Sync: +DMR   slot1  [slot2] | Color Code=01 | IDLE")
check("a later sustained lock on another frame type replaces it", f.settings["dsd_memory"]["167925"] == ["-ft"])

# recent lock
r = mgr(); r.dsd_lock_t = time.time() - 5
check("a lock 5 s ago counts as recent", r.dsd_recent_sync(30))
r.dsd_lock_t = time.time() - 60
check("a lock a minute ago does not", not r.dsd_recent_sync(30))
r.dsd_lock_t = 0.0
check("never locked is not recent", not r.dsd_recent_sync(30))
r.dsd_sync_t = time.time()
check("a single stray sync on noise is not a recent lock", not r.dsd_recent_sync(30))

# the engine must not stop a freshly locked DSD decoder because the classifier briefly says "FM voice"
class Dec:
    def __init__(s, recent): s.active = "dsd"; s.recent = recent; s.stopped = 0; s.sstv = None
    def dsd_recent_sync(s, n): return s.recent
    def stop(s): s.stopped += 1
def eng(recent):
    return types.SimpleNamespace(decoders=Dec(recent), auto_owned=True, auto_failed=set(), auto_mode_prev=None, mode="NFM",
                                 _set_signal=lambda r: None, _push_state=lambda *a: None, rx=None)
voice = {"kind": "FM voice", "stable": True, "decoder": "", "sub": "auto"}
e = eng(True); E.Radio._auto_apply(e, dict(voice))
check("a voice reading right after a lock leaves the decoder running", e.decoders.stopped == 0 and e.auto_owned)
e = eng(False); E.Radio._auto_apply(e, dict(voice))
check("with no recent lock, plain voice still stops it (as before)", e.decoders.stopped == 1 and not e.auto_owned)

# analogue voice: the demodulator follows what is on the air - two readings in a row, never over a hand-picked mode
class Rx:
    def __init__(s): s.mode = None
    def set_mode(s, m): s.mode = m
def eng_idle(mode, lock=False):
    ev = []
    e = types.SimpleNamespace(decoders=types.SimpleNamespace(active=None, sub="auto", stopped=0), auto_owned=False, auto_failed=set(), auto_mode_prev=None, mode=mode,
                              _set_signal=lambda r: None, _push_state=lambda *a: None, rx=Rx(), _emit=lambda k, d: ev.append(d),
                              auto_mode_lock=lock, auto_mode_vote=(None, 0))
    e._auto_voice_mode = lambda r: E.Radio._auto_voice_mode(e, r)
    e._auto_on_signal = lambda r: E.Radio._auto_on_signal(e, r)
    e.sq_open = True
    e.ev = ev; return e
def feed(e, r, n):
    for _ in range(n): E.Radio._auto_apply(e, dict(r))
fm_nfm = dict(voice, mode="NFM"); am = {"kind": "AM voice", "stable": True, "decoder": "", "sub": "auto", "mode": "AM"}
usb = {"kind": "SSB voice", "stable": True, "decoder": "", "sub": "auto", "mode": "USB"}
# A run of readings is needed, not two: two was enough for the silence between ACARS bursts to flip the
# demodulator to FM and back about once a second. See tests/test_automode.py.
e = eng_idle("DIG"); feed(e, voice, E.AUTO_MODE_VOTES - 1)
check("a run one short of the mark does not switch yet", e.mode == "DIG")
feed(e, voice, 1)
check("the one that completes the run switches DIG to NFM and says so",
      e.mode == "NFM" and e.rx.mode == "NFM" and len(e.ev) == 1, (e.mode, e.ev))
e = eng_idle("DIG25"); feed(e, voice, E.AUTO_MODE_VOTES); check("... also from DIG25", e.mode == "NFM")
e = eng_idle("NFM"); feed(e, am, E.AUTO_MODE_VOTES)
check("AM voice heard in NFM switches to AM", e.mode == "AM" and e.rx.mode == "AM" and "AM" in e.ev[0]["text"], (e.mode, e.ev))
e = eng_idle("AM"); feed(e, fm_nfm, E.AUTO_MODE_VOTES); check("FM voice heard in AM switches to NFM", e.mode == "NFM")
e = eng_idle("NFM"); feed(e, usb, E.AUTO_MODE_VOTES); check("sideband voice switches to USB", e.mode == "USB")
e = eng_idle("USB"); feed(e, dict(usb, mode="LSB"), E.AUTO_MODE_VOTES); check("... or to LSB", e.mode == "LSB")
e = eng_idle("FM"); feed(e, fm_nfm, E.AUTO_MODE_VOTES + 1); check("FM and NFM are the same thing: no change", e.mode == "FM" and e.rx.mode is None)
e = eng_idle("NFM", lock=True); feed(e, am, E.AUTO_MODE_VOTES + 2); check("a mode you picked by hand is never overridden", e.mode == "NFM")
for m_ in ("WFM", "CW"):
    e = eng_idle(m_); feed(e, am, E.AUTO_MODE_VOTES + 1); check(f"{m_} is left alone", e.mode == m_)
e = eng_idle("NFM"); feed(e, voice, E.AUTO_MODE_VOTES + 1); check("plain unsure voice in NFM changes nothing", e.mode == "NFM" and e.rx.mode is None)
e = eng_idle("NFM"); feed(e, am, E.AUTO_MODE_VOTES - 1); feed(e, voice, 1); feed(e, am, E.AUTO_MODE_VOTES - 1)
check("a single odd reading in the middle breaks the run", e.mode == "NFM")
e = eng_idle("DIG"); feed(e, dict(voice, stable=False), E.AUTO_MODE_VOTES + 2); check("a not-yet-stable reading changes nothing", e.mode == "DIG")
e = eng_idle("DIG"); e.decoders.active = "dsd"; feed(e, voice, E.AUTO_MODE_VOTES + 2); check("a decoder chosen by the user keeps the digital mode", e.mode == "DIG")

# Auto must not be fooled by one false sync, and must not swap a decoder that is really locked
class Tcp: clients = [object()]
def cyc(**kw):
    c = mgr(); c.sub = "auto"; c.dsd_gen = 1; c.dsd_t0 = time.time() - 10; c.dsd_restarts = 0
    c.tcp = Tcp(); c.launched = []; c.logged = []
    c._launch_dsd = lambda sub, flags=None: (c.launched.append(flags), setattr(c, "dsd_t0", time.time()), setattr(c, "active", ""))
    c.log = lambda m: c.logged.append(m)
    for k, v in kw.items(): setattr(c, k, v)
    return c

def run_cycle(c, seconds=1.6):
    import threading
    t = threading.Thread(target=c._dsd_cycle, args=(1,), daemon=True); t.start(); t.join(seconds); c.active = ""; t.join(1.0)

c = cyc(); c._dsd_filter("10:06:46 Sync: +DMR   slot1  [slot2]")          # ONE false sync on noise ...
run_cycle(c)
check("one stray sync does not stop Auto trying the next frame type", len(c.launched) >= 1, c.launched)
c = cyc()
for _ in range(8): c._dsd_filter("10:08:01 Sync: +DMR  [slot1]  slot2  | Color Code=01 | IDLE")
run_cycle(c)
check("a steady DMR lock keeps its frame type (no rotating away)", not c.launched, c.launched)
c = cyc(); c.dsd_keep_t = c.dsd_lock_t = time.time() - 40; c.dsd_t0 = time.time() - 60   # solid lock 40 s ago, quiet since (between calls)
run_cycle(c)
check("a quiet spell after a real lock does not rotate away either", not c.launched, c.launched)
c = cyc(); c.dsd_lock_t = time.time() - 40; c.dsd_t0 = time.time() - 60        # only a brief, weak "lock" (a few lucky frames) 40 s ago
run_cycle(c)
check("... but a brief weak lock earns no stay: Auto tries the next frame type", len(c.launched) >= 1, c.launched)
c = cyc(); c.dsd_lock_t = time.time() - 400; c.dsd_t0 = time.time() - 500
run_cycle(c)
check("a very old lock no longer holds it", len(c.launched) >= 1)

def eng2(recent, sub="auto", age=60.0):
    d = types.SimpleNamespace(active="dsd", sub=sub, dsd_t0=time.time() - age, started=[], stopped=0, sstv=None, pre=[])
    d.dsd_recent_sync = lambda n: recent
    d.start = lambda dec, s: (d.started.append((dec, s)), True)[1]
    d.stop = lambda: None
    d.feed = lambda x: None
    return types.SimpleNamespace(decoders=d, auto_owned=True, auto_failed=set(), auto_mode_prev=None, mode="DIG",
                                 _set_signal=lambda r: None, _push_state=lambda *a: None, _emit=lambda *a: None,
                                 rx=types.SimpleNamespace(set_mode=lambda m: None), pre=[], s={})
dmr = {"kind": "DMR", "label": "DMR", "stable": True, "decoder": "dsd", "sub": "dmr", "mode": "DIG"}
gen = {"kind": "P25 / DMR", "label": "P25 / DMR", "stable": True, "decoder": "dsd", "sub": "auto", "mode": "DIG"}
tet = {"kind": "TETRA", "label": "TETRA", "stable": True, "decoder": "tetra", "sub": "", "mode": "DIG25"}
e = eng2(True); E.Radio._auto_apply(e, dict(dmr))
check("a locked DSD is not restarted into another sub-mode", not e.decoders.started)
e = eng2(True); E.Radio._auto_apply(e, dict(tet))
check("a locked DSD is not swapped for another decoder by one odd second", not e.decoders.started)
e = eng2(False, sub="dmr", age=5); E.Radio._auto_apply(e, dict(gen))
check("a specific type is not downgraded to generic Auto in the first seconds", not e.decoders.started)
e = eng2(False, sub="dmr", age=40); E.Radio._auto_apply(e, dict(gen))
check("... but with nothing locked for a good while, generic Auto rotates through the frame types", e.decoders.started == [("dsd", "auto")], e.decoders.started)
e = eng2(False, sub="auto", age=5); E.Radio._auto_apply(e, dict(dmr))
check("generic Auto still moves to a specific DMR reading when nothing is locked", e.decoders.started == [("dsd", "dmr")], e.decoders.started)

# optional gate: no noise to the decoder while the squelch has been closed for a while
g = mgr(); g.settings["dsd_gate"] = False
check("gate off: the decoder always gets the audio", g._dsd_gate_pass(False, 100.0) and g._dsd_gate_pass(False, 500.0))
g.settings["dsd_gate"] = True
check("gate on, squelch open: audio passes", g._dsd_gate_pass(True, 1000.0))
check("... and for 1.5 s after it closes (call endings)", g._dsd_gate_pass(False, 1001.0) and g._dsd_gate_pass(False, 1001.4))
check("... then the decoder gets silence", not g._dsd_gate_pass(False, 1001.6) and not g._dsd_gate_pass(False, 1100.0))
check("... until the squelch opens again", g._dsd_gate_pass(True, 1101.0) and g._dsd_gate_pass(False, 1102.0))
g2 = mgr(); g2.settings["dsd_gate"] = True
check("gate on with no signal since start: silence", not g2._dsd_gate_pass(False, 5.0))

# 12 Dec: 167.925 MHz (DMR) had been remembered as NXDN after a false lock - every later call there was decoded with
# the wrong system (garbled voice). The wrong frame type scrapes some clean frames through, but most fail their checks.
GOOD_NX = "18:11:15 Sync: NXDN96  RDCH V1+F2  RAN 07 PF X/4"
BAD_NX = "18:11:15 Sync: NXDN96  RTCH Data           UDCH (CRC ERR)"
w = mgr(); w.dsd_flags = ["-fn"]; w.dsd_bad = D.deque(maxlen=240)
for _ in range(3):
    for _ in range(2): w._dsd_filter(GOOD_NX)
    w._dsd_filter(BAD_NX)                       # 6 clean, 3 failed: 67 % clean
check("wrong frame type (a third of the frames fail): not held as a lock", not w._dsd_holding())
check("... and it earns no stay between calls", not getattr(w, "dsd_keep_t", 0.0))
check("... and not remembered for the frequency", not w.dsd_saved and "167925" not in (w.settings.get("dsd_memory") or {}), w.settings)
for _ in range(10): w._dsd_filter(BAD_NX)
for _ in range(20): w._dsd_filter(GOOD_NX)      # 26 clean, 13 failed - the share measured on air
check("... however many clean frames pile up beside the failures", not w._dsd_holding() and not w.dsd_saved)
ok_ = mgr(); ok_.dsd_flags = ["-ft"]; ok_.dsd_bad = D.deque(maxlen=240)
ok_._dsd_filter("18:11:10 Sync: +DMR  [slot1]  slot2  | CACH/Burst FEC ERR")       # one bad frame at the start of a call
for _ in range(24): ok_._dsd_filter("18:12:52 Sync: +DMR   slot1  [slot2] | Color Code=01 | VLC")
check("a real lock with the odd failed frame is held, kept between calls and remembered", ok_._dsd_holding() and ok_.dsd_saved and ok_.dsd_keep_t > 0
      and ok_.settings["dsd_memory"] == {"167925": ["-ft"]}, ok_.settings)
air = mgr(); air.dsd_flags = ["-ft"]; air.dsd_bad = D.deque(maxlen=400)
for i in range(87): air._dsd_filter("18:11:10 Sync: +DMR  [slot1]  slot2  | CACH/Burst FEC ERR" if i % 17 == 3 else "18:12:52 Sync: +DMR   slot1  [slot2] | Color Code=01 | IDLE")
check("the real burst measured on air (82 clean, 5 failed) is kept and remembered", air.dsd_saved and air.dsd_keep_t > 0 and air._dsd_holding())
old = mgr(); old.dsd_bad = D.deque(maxlen=240)             # a manager made before the change has no failure list at all
del old.dsd_bad
for _ in range(20): old._dsd_filter("18:12:52 Sync: +DMR   slot1  [slot2] | Color Code=01 | VLC")
check("no failure list (older object): behaves as before", old._dsd_holding() and old.dsd_saved)

# what was remembered before the check existed is forgotten once
said = []
v = mgr(); v.log = said.append; v.settings["dsd_memory"] = {"167925": ["-fn"], "168000": ["-fi"]}
check("old memory (no revision): nothing is recalled", v._dsd_recall() is None and v.settings["dsd_memory"] == {}
      and v.settings["dsd_memory_rev"] == D.DecoderManager.DSD_MEMORY_REV and len(said) == 1, (v.settings, said))
v.dsd_flags = ["-ft"]; v._dsd_remember()
check("... and what is learned afterwards is kept", v._dsd_recall() == 0 and len(said) == 2)
v2 = mgr(); v2.log = said.append; v2.settings = v.settings
check("... across restarts (not forgotten twice)", v2._dsd_recall() == 0)

# a quiet spell on a frequency whose system is known: Auto stays on that system (it rotated to NXDN between DMR calls)
q = cyc(); q.settings["dsd_memory"] = {"167925": ["-ft"]}; q.settings["dsd_memory_rev"] = D.DecoderManager.DSD_MEMORY_REV
q.dsd_try = 0; q.dsd_t0 = time.time() - 300; q.dsd_keep_t = time.time() - 600
run_cycle(q)
check("quiet on a frequency with a known system: Auto waits on it, no rotating", not q.launched, q.launched)
q2 = cyc(); q2.settings["dsd_memory"] = {"167925": ["-ft"]}; q2.settings["dsd_memory_rev"] = D.DecoderManager.DSD_MEMORY_REV
q2.dsd_try = 1; q2.dsd_t0 = time.time() - 300
run_cycle(q2)
check("... but if it is on some other system it still moves on", len(q2.launched) >= 1, q2.launched)
q3 = cyc(); q3.dsd_t0 = time.time() - 300
run_cycle(q3)
check("an unknown frequency still tries the frame types in turn", len(q3.launched) >= 1, q3.launched)

print("ALL PASS" if not fails else "FAILED: " + "; ".join(fails))
sys.exit(1 if fails else 0)
