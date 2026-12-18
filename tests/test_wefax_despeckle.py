import os, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import numpy as np
from andysdr import wefax, gallery

def test_despeckle_cleans_noise_keeps_lines():
    rng = np.random.default_rng(1)
    img = np.full((200, 300), 200, np.uint8)
    img[:, 145:155] = 10                               # a chart line (5 % ink)
    noisy = img.copy()
    m = rng.random(img.shape) < 0.15
    noisy[m] = rng.integers(0, 255, m.sum())
    noisy[100] = 0                                     # a streak
    out = wefax.despeckle(noisy)
    assert out[:, 150].mean() < 60                      # line kept, dark
    assert out[100, :140].mean() > 200                  # streak gone
    assert (np.abs(out[:, :140].astype(int) - 255) < 30).mean() > 0.95   # paper white

def test_final_save_keeps_raw_copy():
    d = tempfile.mkdtemp()
    dec = wefax.WefaxDecoder(d)
    rng = np.random.default_rng(2)
    paper = np.full(dec.width, 0.85)
    paper[800:840] = 0.1                                 # a chart line; a real chart is smooth, not static
    dec.lines = [np.clip(paper + rng.normal(0, 0.03, dec.width), 0, 1) for _ in range(60)]
    p = dec.save(final=False)
    assert not os.path.exists(p[:-4] + "_raw.png")
    dec.save()
    assert os.path.exists(p[:-4] + "_raw.png")
    assert gallery.WEFAX_RE.match(os.path.basename(p))
    assert not gallery.WEFAX_RE.match(os.path.basename(p[:-4] + "_raw.png"))


if __name__ == "__main__":
    test_despeckle_cleans_noise_keeps_lines(); print("PASS de-speckle removes grain and streaks, keeps chart lines")
    test_final_save_keeps_raw_copy(); print("PASS final save keeps *_raw.png, gallery ignores it")
    print("ALL OK")
