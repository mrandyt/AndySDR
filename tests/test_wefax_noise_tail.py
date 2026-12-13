"""13 Dec: a fax chart whose stop tone was missed had the rest of the capture (noise) glued on below it."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np
from andysdr.wefax import noise_tail
rng = np.random.default_rng(3)
chart = np.full((900, 1200), 235, np.uint8)
for r in range(0, 900, 37):
    chart[r:r + 2, :] = 20                                # isobars / grid lines
chart[:, ::150] = 30
noise = rng.integers(40, 200, (700, 1200)).astype(np.uint8)
img = np.vstack([chart, noise])
cut = noise_tail(img)
assert abs((len(img) - cut) - 900) <= 15, cut           # trimmed at the end of the chart
assert noise_tail(chart) == 0, "a clean chart is not cut"
assert noise_tail(np.vstack([chart, noise[:20]])) == 0, "a few noisy lines are left alone"
print("wefax noise tail ok", cut)
