import numpy as np
from andysdr import wefax


def run(pulse_white, start_at):
    d = wefax.WefaxDecoder.__new__(wefax.WefaxDecoder)
    d.__init__("/tmp", on_event=lambda *a: None)
    n = int(wefax.FS * 0.5)
    t = np.arange(n) / wefax.FS
    for _ in range(3):
        d._line(0.5 + 0.5 * np.sin(2 * np.pi * 300 * t))                     # start tone
    shift = int(start_at * n)
    for _ in range(25):
        line = np.full(n, 0.0 if pulse_white else 1.0)
        line[: int(0.05 * n)] = 1.0 if pulse_white else 0.0                   # pulse at the line start
        d._line(np.roll(line, shift))
    for _ in range(30):
        line = np.full(n, 0.9)
        line[int(0.2 * n): int(0.22 * n)] = 0.0                               # a black bar 20 % across
        d._line(np.roll(line, shift))
    img = np.array(d.lines)
    return int(np.argmin(img.mean(axis=0))) / d.width


def test_alignment_both_polarities():
    for white in (True, False):
        for s in (0.0, 0.37, 0.86):
            x = run(white, s)
            assert 0.15 < x < 0.25, (white, s, x)
