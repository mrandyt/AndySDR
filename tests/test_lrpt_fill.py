"""14 Dec 2026: single lost LRPT strips (8 black lines) are filled from the lines either side; wide gaps, map outlines
and the picture itself are left alone."""
import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np
from PIL import Image
from andysdr import imgcheck


def _pic(h=400, w=300):
    rng = np.random.default_rng(1)
    base = np.linspace(40, 200, h)[:, None, None] + rng.normal(0, 10, (h, w, 3))
    return np.clip(base, 3, 255).astype(np.uint8)


def test_fill():
    a = _pic()
    orig = a.copy()
    a[100:108] = 0                      # one strip
    a[200:216] = 0                      # two strips
    a[300:364] = 0                      # wide gap: left black
    a[104, 50:60] = (255, 255, 0)       # a map outline crossing the first gap
    p = os.path.join(tempfile.mkdtemp(), "MSU-MR-1.png")
    Image.fromarray(a).save(p)
    n = imgcheck.fill_dropouts(p)
    b = np.asarray(Image.open(p))
    assert n == 24, n
    assert (b[100:108].max(axis=2) > 2).all() and (b[200:216].max(axis=2) > 2).all()
    assert (b[300:364] == 0).all()                                   # the wide gap stays black
    assert (b[104, 50:60] == (255, 255, 0)).all()                    # the outline is kept
    assert (b[:100] == orig[:100]).all() and (b[108:200] == orig[108:200]).all()   # real picture untouched
    # a filled line lies between its neighbours
    assert abs(int(b[103, 0, 0]) - (int(b[99, 0, 0]) + int(b[108, 0, 0])) / 2) < 25
    assert imgcheck.fill_dropouts(p) == 0                            # nothing left to do the second time


def test_folder_skips_projections():
    d = tempfile.mkdtemp()
    a = _pic(); a[100:108] = 0
    Image.fromarray(a).save(os.path.join(d, "msu_mr_rgb_MCIR.png"))
    Image.fromarray(a).save(os.path.join(d, "msu_mr_rgb_MCIR_projected.png"))
    r = imgcheck.fill_folder(d)
    assert r == {"files": 1, "lines": 8}, r
    assert (np.asarray(Image.open(os.path.join(d, "msu_mr_rgb_MCIR_projected.png")))[100:108] == 0).all()


if __name__ == "__main__":
    test_fill(); test_folder_skips_projections(); print("ok")
