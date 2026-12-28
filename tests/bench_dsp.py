"""How long the radio maths takes (not a pass / fail test). python tests/bench_dsp.py"""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
t0 = time.perf_counter()
import numpy as np  # noqa: E402
import scipy.signal  # noqa: E402,F401
print(f"loading numpy + scipy  {1000 * (time.perf_counter() - t0):8.0f} ms")
from andysdr import dsp  # noqa: E402

rng = np.random.default_rng(1)


def bench(name, fn, n=60):
    for _ in range(5):
        fn()
    best = []
    c0 = time.process_time()
    for _ in range(n):
        t = time.perf_counter()
        fn()
        best.append(time.perf_counter() - t)
    print(f"{name:22} {1000 * sorted(best)[n // 2]:8.2f} ms each, processor {1000 * (time.process_time() - c0) / n:8.2f} ms")


for fs in (960000, 2400000, 6000000):
    x = (rng.standard_normal(fs // 10) + 1j * rng.standard_normal(fs // 10)).astype(np.complex64) * 0.1
    for mode in ("NFM", "WFM") if fs == 2400000 else ("NFM",):
        r = dsp.Receiver(fs)
        r.set_mode(mode)
        r.squelch_db = -119
        bench(f"receiver {fs / 1e6:g}M {mode}", lambda: r.process(x, 250000))
x = (rng.standard_normal(120000) + 1j * rng.standard_normal(120000)).astype(np.complex64)
f, s = dsp.DisplaySpectrum(), dsp.Spectrum(4096)
bench("fine waterfall row", lambda: f.process(x))
bench("spectrum row", lambda: s.process(x))
k = np.hanning(401)
bench("convolve", lambda: np.convolve(x.real[:48000], k, "same"))
