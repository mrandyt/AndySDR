"""WEFAX levels itself to where black and white really are (DWD +/-425 Hz, a dial a little off)."""
import os
import sys
import tempfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import numpy as np  # noqa: E402
from andysdr.wefax import WefaxDecoder, FS  # noqa: E402

fails = []


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)


def fax_audio(offset, shift, secs=12):
    n = int(secs * FS)
    t = np.arange(n) / FS
    # a chart: black and white bars, changing 8 times a line
    level = np.where((np.floor(t * 16) % 2) == 0, -1.0, 1.0)
    f = 1900 + offset + shift * level
    return np.sin(2 * np.pi * np.cumsum(f) / FS).astype(np.float32)


said = []
for offset, shift in ((0, 400), (120, 425), (-90, 400)):
    d = WefaxDecoder(tempfile.mkdtemp(), on_event=lambda k, m: said.append(m))
    a = fax_audio(offset, shift)
    for i in range(0, len(a), 4800):
        d.process(a[i:i + 4800])
    centre = (d.black + d.white) / 2
    check(f"offset {offset:+d} Hz, shift {shift}: black/white found", abs(centre - offset) < 40 and abs((d.white - d.black) / 2 - shift) < 60)
    rows = np.array(d.lines[-5:]) if d.lines else np.zeros((1, 1))
    check(f"offset {offset:+d} Hz: full contrast in the picture", rows.min() < 0.1 and rows.max() > 0.9)
print(said)
check("an off-tune dial is reported with the way to move", any("kHz down" in m for m in said) and any("kHz up" in m for m in said))
print("FAILED: " + ", ".join(fails) if fails else "ALL PASS")
sys.exit(1 if fails else 0)
