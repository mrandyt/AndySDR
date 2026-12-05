"""RTTY: synthetic DWD-style 50 Bd / 450 Hz FSK decodes, either polarity, with noise."""
import numpy as np

from andysdr import rtty

ENC = {c: i for i, c in enumerate(rtty.LTRS) if c not in "\x00\x0e\x0f"}
FIG = {c: i for i, c in enumerate(rtty.FIGS) if c not in "\x00\x05\x0e\x0f"}


def codes(text):
    out, figs = [], False
    for c in text:
        if c == " ":
            out.append(4); figs = False; continue
        if c in ENC and c not in "\n\r":
            if figs: out.append(31); figs = False
            out.append(ENC[c])
        elif c in FIG:
            if not figs: out.append(27); figs = True
            out.append(FIG[c])
    return out


def fsk(text, lo=1275.0, shift=450.0, baud=50.0, reverse=False, noise=0.3, seed=1):
    rng = np.random.default_rng(seed)
    fs, spb = 48000, 48000 / baud
    bits = [1] * 40                                # idle mark
    for c in [31, 31] + codes(text):
        bits += [0] + [(c >> b) & 1 for b in range(5)] + [1, 1]
    bits += [1] * 40
    level = np.repeat(np.array(bits, float), int(spb))
    mark, space = (lo + shift, lo) if reverse else (lo, lo + shift)
    f = np.where(level > 0, mark, space)
    ph = 2 * np.pi * np.cumsum(f) / fs
    return (np.sin(ph) + noise * rng.normal(size=len(ph))).astype(np.float32)


def run(x):
    got = []
    d = rtty.RttyDecoder(on_text=got.append)
    for i in range(0, len(x), 4800):
        d.process(x[i:i + 4800])
    return "".join(got)


MSG = "WIND NW 6 TO 7 GUSTS 35KN SEA 3.5M"


def test_normal():
    out = run(fsk(MSG))
    assert MSG in out, out


def test_reversed():
    out = run(fsk(MSG, reverse=True, seed=2))
    assert MSG in out, out


if __name__ == "__main__":
    test_normal(); test_reversed(); print("ok")
