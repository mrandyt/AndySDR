"""The same gain sent again must not retune the discone (the UI loop that froze the waterfall in 2.0.5)."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from andysdr import rx3

class Sett(dict):
    def save(self): self.saved = getattr(self, "saved", 0) + 1

class Radio:
    def __init__(self): self.s = Sett()
    def _emit(self, *a, **k): pass

x = rx3.Rx3(Radio())
x._push = lambda: None
x.manual_set(gain=30); assert x._retune and x.m_gain == 30
x._retune = False
for _ in range(50):
    x.manual_set(gain=30)
assert not x._retune, "repeating the same gain retuned the dongle"
x.manual_set(gain=31); assert x._retune
class Dev:
    gain = None
    def set_gain(self, g): self.gain = g
x.manual = False; x.dev = Dev(); x._retune = False
x.set_live_gain(18)                                     # a job (e.g. ADS-B): the knob sets the job gain, live
assert x.s["rx3_gain"] == 18 and x.dev.gain == 18 and not x._retune
assert x.status()["gain"] == 18, "the knob would snap back to the old gain"
x.manual = True; x.set_live_gain(22); assert x.m_gain == 22
js = open(os.path.join(os.path.dirname(__file__), "..", "andysdr", "web", "app.js"), encoding="utf-8").read()
fn = js[js.index("function rxGainKnob()"):js.index("function renderRxLights()")]
import re; assert not re.search(r"k\.set\([^)]*, true\)", fn), "rxGainKnob must only show the gain, not send it"
assert "k.dragging" in fn and "userT" in fn, "the knob must not be reset while you are turning it"
print("ok")
