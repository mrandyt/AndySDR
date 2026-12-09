"""A chart is lined up from its phasing lines even when the start tone flickers or is missed altogether.
Northwood, 9 Dec 2026: one unrecognised start-tone line ended the phasing before it began and the chart came out
shifted sideways by 16 % of its width."""
import os, sys, tempfile
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from andysdr import wefax as W

fails = []
def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok: fails.append(name)

def make():
    ev = []
    d = W.WefaxDecoder(tempfile.mkdtemp(), on_event=lambda k, v: ev.append((k, v)))
    return d, ev

rng = np.random.default_rng(1)
d0, _ = make(); L = int(d0.line_samples); t = np.arange(L) / W.FS
start = (0.5 + 0.5 * np.sin(2 * np.pi * 300 * t)).astype(np.float32)        # start tone
junk = rng.random(L).astype(np.float32)                                               # a start line lost in noise
AT = 0.16                                                                             # where the line really starts
def phasing():
    r = np.zeros(L, np.float32); r[int(AT * L):int((AT + 0.05) * L)] = 1; return r
def picture():
    r = np.full(L, 0.8, np.float32); r[int(AT * L):int(AT * L) + 80] = 0             # the chart's left border
    r += rng.normal(0, 0.02, L).astype(np.float32); return r
def border_col(d):
    m = np.mean(np.array(d.lines[-30:]), axis=0); return int(np.argmin(m))

# 1. the start tone flickers: tone, noise, tone, noise ... then phasing, then the chart
d, ev = make()
for i in range(10): d._line(start if i % 2 == 0 else junk)
for _ in range(40): d._line(phasing())
for _ in range(60): d._line(picture())
said = [v for k, v in ev if k == "wefax"]
check("flickering start tone: still aligned", any("Aligned picture" in s for s in said))
check("flickering start tone: border at the left edge", border_col(d) < 0.01 * d.width)
check("flickering start tone: one chart, not several", sum("Start tone" in s for s in said) == 1)

# 2. no start tone heard at all (the capture began after it)
d, ev = make()
for _ in range(6): d._line(picture())
for _ in range(30): d._line(phasing())
for _ in range(60): d._line(picture())
said = [v for k, v in ev if k == "wefax"]
check("no start tone: aligned from the phasing lines alone", any("no start tone" in s for s in said) and any("Aligned picture" in s for s in said))
check("no start tone: border at the left edge", border_col(d) < 0.01 * d.width)

# 3. a couple of phasing look-alikes inside a chart do not restart it
d, ev = make()
for _ in range(20): d._line(picture())
for _ in range(3): d._line(phasing())
for _ in range(20): d._line(picture())
check("3 look-alike lines mid-chart are kept as picture", len(d.lines) == 43 and not any("new chart" in v for k, v in ev if k == "wefax"))

# 4. a start tone with no phasing at all gives up after 20 s and draws the picture anyway
d, ev = make()
d._line(start)
for _ in range(120): d._line(picture())
check("no phasing after a start tone: the picture is still drawn", len(d.lines) == 120 - W.PHASING_WAIT)

print("ALL OK" if not fails else "FAILED"); sys.exit(1 if fails else 0)
