"""RTTY: synthetic DWD-style 50 Bd / 450 Hz FSK decodes, either polarity, with noise."""
import numpy as np

from andysdr import rtty

ENC = {c: i for i, c in enumerate(rtty.LTRS) if c not in "\x00\x0e\x0f"}
FIG = {c: i for i, c in enumerate(rtty.FIGS) if c not in "\x00\x05\x0e\x0f"}


def codes(text, usos=True):
    """usos=True: a space drops back to letters (so FIGS is sent again for the next number).
    usos=False: the shift stays through a space, as DWD sends it - only a letter after figures needs LTRS."""
    out, figs = [], False
    for c in text:
        if c == " ":
            out.append(4)
            if usos:
                figs = False
        elif c in ENC and c not in "\n\r":
            if figs:
                out.append(31); figs = False
            out.append(ENC[c])
        elif c in FIG:
            if not figs:
                out.append(27); figs = True
            out.append(FIG[c])
    return out


def fsk(text, lo=1275.0, shift=450.0, baud=50.0, reverse=False, noise=0.3, seed=1, usos=True):
    rng = np.random.default_rng(seed)
    fs, spb = 48000, 48000 / baud
    bits = [1] * 40                                # idle mark
    for c in [31, 31] + codes(text, usos):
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
    out = run(fsk(MSG, usos=False))
    assert MSG in out, out


def test_reversed():
    out = run(fsk(MSG, reverse=True, seed=2, usos=False))
    assert MSG in out, out


# what DWD really sends: "SA 19. 00Z: NW 6 / 8-9 3.5 M //" with the figures shift kept through the spaces
DWD = ["ENGLISH-CH.-W (49.6N 3.5W) SST: 13 C", "SA 19. 00Z: NW 6 / 8-9 3.5 M //", "SA 19. 12Z: S-SW 5-6 / 7 2.5 M //"]


def test_dwd_keeps_figures_through_spaces():
    out = run(fsk(" ".join(DWD), usos=False, seed=3))
    for line in DWD:
        assert line in out, (line, out)


def test_unshift_on_space_senders_still_decode():
    # such a sender wastes no shifts under the unshift-on-space reading, so the decoder switches to it after a few numbers
    text = " ".join(["WIND NW 6 TO 7 GUSTS 35KN SEA 3.5M"] * 4)
    out = run(fsk(text, usos=True, seed=4))
    assert out.count("WIND NW 6 TO 7 GUSTS 35KN SEA 3.5M") >= 2, out


if __name__ == "__main__":
    test_normal(); test_reversed(); test_dwd_keeps_figures_through_spaces(); test_unshift_on_space_senders_still_decode(); print("ok")
