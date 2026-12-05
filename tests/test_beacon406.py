"""406 MHz beacon decoder: a synthetic long-format standard-location burst, both sync words, with noise."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import numpy as np
from andysdr import beacon406 as b

def bch(data, g):
    deg = g.bit_length() - 1
    v = int(data, 2) << deg
    for i in range(len(data) + deg - 1, deg - 1, -1):
        if v >> i & 1:
            v ^= g << (i - deg)
    return data + format(v, f"0{deg}b")

def message():
    # bits 25..85: format=1(long), protocol flag 0, MID 232, location protocol 0111 (PLB serial), then 24 id bits,
    # then lat N 50.25 (9 bits, 1/4 deg) and lon W 1.5 (10 bits)
    bits = "1" + "0" + format(232, "010b") + "0111" + "0" * 24      # bits 25..64
    bits += "0" + format(int(50.25 * 4), "09b") + "1" + format(int(1.5 * 4), "010b")   # 65..85
    pdf1 = bch(bits, b.G1)                                            # 25..106 (82)
    pdf2 = bch("0" * 26, b.G2)                                        # 107..144 (38)
    return pdf1 + pdf2

def burst(sync, msg, snr_db=15, df=700.0):
    bits = sync + msg
    spb = b.RATE // 400
    ph = []
    for c in bits:                                  # biphase-L: 1 = +then-, 0 = -then+
        a = 1.1 if c == "1" else -1.1
        ph += [a] * (spb // 2) + [-a] * (spb // 2)
    ph = np.array([0.0] * int(0.16 * b.RATE) + ph + [0.0] * 2000)
    t = np.arange(len(ph)) / b.RATE
    x = np.exp(1j * (ph + 2 * np.pi * df * t + 0.7))
    n = 10 ** (-snr_db / 20) * (np.random.randn(len(x)) + 1j * np.random.randn(len(x))) / np.sqrt(2) * np.sqrt(b.RATE / 2000)
    return (x + n).astype(np.complex64)

np.random.seed(1)
msg = message()
for sync, test in ((b.SYNC_N, False), (b.SYNC_T, True)):
    got = []
    d = b.Beacon406Decoder(on_beacon=got.append)
    noise = (np.random.randn(48000) + 1j * np.random.randn(48000)).astype(np.complex64) * 0.05
    sig = np.concatenate([noise, burst(sync, msg), noise])
    for i in range(0, len(sig), 4800):
        d.process(sig[i:i + 4800])
    assert got, "no beacon decoded"
    g = got[0]
    print(g)
    assert g["selftest"] == test and g["country"] == "United Kingdom" and g["long"]
    assert g["ok1"] and g.get("ok2"), "BCH check failed"
    assert abs(g["lat"] - 50.25) < 1e-6 and abs(g["lon"] + 1.5) < 1e-6
print("beacon406 OK")
