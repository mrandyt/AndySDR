"""AERO on the main radio: centred at most once, never dragged from carrier to carrier (1 Jan 2027)."""
import os, sys, tempfile
os.environ["APPDATA"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from andysdr.engine import Radio
fails = 0
def check(n, ok, extra=""):
    global fails; print(("PASS " if ok else "FAIL ") + n, "" if ok else extra); fails += 0 if ok else 1
class A:
    def __init__(self, mode): self.stats, self.m, self.mode = {"lock": False}, None, mode
    def measurement(self): return self.m
class D:
    active = "aero"
    def __init__(self, mode): self.aero = A(mode)
class W:
    def __init__(self): self.rec = []
    def record(self, k, f, o): self.rec.append(o)
class R:
    _warmup_tick, _do_aero_centre, _aero_settle = Radio._warmup_tick, Radio._do_aero_centre, Radio._aero_settle
    AERO_AGREE_HZ, AERO_APART_S = Radio.AERO_AGREE_HZ, Radio.AERO_APART_S
    def __init__(self, mode, f): self.decoders, self.dev, self.freq, self.warmup, self.moves = D(mode), type("X", (), {"key": "rsp2"})(), f, W(), []
    def call(self, fn): fn()
    def _tune(self, f, *a, **k): self.moves.append(f - self.freq); self.freq = f
    def _stop_scan(self): pass
    def _push_state(self, x): pass
def run(r, carrier, t0=1000, n=240):
    """carrier(t) = where the strongest carrier is read, in Hz, or None."""
    for t in range(t0, t0 + n):
        c = carrier(t); r.decoders.aero.m = None if c is None else (c - r.freq, 24.0); r._warmup_tick(t)
F = 1545218200
hop = [-467, -1522, -2522, -2697, -237, -1002, -1585, -469, -1694]           # where it was dragged to on 1 Jan
r = R("p600", F); run(r, lambda t: F + hop[(t // 3) % 9])
check("a reading that hops about: the frequency stays yours", r.freq == F and not r.moves, r.moves)
check("... and teaches nothing about the crystal", not r.warmup.rec)
r = R("p600", F); run(r, lambda t: F + 1800)
check("a steady carrier 1.8 kHz away: moved onto it once", r.moves == [1800], r.moves)
run(r, lambda t: F - 400, t0=2000); check("then a neighbour shows up: not followed", r.moves == [1800], r.moves)
r.freq = 1545126600; run(r, lambda t: 1545126600 + 700, t0=3000)
check("you choose another channel: it may settle there, once", r.moves == [1800, 700], r.moves)
r = R("p600", F); run(r, lambda t: F + 6000); check("a carrier 6 kHz away is another channel", not r.moves, r.moves)
r = R("p600", F); r.decoders.aero.stats["lock"] = True; run(r, lambda t: F + 900); check("locked: not touched", not r.moves)
r = R("stdc", 1537100000); run(r, lambda t: 1537100000 + 1800 + (t - 1000) * 3)
check("STD-C still follows a drift", len(r.moves) >= 3 and abs(r.freq - (1537101800 + 720)) < 250, r.moves)
print("ALL PASS" if not fails else f"{fails} FAILED"); sys.exit(1 if fails else 0)
