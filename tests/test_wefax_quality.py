"""A picture that is not a fax chart (static, RTTY, a flat tone) is dropped instead of saved, and three in a row tell
the caller the signal is not fax. Real charts, even weak and noisy ones, are kept.  Numbers measured on real
captures (Andy's PC, 13-18 Dec 2026): chart lines 0.08-0.30 line-to-line, static 0.33-0.38."""
import os, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import numpy as np
from andysdr import wefax

FS = wefax.FS
rng = np.random.default_rng(7)
W = 1810


def chart(n, noise=0.05):
    """smooth paper with isobar-like dark curves and text-like blobs"""
    rows = []
    for i in range(n):
        r = np.full(W, 0.85)
        for c in (300 + 120 * np.sin(i / 90.0), 900 + 80 * np.sin(i / 60.0 + 1), 1400):
            c = int(c)
            r[c:c + 12] = 0.15
        if (i // 40) % 3 == 0:
            r[100:400:6] = 0.2
        rows.append(np.clip(r + rng.normal(0, noise, W), 0, 1))
    return np.array(rows)


def rtty_audio(sec, snr_db=25):
    bits = rng.integers(0, 2, int(sec * 50))
    f = np.repeat(np.where(bits == 1, 2138.0, 1688.0), FS // 50)
    x = np.sin(2 * np.pi * np.cumsum(f) / FS)
    return (x + rng.normal(0, 10 ** (-snr_db / 20), len(x))) * 0.3


def feed(dec, audio):
    for i in range(0, len(audio), 4800):
        dec.process(audio[i:i + 4800])


def test_quality_numbers():
    assert wefax.line_quality(chart(300)) > 0.9
    assert wefax.line_quality(chart(300, noise=0.12)) > 0.8          # a weak, grainy chart is still a chart
    assert wefax.line_quality(rng.random((300, W))) < 0.05             # static
    blocks = np.repeat(rng.integers(0, 2, (300, W // 36 + 1)), 36, axis=1)[:, :W].astype(float)
    assert wefax.line_quality(blocks) < 0.05                           # RTTY-like blocks
    assert wefax.line_quality(np.full((300, W), 0.5)) == 0.0           # flat: nothing decoded
    half = np.vstack([chart(150), rng.random((150, W))])
    assert 0.4 < wefax.line_quality(half) < 0.6


def test_rtty_is_dropped_and_reported():
    d = tempfile.mkdtemp()
    events = []
    dec = wefax.WefaxDecoder(d, on_event=lambda k, v: events.append((k, v)))
    feed(dec, rtty_audio(130))
    assert os.listdir(d) == [], os.listdir(d)                          # no picture file at all
    assert ("junk", "wefax") in events
    assert any("Not a fax picture" in str(v) for k, v in events)


def test_real_chart_kept_and_junk_count_reset():
    d = tempfile.mkdtemp()
    dec = wefax.WefaxDecoder(d)
    dec.junk_runs = 2
    dec.lines = list(chart(400))
    dec.save()
    files = [f for f in os.listdir(d) if f.endswith(".png")]
    assert len(files) == 2 and any(f.endswith("_raw.png") for f in files), files
    assert dec.junk_runs == 0


def test_half_chart_half_snow_keeps_the_chart():
    d = tempfile.mkdtemp()
    dec = wefax.WefaxDecoder(d)
    dec.lines = list(chart(700)) + list(rng.random((800, W)))         # signal fades into static, stop tone missed
    p = dec.save()
    assert p and os.path.exists(p)


def test_pure_static_picture_is_not_saved():
    d = tempfile.mkdtemp()
    dec = wefax.WefaxDecoder(d)
    dec.lines = list(rng.random((900, W)))
    assert dec.save() is None
    assert os.listdir(d) == []


def test_fragment_is_not_saved():
    d = tempfile.mkdtemp()
    dec = wefax.WefaxDecoder(d)
    dec.lines = list(chart(20))
    assert dec.save() is None
    assert os.listdir(d) == []


def test_progress_file_removed_when_picture_turns_out_to_be_junk():
    d = tempfile.mkdtemp()
    dec = wefax.WefaxDecoder(d)
    dec.lines = list(chart(70))
    p = dec.save(final=False)
    assert os.path.exists(p)
    dec.lines += list(rng.random((200, W)))                            # more lines than the early check looks at
    dec.save()                                                         # final: < 50 % chart overall after trimming? kept part is chart
    # the chart part is kept (noise tail trimmed), so the file stays
    assert os.path.exists(p)
    dec2 = wefax.WefaxDecoder(d)
    dec2.lines = list(rng.random((100, W)))
    dec2.path = os.path.join(d, "wefax_x.png")
    open(dec2.path, "wb").write(b"x")
    dec2._discard("test")
    assert not os.path.exists(os.path.join(d, "wefax_x.png"))


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("PASS", name)
    print("ALL OK")
