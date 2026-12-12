"""Discone search: one FFT finds every live channel in a window (was one channel per 0.3 s)."""
import sys
sys.path.insert(0, ".")
import numpy as np
from andysdr.rx3 import scan_window_hits, FS


def test_finds_signals():
    rng = np.random.default_rng(1)
    n = FS // 10
    t = np.arange(n) / FS
    centre = 168_000_000
    x = (rng.normal(size=n) + 1j * rng.normal(size=n)).astype(np.complex64) * 0.01
    for f, a in ((168_150_000, 0.05), (167_812_500, 0.02)):           # two carriers ~14 dB and ~6 dB... and 20 dB up
        x += (a * np.exp(2j * np.pi * (f - centre) * t)).astype(np.complex64)
    chans = [int(c) for c in np.arange(167_600_000, 168_400_001, 12_500) if abs(c - centre) > 15000]
    hits, floor = scan_window_hits(x, FS, centre, chans)
    fs_ = [h[0] for h in hits]
    assert fs_[0] == 168_150_000, hits
    assert 167_812_500 in fs_, hits
    assert all(f in (168_150_000, 167_812_500) for f in fs_), hits    # nothing else trips it


def test_quiet():
    rng = np.random.default_rng(2)
    n = FS // 10
    x = (rng.normal(size=n) + 1j * rng.normal(size=n)).astype(np.complex64)
    chans = list(range(167_600_000, 168_400_001, 12_500))
    hits, _ = scan_window_hits(x, FS, 168_000_000, chans)
    assert hits == [], hits


if __name__ == "__main__":
    test_finds_signals(); test_quiet(); print("ok")


def test_loop_parks_and_moves():
    from andysdr.rx3 import Rx3

    class S(dict):
        def save(self):
            pass

    class D:
        def __init__(self): self.c = []
        def set_center(self, c): self.c.append(c)

    r = Rx3.__new__(Rx3)
    r.s = S(rx3_scan_lo=162e6, rx3_scan_hi=174e6, rx3_scan_step=12500.0, rx3_scan_mode="NFM")
    r.cfg = lambda: {"scan_lo": 162e6, "scan_hi": 174e6, "scan_step": 12500.0, "scan_mode": "NFM", "scan_sq": -35.0}
    r.dev, r._push, r._log = D(), (lambda: None), (lambda *a: None)
    r.scan_centres = [int(f) for f in np.arange(162e6, 174e6 + 1, 12500)]
    half = FS * 0.42
    r.scan_windows = [float(c) for c in np.arange(162e6 + half - 25000, 174e6 + half, 2 * half - 50000)]
    r.scan_wi = r.scan_pass = 0
    r.scan_parked, r.scan_hits = False, []
    r._win_tune()
    assert len(r.scan_windows) <= 17                       # 12 MHz in ~16 windows (was 961 channel steps)
    rng = np.random.default_rng(3)
    n = FS // 10
    noise = lambda: (rng.normal(size=n) + 1j * rng.normal(size=n)).astype(np.complex64) * 0.01
    r._scan_window(noise(), 0.0)
    assert not r.scan_parked and r.scan_wi == 1
    t = np.arange(n) / FS
    f = r.scan_centres[min(range(len(r.scan_centres)), key=lambda i: abs(r.scan_centres[i] - (r.center + 200000)))]
    x = noise() + (0.05 * np.exp(2j * np.pi * (f - r.center) * t)).astype(np.complex64)
    r._scan_window(x, 1.0)
    assert r.scan_parked and r.scan_freq == f, (r.scan_freq, f)


if __name__ == "__main__":
    test_loop_parks_and_moves(); print("ok loop")
