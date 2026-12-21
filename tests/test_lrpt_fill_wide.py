"""21 Dec 2026: Andy asked for the black lines over the Meteor pictures to be filled in. Wide lost bands (88 and 128 lines on
the 72 deg pass) are filled with a cross-faded copy of the picture either side; part-width black patches are filled down the
column; the thin-only behaviour is unchanged unless wide_max is given; real picture and map outlines are left alone."""
import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np
from PIL import Image
from andysdr import imgcheck


def _pic(h=600, w=300):
    rng = np.random.default_rng(2)
    base = np.linspace(40, 200, h)[:, None, None] + rng.normal(0, 12, (h, w, 3))
    return np.clip(base, 5, 255).astype(np.uint8)


def _save(a):
    p = os.path.join(tempfile.mkdtemp(), "MSU-MR-1.png")
    Image.fromarray(a).save(p)
    return p


def test_wide_band_filled_only_when_asked():
    a = _pic(); a[200:288] = 0; a[400:528] = 0
    p = _save(a)
    assert imgcheck.fill_dropouts(p) == 0                                    # default: wide gaps stay black
    assert (np.asarray(Image.open(p))[200:288] == 0).all()
    n = imgcheck.fill_dropouts(p, wide_max=200)
    b = np.asarray(Image.open(p)).astype(int)
    assert n == 88 + 128, n
    assert b[200:288].max(axis=2).min() > 2 and b[400:528].max(axis=2).min() > 2    # no black left
    assert (b[:200] == a[:200]).all() and (b[288:400] == a[288:400]).all() and (b[528:] == a[528:]).all()  # real rows untouched
    assert imgcheck.fill_dropouts(p, wide_max=200) == 0                      # idempotent


def test_gap_longer_than_limit_or_at_edge_stays():
    a = _pic(); a[100:340] = 0                                               # 240 lines > 200
    p = _save(a)
    imgcheck.fill_dropouts(p, wide_max=200)
    assert (np.asarray(Image.open(p))[100:340] == 0).all()


def test_half_lost_edge_rows_and_patches():
    a = _pic(); a[300:380] = 0
    a[290:300, :120] = 0                                                     # rows above the gap, left part lost
    a[380:388, 150:] = 0                                                     # rows below, right part lost
    a[100:104, 40:100] = 0                                                   # a small part-width patch elsewhere
    a[0:6, :100] = 0                                                         # top-edge patch
    p = _save(a)
    imgcheck.fill_dropouts(p, wide_max=200)
    b = np.asarray(Image.open(p)).astype(int)
    assert (b.max(axis=2) > 2).all(), int((b.max(axis=2) <= 2).sum())        # nothing black is left anywhere


def test_dark_pixels_and_outlines_kept():
    a = _pic(); a[200:288] = 0
    a[250, 10:30] = (255, 255, 0)                                            # a map outline across the gap
    a[50, 5:8] = 0                                                           # 3 dark pixels: not a lost stretch
    p = _save(a)
    imgcheck.fill_dropouts(p, wide_max=200)
    b = np.asarray(Image.open(p))
    assert (b[250, 10:30] == (255, 255, 0)).all()
    assert (b[50, 5:8] == 0).all()


def test_folder_passes_wide():
    d = tempfile.mkdtemp()
    a = _pic(); a[200:288] = 0
    Image.fromarray(a).save(os.path.join(d, "msu_mr_rgb_MCIR.png"))
    assert imgcheck.fill_folder(d) == {"files": 0, "lines": 0}
    r = imgcheck.fill_folder(d, wide_max=imgcheck.FILL_WIDE_MAX)
    assert r == {"files": 1, "lines": 88}, r


if __name__ == "__main__":
    test_wide_band_filled_only_when_asked(); test_gap_longer_than_limit_or_at_edge_stays()
    test_half_lost_edge_rows_and_patches(); test_dark_pixels_and_outlines_kept(); test_folder_passes_wide(); print("ok")


def test_one_lost_colour_is_filled():
    """In a colour composite the blue channel can be lost where red and green are not: a yellow line, not a black one."""
    a = _pic(); a[200:280, :, 2] = 0; a[400:410, :, 0] = 0; a[400:410, :, 1] = 0   # blue lost over 80 lines; red+green over 10
    p = _save(a)
    n = imgcheck.fill_dropouts(p, wide_max=200)
    b = np.asarray(Image.open(p)).astype(int)
    assert n == 90, n
    assert b[200:280, :, 2].min() > 2 and b[400:410, :, 0].min() > 2 and b[400:410, :, 1].min() > 2
    assert (b[200:280, :, 0] == a[200:280, :, 0]).all()                                # red and green there were received: untouched
    # thin-only mode still mends the 10-line one, leaves the 80-line one
    p2 = _save(a)
    imgcheck.fill_dropouts(p2)
    c = np.asarray(Image.open(p2))
    assert (c[200:280, :, 2] == 0).all() and c[400:410, :, 0].min() > 2


def test_pure_outline_colours_kept_in_colour_picture():
    a = _pic(); a[200:288] = 0
    a[250, 10:30] = (255, 255, 0); a[251, 10:30] = (0, 255, 255)
    p = _save(a)
    imgcheck.fill_dropouts(p, wide_max=200)
    b = np.asarray(Image.open(p))
    assert (b[250, 10:30] == (255, 255, 0)).all() and (b[251, 10:30] == (0, 255, 255)).all()


if __name__ == "__main__":
    test_one_lost_colour_is_filled(); test_pure_outline_colours_kept_in_colour_picture(); print("ok2")
