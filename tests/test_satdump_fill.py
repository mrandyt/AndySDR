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




def test_export_fixed():
    from andysdr import imgcheck
    out = os.path.join(tempfile.mkdtemp(), "lrpt_20261214_144747_240k_rx2")
    for name in ("msu_mr_rgb_MCIR_corrected_map.png", "msu_mr_rgb_MCIR_corrected.png", "msu_mr_rgb_MCIR.png",
                 "MSU-MR-1.png", "msu_mr_rgb_MSA_corrected_projected.png"):
        _pic(os.path.join(out, "MSU-MR", name), gaps=())
    dest_root = tempfile.mkdtemp()
    d = imgcheck.export_fixed(out, dest_root, "METEOR-M2-4")
    assert os.path.basename(d) == "2026-12-14", d                          # the date alone...
    out2 = os.path.join(os.path.dirname(out), "lrpt_20261214_194053_240k_rx2")
    _pic(os.path.join(out2, "MSU-MR", "msu_mr_rgb_MSA_corrected.png"), gaps=())
    assert os.path.basename(imgcheck.export_fixed(out2, dest_root, "METEOR-M2-3")) == "2026-12-14 19-40"   # ...then + time
    assert sorted(os.listdir(d)) == ["2026-12-14 pic 1.jpg", "2026-12-14 pic 2.jpg"], os.listdir(d)
    with Image.open(os.path.join(d, "2026-12-14 pic 1.jpg")) as a, \
            Image.open(os.path.join(out, "MSU-MR", "msu_mr_rgb_MCIR_corrected_map.png")) as b:
        assert a.size == b.size                                                    # pic 1 = MCIR with map
    assert imgcheck.fixed_name("lrpt_20261214_031938_240k_rx2", "Unknown Meteor") == "2026-12-14 03-19 Meteor"



def test_merged_pass_replaces_fixed_copy():
    """15 Dec: the merged (best) pictures were not mended, not turned north-up and never reached the fixed folder."""
    from andysdr import imgcheck, satmerge
    root = tempfile.mkdtemp()
    rx2 = os.path.join(root, "lrpt_20261215_043823_240k_rx2")
    rng = np.random.default_rng(5)
    base = np.clip(np.linspace(20, 230, 400)[:, None, None] + rng.normal(0, 25, (400, 300, 3)), 3, 255).astype(np.uint8)
    os.makedirs(os.path.join(rx2, "MSU-MR"))
    Image.fromarray(base).save(os.path.join(rx2, "MSU-MR", "MSU-MR-1.png"))
    Image.fromarray(base).save(os.path.join(rx2, "MSU-MR", "msu_mr_rgb_MCIR_corrected_map.png"))
    pics = tempfile.mkdtemp()
    dest = imgcheck.export_fixed(rx2, pics, "METEOR-M2-4")
    imgcheck.remember_fixed(rx2, dest)
    old = os.path.getmtime(os.path.join(dest, "2026-12-15 pic 1.jpg"))
    merged = rx2 + "_merged"
    turned = base[::-1, ::-1].copy()                           # SatDump's merged set comes out the other way up
    for sub in ("MSU-MR", "MSU-MR (Filled)"):
        os.makedirs(os.path.join(merged, sub))
        for n in ("MSU-MR-1.png", "msu_mr_rgb_MCIR_corrected_map.png"):
            Image.fromarray(turned).save(os.path.join(merged, sub, n))
    m = satmerge.Merger(root, lambda *a: None, {}, log_cb=lambda t: None)
    m._finish_pictures(merged, {"rx2": rx2, "rx3": rx2.replace("_rx2", "_rx3")})
    assert not os.path.exists(os.path.join(merged, "MSU-MR (Filled)"))
    got = np.asarray(Image.open(os.path.join(merged, "MSU-MR", "MSU-MR-1.png")))
    assert np.array_equal(got, base)                           # turned to match the dipole's north-up pictures
    assert sorted(os.listdir(dest)) == ["2026-12-15 pic 1.jpg"]   # same folder, replaced, no duplicates
    assert imgcheck.fixed_folder_of(merged) == dest


if __name__ == "__main__":
    test_filled_set_replaces_plain(); test_no_filled_set_leaves_things_alone(); test_export_fixed(); test_merged_pass_replaces_fixed_copy(); print("ok")
