"""Second receiver: a frozen tuner (gain makes no difference) is caught at the start of a pass."""
import numpy as np

from andysdr import satrx


class Fake:
    def __init__(self, frozen):
        self.frozen, self.g, self.gain, self.center, self.opens = frozen, 0.0, 39.0, 138e6, 0

    def gain_range(self):
        return 0.0, 49.6

    def set_gain(self, g):
        self.g = float(g)

    def read(self, n):
        amp = 0.02 if self.frozen else 0.002 * 10 ** (self.g / 40)
        rng = np.random.default_rng(1)
        return (rng.normal(0, amp, n) + 1j * rng.normal(0, amp, n)).astype(np.complex64)

    def close(self):
        pass

    def open(self):
        self.opens += 1

    def set_sample_rate(self, fs):
        pass

    def set_center(self, f):
        pass


def test_frozen():
    rx = satrx.SatRx.__new__(satrx.SatRx)
    ok = Fake(False)
    assert rx._gain_alive(ok) and ok.g == 39.0 and ok.opens == 0
    bad = Fake(True)
    assert not rx._gain_alive(bad) and bad.opens == 1 and bad.g == 39.0


if __name__ == "__main__":
    test_frozen()
    print("ok")
