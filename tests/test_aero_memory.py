"""An L-band channel is stored with the speed it locked at, and comes back at that speed (1 Jan 2027)."""
import os, sys, tempfile, types
TMP = tempfile.mkdtemp(); os.environ.update(APPDATA=TMP, HOME=TMP)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from andysdr.engine import Radio
from andysdr.memory import MemoryBank as Memory
fails = 0
def check(n, ok, extra=""):
    global fails; print(("PASS " if ok else "FAIL ") + n, "" if ok else extra); fails += 0 if ok else 1
class D:
    def __init__(self): self.active, self.sub, self.aero, self.starts = "aero", "auto", types.SimpleNamespace(mode="p1200", stats={"lock": True}), []
    def start(self, d, sub="auto"): self.active, self.sub = d, sub; self.starts.append((d, sub)); return True
class R:
    store, recall, _go_channel, _aero_rate = Radio.store, Radio.recall, Radio._go_channel, Radio._aero_rate
    def __init__(self):
        self.memory, self.decoders, self.freq, self.mode, self.s, self.scan = Memory(), D(), 1545126630, "DIG25", {}, {"state": "manual"}
    def call(self, f): f()
    def _emit(self, *a): pass
    def _push_state(self, x): pass
    def _stop_scan(self): pass
    def _tune(self, f, mode=None): self.freq, self.mode = f, mode or self.mode
r = R(); ch = lambda b, c: r.memory.all()["banks"][str(b)]["channels"][str(c)]
r.store(5, 0); c = ch(5, 0)
check("AUTO found 1200: stored as AERO 1200", (c["sub"], c["name"], c["decoder"], c["freq"], c["mode"]) == ("p1200", "AERO 1200", "aero", 1545126630, "DIG25") and "1200" in c["tag"], c)
r.decoders.aero.stats["lock"] = False; r.store(5, 1); check("AUTO not locked: no speed is made up", "sub" not in ch(5, 1), ch(5, 1))
r.decoders.sub = r.decoders.aero.mode = "stdc"; r.freq = 1537101785; r.store(5, 2, name="Ships"); check("STD-C, with your own name", (ch(5, 2)["sub"], ch(5, 2)["name"]) == ("stdc", "Ships"), ch(5, 2))
r.decoders.starts.clear(); r.recall(5, 0); check("recalled from STD-C: AERO at 1200, not AUTO", r.decoders.starts == [("aero", "p1200")] and r.freq == 1545126630, r.decoders.starts)
r.recall(5, 0); check("already running at that speed: left alone", len(r.decoders.starts) == 1)
r.recall(5, 1); check("a channel without a speed does not disturb a running decoder", len(r.decoders.starts) == 1)
r.decoders.active = ""; r.recall(5, 1); check("... and starts with AUTO", r.decoders.starts[-1] == ("aero", "auto"))
r.memory.update(5, 0, {"decoder": "dsd"}); check("another decoder picked in the list: the speed goes", "sub" not in ch(5, 0))
r.decoders.active = "dsd"; r.decoders.sub = "dmr"; r.freq = 434300000; r.store(5, 3); check("other decoders are stored as before", (ch(5, 3)["name"], ch(5, 3)["tag"], "sub" in ch(5, 3)) == ("", "", False), ch(5, 3))
print("ALL PASS" if not fails else f"{fails} FAILED"); sys.exit(1 if fails else 0)
