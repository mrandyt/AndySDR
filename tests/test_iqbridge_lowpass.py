"""IqBridge extra channel filter (L-band receiver width, 19 Dec): off by default, passes the wanted signal, cuts the rest, and the carrier finder's tap still sees everything."""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from andysdr.iqbridge import IqBridge

fails = []


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)


FS, OUT = 960000, 240000
t = np.arange(FS // 5) / FS


def tone(f, a=1.0):
    return (a * np.exp(2j * np.pi * f * t)).astype(np.complex64)


def power_at(b, f, offset=0.0, blocks=3):
    """Mean power of the 8-bit output when a tone of f Hz (seen `offset` from DC) is fed, after settling."""
    p = []
    for i in range(blocks):
        raw = b.convert(tone(f) * 0.5, FS, offset)
        v = np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 127.5
        z = v[0::2] + 1j * v[1::2]
        p.append(np.mean(np.abs(z[2000:]) ** 2))
    return p[-1]


b0 = IqBridge(out_rate=OUT)
b0.agc_target = None
p_off_near, p_off_far = power_at(b0, 1000), power_at(b0, 30000)
check("no filter by default", b0.lp_hz == 0 and p_off_far > 0.5 * p_off_near)

b = IqBridge(out_rate=OUT)
b.set_lowpass(10000)                                   # 10 kHz total = +-5 kHz
b.agc_target = None
near, far = power_at(b, 1000), power_at(b, 30000)
check("wanted signal passes (1 kHz from the carrier)", near > 0.7 * p_off_near)
check("a signal 30 kHz away is cut by at least 30 dB", far < near * 1e-3)

b.set_lowpass(0)
check("filter switches off again", b.lp_hz == 0 and power_at(b, 30000) > 0.5 * p_off_near)

b2 = IqBridge(out_rate=OUT)
b2.set_lowpass(5000)
b2.agc_target = None
seen = []
b2.tap = lambda iq: seen.append(np.mean(np.abs(iq) ** 2))
power_at(b2, 30000, blocks=2)
check("the carrier finder's tap still sees the unfiltered stream", seen and seen[-1] > 0.1)

print("ALL OK" if not fails else "FAILED")
sys.exit(1 if fails else 0)
