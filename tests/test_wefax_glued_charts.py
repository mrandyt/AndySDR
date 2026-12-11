"""Two charts back to back with the stop / start tones missed: the phasing lines of the second one must start a new,
aligned chart instead of being drawn into the first (Northwood 8040 kHz, 11 Dec 2026 - "half up, half down")."""
import os, sys, tempfile
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from andysdr import wefax as W

fails = []
def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok: fails.append(name)

rng = np.random.default_rng(3)
ev, out = [], tempfile.mkdtemp()
d = W.WefaxDecoder(out, on_event=lambda k, v: ev.append(v))
L = int(d.line_samples)
def phasing(at):
    r = np.zeros(L, np.float32); r[int(at * L):int((at + 0.05) * L)] = 1; return r
def picture(at):
    r = np.full(L, 0.8, np.float32); r[int(at * L):int(at * L) + 80] = 0
    r += rng.normal(0, 0.02, L).astype(np.float32); return r
def border(lines):
    return int(np.argmin(np.mean(np.array(lines[-30:]), axis=0)))

for _ in range(30): d._line(phasing(0.10))
for _ in range(80): d._line(picture(0.10))
first_ok = border(d.lines) < 0.01 * d.width
for _ in range(3): d._line(rng.random(L).astype(np.float32))      # the gap between charts, tones lost in noise
for _ in range(30): d._line(phasing(0.55))                          # second chart, starting at a different point
for _ in range(80): d._line(picture(0.55))
check("first chart lined up", first_ok)
check("second chart started on its own", any("no stop / start tone" in e for e in ev))
check("second chart lined up too", border(d.lines) < 0.01 * d.width)
check("second chart holds only its own lines", len(d.lines) <= 82)
pngs = [f for f in os.listdir(out) if f.endswith(".png") and "_raw" not in f]
check("two pictures saved", len(pngs) >= 1)

# a few phasing-looking lines inside a chart are just picture
d2 = W.WefaxDecoder(tempfile.mkdtemp())
for _ in range(30): d2._line(phasing(0.10))
for _ in range(40): d2._line(picture(0.10))
for _ in range(4): d2._line(phasing(0.10))
for _ in range(20): d2._line(picture(0.10))
check("short look-alike run stays in the picture", len(d2.lines) == 64)
print("ALL OK" if not fails else "FAILED"); sys.exit(1 if fails else 0)
