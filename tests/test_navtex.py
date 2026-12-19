import numpy as np
from andysdr import navtex

MSG = "ZCZC GA42\nWZ 1234 THAMES GALE WARNING. SW 8 AT 0600 UTC.\nNNNN"


def run(audio, chunk=4800):
    nv = navtex.Navtex(clock=lambda: 0.0)
    out = []
    for i in range(0, len(audio), chunk):
        out += nv.feed(audio[i:i + chunk])
    return nv, out


def test_table():
    assert len(navtex.LTRS) == 35 and navtex.LTRS[0x47] == "A" and navtex.FIGS[0x71] == "9"


def test_clean_message():
    nv, out = run(navtex.encode(MSG, centre=1000))
    assert out and out[0]["id"] == "GA42" and out[0]["subject"] == "Navigational warning"
    assert "THAMES GALE WARNING. SW 8 AT 0600 UTC." in out[0]["text"]


def test_off_tune_and_noise():
    nv, out = run(navtex.encode(MSG, centre=1430, noise=0.12))
    assert out and "GALE" in out[0]["text"]


def test_inverted():
    a = navtex.encode(MSG, centre=1000)
    t = np.arange(len(a)) / 48000
    # mirror the spectrum around 1000 Hz (LSB instead of USB)
    from scipy import signal
    an = signal.hilbert(a)
    b = np.real(an * np.exp(-2j * np.pi * 2000 * t))
    b = np.real(signal.hilbert(b) * 0 + np.conj(an) * np.exp(2j * np.pi * 2000 * t)).astype(np.float32)
    nv, out = run(b)
    assert out and "GALE" in out[0]["text"]


def test_active():
    assert navtex.active(517000, "USB") and not navtex.active(145000000, "USB")


def test_long_message_with_a_running_clock():
    """The tone finder runs every 5 s of real time: it must not move the centre in the middle of a message."""
    clk = [1_800_000_000.0]
    long_msg = "ZCZC EA43\n" + "WZ 1235 SW 8 GALE WARNING THAMES DOVER WIGHT PORTLAND PLYMOUTH. VIS GOOD.\n" * 4 + "NNNN"
    for noise in (0.0, 0.1):
        a = navtex.encode(long_msg, centre=1300, noise=noise, lead=70)
        nv = navtex.Navtex(clock=lambda: clk[0])
        out = []
        for i in range(0, len(a), 4800):
            clk[0] += 0.1
            out += nv.feed(a[i:i + 4800])
        assert out and out[0]["text"].count("GALE WARNING THAMES DOVER WIGHT PORTLAND PLYMOUTH") == 4, (noise, out)
        assert nv.tones_now(10)
