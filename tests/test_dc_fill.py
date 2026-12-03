import numpy as np
from andysdr import dsp


def test_centre_spike_removed_real_signal_kept():
    cls = [c for c in vars(dsp).values() if isinstance(c, type) and "wsum" in getattr(c.__init__, "__code__", type("x", (), {"co_names": ()})).co_names]
    sp = cls[0](4096)
    rng = np.random.default_rng(1)
    n = 4096 * 8
    x = (rng.normal(size=n) + 1j * rng.normal(size=n)) * 0.01 + 0.5           # DC spike
    x = x + 0.05 * np.exp(2j * np.pi * 0.1 * np.arange(n))                     # a real carrier off centre
    db = sp.process(x.astype(np.complex64), alpha=1.0)
    floor = np.median(db)
    assert db[2048] - floor < 3                         # centre painted over
    assert db[2048 + int(0.1 * 4096)] - floor > 20      # the real signal is still there
