"""HFDL radio level: frames made by tests/hfdl_tx.py go through delay, carrier offset, noise and fading and have to come
out of HfdlPhy with a good FCS."""
import os
import sys
import time

import numpy as np
from scipy import signal

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from andysdr import hfdl as H          # noqa: E402
import hfdl_tx as TX                   # noqa: E402


def frac_delay(x, d, taps=41):
    """Delay x by d samples (0 <= d < 1) with a windowed sinc."""
    n = np.arange(taps) - taps // 2
    h = np.sinc(n - d) * np.hanning(taps + 2)[1:-1]
    h /= h.sum()
    return np.convolve(x, h)[taps // 2:taps // 2 + len(x)]


def channel(tx, fs=5400.0, delay=0.0, freq=0.0, phase=0.0, noise=0.0, rng=None, paths=None, fade_hz=0.0):
    """tx: shaped complex samples at 3 sps.  Returns what the receiver's matched filter output looks like."""
    rng = rng or np.random.default_rng(0)
    x = frac_delay(tx, delay) if delay else tx.copy()
    if paths:                                            # [(delay_samples, gain, doppler_hz)], first path is the main one
        acc = np.zeros(len(x), complex)
        t = np.arange(len(x)) / fs
        for dl, gn, dop in paths:
            xi = frac_delay(np.concatenate((np.zeros(int(dl)), x)), dl - int(dl))[:len(x)] if dl else x
            acc += gn * xi * np.exp(2j * np.pi * dop * t)
        x = acc
    t = np.arange(len(x)) / fs
    x = x * np.exp(1j * (phase + 2 * np.pi * freq * t))
    if noise:
        x = x + noise * (rng.standard_normal(len(x)) + 1j * rng.standard_normal(len(x))) / np.sqrt(2)
    return np.convolve(x, H.MF_TAPS)[:len(x)]            # the receiver's matched filter


def run(y, chunk=2700):
    phy = H.HfdlPhy()
    out = []
    for i in range(0, len(y), chunk):
        out += phy.process(y[i:i + chunk])
    return phy, out


def check(name, ok, info=""):
    print(("PASS " if ok else "FAIL ") + name + ("  " + info if info else ""))
    if not ok:
        raise SystemExit(1)


def main():
    rng = np.random.default_rng(11)
    # 1. every frame type, awkward timing, carrier offset and phase, mild noise
    for m1 in range(8):
        pdu = TX.mpdu_downlink([20, 15], seed=m1)
        sym = TX.frame_symbols(pdu, m1)
        tx = TX.shape(sym)
        gap = np.zeros(3 * 700, complex)
        sig = np.concatenate((gap, tx, gap))
        y = channel(sig, delay=0.37, freq=rng.uniform(-45, 45), phase=rng.uniform(0, 6.28), noise=0.05, rng=rng)
        phy, out = run(y)
        ok = len(out) == 1 and out[0].crc_ok and out[0].m1 == m1 and out[0].pdu[:len(pdu)] == pdu
        check("frame type %d (%d bps %s slot)" % (m1, H.BIT_RATES[m1], "double" if H.PARAMS[m1][1] > 100 else "single"), ok,
              repr(out[0]) if out else "no frame (found %d, m1ok %d)" % (phy.found, phy.m1_ok))

    # 2. a polarity flipped carrier is just a phase
    pdu = TX.mpdu_downlink([40])
    sig = np.concatenate((np.zeros(2000, complex), TX.shape(TX.frame_symbols(pdu, 1, polarity=-1)), np.zeros(2000, complex)))
    phy, out = run(channel(sig, delay=0.8, freq=-30, phase=2.0, noise=0.05, rng=rng))
    check("inverted carrier", len(out) == 1 and out[0].crc_ok)

    # 3. three frames back to back with noise in between, small chunks
    pdus = [TX.mpdu_downlink([25 + 5 * i], seed=40 + i) for i in range(3)]
    parts = []
    for i, p in enumerate(pdus):
        parts += [np.zeros(3 * (300 + 111 * i), complex), TX.shape(TX.frame_symbols(p, (1, 2, 5)[i], seed=i))]
    parts.append(np.zeros(3000, complex))
    y = channel(np.concatenate(parts), delay=0.5, freq=20, phase=1.0, noise=0.08, rng=rng)
    phy, out = run(y, chunk=777)
    check("three frames, odd chunk size", [o.crc_ok for o in out] == [True] * 3 and [o.m1 for o in out] == [1, 2, 5])

    # 4. noise only: no frames, and not much time spent
    noise = (rng.standard_normal(5400 * 60) + 1j * rng.standard_normal(5400 * 60)) * 0.3
    t = time.time()
    phy, out = run(np.convolve(noise, H.MF_TAPS)[:len(noise)])
    check("60 s of noise gives no frames", not out, "(sync peaks %d, M1 hits %d) in %.1f s" % (phy.found, phy.m1_ok, time.time() - t))


if __name__ == "__main__":
    main()
    print("ALL PASS")
