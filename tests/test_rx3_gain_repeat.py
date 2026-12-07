"""The same gain sent again must not retune the discone (the UI loop that froze the waterfall in 2.0.5)."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from andysdr import rx3

class Radio:
    def __init__(self): self.s = {}
    def _emit(self, *a, **k): pass

x = rx3.Rx3(Radio())
x._push = lambda: None
x.manual_set(gain=30); assert x._retune and x.m_gain == 30
x._retune = False
for _ in range(50):
    x.manual_set(gain=30)
assert not x._retune, "repeating the same gain retuned the dongle"
x.manual_set(gain=31); assert x._retune
js = open(os.path.join(os.path.dirname(__file__), "..", "andysdr", "web", "app.js"), encoding="utf-8").read()
fn = js[js.index("function rxGainKnob()"):js.index("function renderRxLights()")]
import re; assert not re.search(r"k\.set\([^)]*, true\)", fn), "rxGainKnob must only show the gain, not send it"
print("ok")
