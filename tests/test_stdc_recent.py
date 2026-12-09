"""L-band messages are kept on the radio PC so every screen that connects gets the same list."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from andysdr import decoders as D
fails = []
def check(n, ok):
    print(("PASS " if ok else "FAIL ") + n)
    if not ok: fails.append(n)
d = D.DecoderManager.__new__(D.DecoderManager)
out = []; d.emit = lambda k, v: out.append((k, v)); d.log = lambda *a, **k: None
d.freq_fn = lambda: 1537100000; d.active = "stdc"
for i in range(1005):
    d._stdc_msg({"text": f"msg {i}", "les": "Burum", "net": "safety", "service": "SafetyNET"})
check("kept for late screens", len(d.stdc_recent) == 1000)
check("oldest dropped first", d.stdc_recent[0]["text"] == "msg 5" and d.stdc_recent[-1]["text"] == "msg 1004")
r = d.stdc_recent[-1]
check("each has its time, frequency and network", r["t"] > 0 and r["freq"] == 1537100000 and r["net"] == "safety")
check("live screens still get each one", out[-1][0] == "stdc" and out[-1][1] is r)
print("ALL OK" if not fails else "FAILED"); sys.exit(1 if fails else 0)
