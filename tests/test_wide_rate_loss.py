"""27 Dec 2026: STD-C on the RSP2 locked at 2.4 MS/s but not at 4.8 or 6.  The IQ bridge was too slow at the wide rates, the driver
queue (400 packets, whatever the rate) overflowed and the loss was never counted."""
import ctypes as C
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np
from andysdr import sdrplay as sp
from andysdr.iqbridge import FastDown, IqBridge

OUT = 240000

# 1. the wanted tone comes through at full level and unbroken across blocks; anything that would fold onto it does not
for fs in (2400000, 4800000, 6000000, 7200000, 9600000, 10000000):
    n = int(fs * 0.05)
    t = np.arange(4 * n) / fs

    def through(f):
        d = FastDown(fs, OUT)
        x = np.exp(2j * np.pi * f * t).astype(np.complex64)
        return np.concatenate([d.process(x[i:i + n]) for i in range(0, len(x), n)])

    y = through(3000.0)
    assert len(y) == 4 * OUT // 20, (fs, len(y))
    y = y[2000:]
    step = np.angle(y[1:] * np.conj(y[:-1]))
    assert abs(np.abs(y).mean() - 1) < 0.01 and np.abs(y).std() < 0.01, fs
    assert np.abs(step - 2 * np.pi * 3000 / OUT).max() < 0.005, (fs, "phase jump between blocks")
    for k in (1, 2, 3):
        alias = np.abs(through(k * OUT + 3000.0)[2000:]).max()
        assert alias < 10 ** (-60 / 20), (fs, k, alias)
print("ok: slice cut out cleanly at every RSP rate, no jumps between blocks, no fold-over")

# 2. an odd block length loses nothing
d = FastDown(6000000, OUT)
assert sum(len(d.process(np.zeros(m, np.complex64))) for m in (1003, 77, 298920)) == 300000 // 25
print("ok: uneven blocks are carried over")

# 3. well inside real time at 6 MS/s (was about 36 of the 50 ms)
b = IqBridge(out_rate=OUT, agc_target=20.0)
x = np.zeros(300000, np.complex64)
best = 1e9
for _ in range(12):
    t0 = time.perf_counter()
    b.convert(x, 6000000, -1500000)
    best = min(best, time.perf_counter() - t0)
print(f"   bridge: {best * 1000:.1f} ms for a 50 ms block")
assert best < 0.025

# 4. the queue is measured in time, and a loss is counted
N = 1344
ip = C.cast((C.c_short * N)(*([100] * N)), C.POINTER(C.c_short))


def par(first):
    p = sp.StreamCbParamsT()
    p.firstSampleNum = first & 0xFFFFFFFF
    return C.pointer(p)


for fs in (2400000, 6000000):
    d = sp.SdrplayDevice("S", 2, "RSP2")
    d.sample_rate, d._alive = fs, True
    k = int(fs * 0.4 / N)
    for i in range(k):
        d._stream(ip, ip, par(i * N), N, 0, None)
    assert d.lost_full == 0 and d.lost_gap == 0, fs
    for i in range(k, k + int(fs * 0.3 / N)):
        d._stream(ip, ip, par(i * N), N, 0, None)
    assert abs(d.lost_full / fs - 0.2) < 0.01, (fs, d.lost_full / fs)
    d.read(int(fs * 0.4))                                      # room again
    lost = d.lost_full
    d._stream(ip, ip, par((k + int(fs * 0.3 / N)) * N), N, 0, None)
    assert d.lost_full == lost and d.lost_gap == 0
print("ok: 0.4 s waits safely at any rate, more is counted as lost")

d = sp.SdrplayDevice("S", 2, "RSP2")
d._alive = True
first = 0xFFFFFFFF - N + 1                                      # the driver's 32-bit counter wraps
d._stream(ip, ip, par(first), N, 0, None)
d._stream(ip, ip, par(first + N), N, 0, None)
assert d.lost_gap == 0
d._stream(ip, ip, par(first + 3 * N), N, 0, None)
assert d.lost_gap == N
d._stream(ip, ip, par(5), N, 1, None)                           # a reset is not a loss
assert d.lost_gap == N
print("ok: gaps in the driver's numbering are counted, a wrap or a reset is not")

# 5. the engine reports it
from andysdr.engine import Radio
said = []


class R:
    _emit = staticmethod(lambda k, v: said.append(v["text"]))


r = R()
d.lost_full, d.lost_gap = 0, 0
Radio._loss_tick(r, d, 1000.0)
assert not said
d.lost_full = 480000
Radio._loss_tick(r, d, 1010.0)
Radio._loss_tick(r, d, 1020.0)
assert len(said) == 1 and "losing samples" in said[0]
print("ALL OK")
