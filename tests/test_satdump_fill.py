"""14 Dec 2026: SatDump's own Fill Missing Data mended the 14:47 pass far better than AndySDR's filler (black, grey
and single-colour stripes). AndySDR keeps only the filled set, under the usual MSU-MR name, and reports the fill
figure from before the mend."""
import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np
from PIL import Image
from andysdr import decoders


def _pic(path, gaps):
    a = np.clip(np.random.default_rng(2).normal(120, 20, (400, 300, 3)), 3, 255).astype(np.uint8)
    for g in gaps:
        a[g:g + 8] = 0
    os.makedirs(os.path.dirname(path), exist_ok=True)
    Image.fromarray(a).save(path)


def test_filled_set_replaces_plain():
    out = tempfile.mkdtemp()
    for name in ("MSU-MR-1.png", "msu_mr_rgb_MCIR.png"):
        _pic(os.path.join(out, "MSU-MR", name), gaps=range(40, 400, 40))          # 72 black lines of 400
        _pic(os.path.join(out, "MSU-MR (Filled)", name), gaps=())
    before = decoders.use_satdump_filled(out)
    assert before is not None and before["pct"] < 85, before                       # the honest, unmended figure
    assert not os.path.exists(os.path.join(out, "MSU-MR (Filled)"))
    a = np.asarray(Image.open(os.path.join(out, "MSU-MR", "MSU-MR-1.png")))
    assert ((a <= 2).all(axis=2).mean(axis=1) >= 0.9).sum() == 0                   # the mended picture is the one kept


def test_no_filled_set_leaves_things_alone():
    out = tempfile.mkdtemp()
    _pic(os.path.join(out, "MSU-MR", "MSU-MR-1.png"), gaps=(40,))
    assert decoders.use_satdump_filled(out) is None
    assert os.path.exists(os.path.join(out, "MSU-MR", "MSU-MR-1.png"))


if __name__ == "__main__":
    test_filled_set_replaces_plain(); test_no_filled_set_leaves_things_alone(); print("ok")
