"""Morse: operator or machine (from the timing), and station details read from a contact."""
import numpy as np

from andysdr.morse import MorseDecoder, MORSE, FS
from andysdr.cwinfo import CwLog

CODE = {v: k for k, v in MORSE.items() if len(v) == 1}


def audio(text, wpm=20, jit_el=0.0, jit_gap=0.0, seed=1, tone=700.0):
    """Keyed tone with noise. jit_el: random spread of dots/dashes; jit_gap: of the spaces between letters."""
    rng = np.random.default_rng(seed)
    u = 1.2 / wpm
    segs = [(False, 1.0)]
    for word in text.split(" "):
        for ch in word:
            sym = CODE[ch]
            for i, e in enumerate(sym):
                d = u * (1 if e == "." else 3) * (1 + rng.normal(0, jit_el))
                segs.append((True, d))
                if i < len(sym) - 1:
                    segs.append((False, u * (1 + rng.normal(0, jit_el))))
            segs.append((False, 3 * u * (1 + rng.normal(0, jit_gap))))
        segs.append((False, 4 * u))
    segs.append((False, 1.0))
    out = []
    for on, d in segs:
        n = max(1, int(d * FS))
        t = np.arange(n) / FS
        out.append(np.sin(2 * np.pi * tone * t) * (0.5 if on else 0.0))
    x = np.concatenate(out)
    return (x + rng.normal(0, 0.01, len(x))).astype(np.float32)


def run(x):
    got, st = [], {}
    d = MorseDecoder(on_text=got.append, on_status=st.update)
    for i in range(0, len(x), 4800):
        d.process(x[i:i + 4800])
    return "".join(got), d.fist if d.fist else st.get("fist")


TXT = "CQ CQ DE G4XYZ G4XYZ PSE K TEST THE QUICK BROWN FOX JUMPS OVER THE LAZY DOG 1234567890"


def test_machine():
    text, fist = run(audio(TXT))
    assert "QUICK BROWN" in text, text
    assert fist and fist["kind"] == "machine", fist


def test_keyer():
    text, fist = run(audio(TXT, jit_gap=0.30, seed=2))
    assert fist and fist["kind"] == "keyer", fist


def test_straight_key():
    text, fist = run(audio(TXT, wpm=15, jit_el=0.18, jit_gap=0.3, seed=3))
    assert fist and fist["kind"] in ("straight", "bug"), fist


def test_details():
    c = CwLog(home_fn=lambda: (52.7, -2.5))
    c.feed("CQ CQ DE G4XYZ G4XYZ K  G4XYZ DE DL1ABC = UR RST 5NN = NAME HANS = QTH BERLIN = LOC JO62QM = "
           "RIG IC7300 PWR 100W ANT DIPOLE = HW? KN ", None, 7030000)
    st = c.stations["DL1ABC"]
    assert (st["op"], st["qth"], st["rig"], st["pwr"], st["ant"], st["rst"], st["grid"]) == \
        ("HANS", "BERLIN", "IC7300", "100W", "DIPOLE", "599", "JO62QM"), st
    assert st["country"] == "Germany" and 900 < st["km"] < 1200
    assert "G4XYZ" in c.stations and "op" not in c.stations["G4XYZ"]
    assert "5NN" not in c.stations and "JO62QM" not in c.stations
    c.feed("M0ABC DE G3XYZ = XCVR HR IS FT991A ES ANT EFHW = K ", None, 7030000)
    assert c.stations["G3XYZ"]["rig"] == "FT991A" and c.stations["G3XYZ"]["ant"] == "EFHW"
    assert "FT991A" not in c.stations                              # a radio, not a station


if __name__ == "__main__":
    for f in (test_machine, test_keyer, test_straight_key, test_details):
        f()
        print(f.__name__, "ok")
