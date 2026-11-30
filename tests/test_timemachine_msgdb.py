"""Time machine (recent calls), CTCSS tone finder and the message history."""
import os
import sys
import tempfile
import wave
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import numpy as np  # noqa: E402
from andysdr.timemachine import TimeMachine  # noqa: E402
from andysdr.tones import ToneFinder  # noqa: E402
from andysdr.msgdb import MsgDb  # noqa: E402

fails = []


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)


d = tempfile.mkdtemp()
tm = TimeMachine(os.path.join(d, "tm"))
block = (np.sin(np.arange(2400) / 10) * 8000).astype("<i2").tobytes()     # 50 ms at 48 kHz
t0 = 1_800_000_000.0
for i in range(40):                       # 2 s call
    tm.add(t0 + i * 0.05, block, 145500000, "NFM")
for i in range(10):                       # a 0.5 s blip after a long pause: not kept
    tm.add(t0 + 10 + i * 0.05, block, 145500000, "NFM")
tm.tick(t0 + 20)
calls = tm.calls()
check("one call kept, the short blip dropped", len(calls) == 1 and calls[0]["freq"] == 145500000 and calls[0]["mode"] == "NFM")
check("about two seconds long", 1.8 <= calls[0]["dur"] <= 2.1)
with wave.open(tm.path(calls[0]["id"])) as w:
    check("saved at 16 kHz", w.getframerate() == 16000)
open(os.path.join(tm.digital, "20261130_131500_12345_DMR_GROUP_TGT_222_SRC_2220000.wav"), "wb").write(b"\0" * (44 + 16000 * 2))
calls = tm.calls()
dg = [c for c in calls if c["kind"] == "digital"]
check("digital per-call file listed with talkgroup and caller", dg and dg[0]["to"] == "222" and dg[0]["who"] == "2220000" and dg[0]["id"].startswith("d/"))
check("no path outside the folder", tm.path("../x.wav") is None and tm.path("d/../../x.wav") is None)
tm.clear()
check("clear empties it", tm.calls() == [])

rng = np.random.default_rng(3)
tf = ToneFinder()
t = np.arange(48000 * 4) / 48000
x = 0.12 * np.sin(2 * np.pi * 94.8 * t) + 0.5 * np.convolve(rng.standard_normal(len(t)), np.ones(30) / 30, "same")
for i in range(0, len(t), 2400):
    tf.feed(x[i:i + 2400])
check("CTCSS 94.8 found under voice", tf.tone == 94.8)
tf.reset()
for i in range(0, len(t), 2400):
    tf.feed(x[i:i + 2400] - 0.12 * np.sin(2 * np.pi * 94.8 * t[i:i + 2400]))
check("no tone: none reported", tf.tone is None)

clock = [t0]
db = MsgDb(os.path.join(d, "m.db"), clock=lambda: clock[0])
db.on_event("pager", {"capcode": "1234567", "proto": "POCSAG1200", "text": "AMBULANCE TO WELLINGTON", "freq": 153350000})
db.on_event("heard", {"proto": "DMR", "src": 2356184, "call": "M7FEP", "name": "Andy", "tgt": 91, "kind": "group",
                      "tgname": "Worldwide", "first": t0, "secs": 3, "freq": 434300000})
db.on_event("heard", {"proto": "DMR", "src": 2356184, "call": "M7FEP", "name": "Andy", "tgt": 91, "kind": "group",
                      "tgname": "Worldwide", "first": t0, "secs": 9, "freq": 434300000})
db.on_event("spectrum", {"x": 1})
r = db.search("")
check("two messages: the call updated in place, other events ignored", len(r) == 2)
check("call shows the final length", any("9 s" in x["text"] for x in r if x["kind"] == "heard"))
check("search by words (any case)", [x["kind"] for x in db.search("wellington ambulance")] == ["pager"])
check("search by callsign and type", len(db.search("m7fep", "heard")) == 1 and db.search("m7fep", "pager") == [])
clock[0] += 10 * 86400
check("period limit", db.search("", days=7) == [])
print("FAILED: " + ", ".join(fails) if fails else "ALL PASS")
sys.exit(1 if fails else 0)
