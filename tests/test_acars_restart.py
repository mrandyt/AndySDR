"""AIRCRAFT TEXT comes back after a restart (2 Jan 2027)."""
import os, sys, tempfile, time
TMP = tempfile.mkdtemp(); os.environ.update(APPDATA=TMP, HOME=TMP, XDG_CONFIG_HOME=TMP)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from andysdr.datalink import DatalinkStore
fails = 0
def check(n, ok, extra=""):
    global fails; print(("PASS " if ok else "FAIL ") + n, "" if ok else extra); fails += 0 if ok else 1
class S(dict):
    saved = 0
    def save(self): self.saved += 1
msg = lambda reg, text, bid="A": {"reg": reg, "flight": "", "label": "AA" if text else "_d", "text": text, "mode": "2", "ack": "!", "bid": bid, "down": False, "more": False, "via": "AERO", "icao": "780CB0"}
s = S(); d = DatalinkStore(s, lambda *a: None)
check("first start: empty", not d.acars)
live = d.add_acars(msg("B-2007", "LINE ONE\nLINE, TWO"), 1545126600); d.add_acars(msg("TC-LJH", "", "X"), 1545126600)
d2 = DatalinkStore(s, lambda *a: None); a = list(d2.acars)
check("both are back after a restart", len(a) == 2, a)
check("the same as when they came in", all(a[0].get(k) == live.get(k) for k in live if k not in ("ts", "label_name")), (a[0], live))
new = d2.add_acars(msg("CN-ROE", "HELLO"), 1545126600); check("new ones go on after them", new["id"] > max(x["id"] for x in a) and len(d2.acars) == 3)
p = [os.path.join(d.dir_a, f) for f in os.listdir(d.dir_a)][0]
open(p, "a").write("broken line\n,,,\n"); check("a damaged line does not matter", len(DatalinkStore(s, lambda *a: None).acars) == 3)
time.sleep(1.1); d2.clear("acars"); check("Clear list: still clear after a restart", s.saved and not DatalinkStore(s, lambda *a: None).acars)
time.sleep(1.1); d2.add_acars(msg("EI-ABC", "AFTER"), 1545126600); check("... and what came later is there", [x["reg"] for x in DatalinkStore(s, lambda *a: None).acars] == ["EI-ABC"])
print("ALL PASS" if not fails else f"{fails} FAILED"); sys.exit(1 if fails else 0)
