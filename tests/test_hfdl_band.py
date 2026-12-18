"""HFDL wideband: two frames on two channels inside one 240 kS/s window, plus carriers and noise."""
import os
import sys

import numpy as np
from scipy import signal

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from andysdr import acars, hfdl as H   # noqa: E402
import hfdl_tx as TX                   # noqa: E402


def check(name, ok, info=""):
    print(("PASS " if ok else "FAIL ") + name + ("  " + info if info else ""))
    if not ok:
        raise SystemExit(1)


def channel_iq(sig, offset_hz, freq_err, seconds):
    """Frame samples at 5.4 kS/s -> 240 kS/s at offset_hz (+ carrier offset), lengthened to `seconds`."""
    n = int(seconds * 5400)
    x = np.zeros(n, complex)
    x[:len(sig)] = sig
    up = signal.resample_poly(x, 400, 9)
    t = np.arange(len(up)) / 240000.0
    return up * np.exp(2j * np.pi * (offset_hz + H.CARRIER_OFFSET_HZ + freq_err) * t)


def main():
    rng = np.random.default_rng(21)
    g = H.band_groups()
    grp = [x for x in g if 8900 < x["center_hz"] / 1000 < 8905][0]
    check("groups cover the 8 MHz band in one window", 8825 in grp["freqs"] and 8977 in grp["freqs"], str(grp["label"]))
    centre = grp["center_hz"]
    f1, f2 = 8912, 8936
    chars, crc = acars.build_block(text="HELLO FROM ONE")
    pdu1 = TX.mpdu_from_lpdus([TX.with_fcs(bytes([0x0D, 0xFF, 0xFF, 0x01]) + bytes(chars) + bytes(crc) + b"\x7f")], "down", src=0x11, dst=7)
    pdu2 = TX.spdu(2)
    s1 = TX.shape(TX.frame_symbols(pdu1, 3, seed=1))
    s2 = TX.shape(TX.frame_symbols(pdu2, 0, seed=2))
    secs = 14
    iq = (channel_iq(np.concatenate((np.zeros(3 * 900, complex), s1)) * 0.6, (f1 - centre / 1000.0) * 1000, 12.0, secs) +
          channel_iq(np.concatenate((np.zeros(3 * 4500, complex), s2)) * 0.6, (f2 - centre / 1000.0) * 1000, -20.0, secs))
    t = np.arange(len(iq)) / 240000.0
    iq = iq + 0.5 * np.exp(2j * np.pi * (-60000) * t) + 0.3 * np.exp(2j * np.pi * 33000 * t)            # carriers
    iq = iq + 0.05 * (rng.standard_normal(len(iq)) + 1j * rng.standard_normal(len(iq)))
    got = []
    band = H.HfdlBand(on_message=lambda ms: got.extend(ms))
    band.set_channels(centre, grp["freqs"])
    for i in range(0, len(iq), 24000):
        band.process(iq[i:i + 24000].astype(np.complex64))
    st = band.status()
    check("both frames found", st["good"] == 2, "good %d bad %d sync %d" % (st["good"], st["bad"], st["sync"]))
    types = sorted((m["freq"], m["type"]) for m in got)
    check("right channels", [t[0] for t in types] == [f1, f2], str(types))
    ac = [m for m in got if m["acars"]]
    check("ACARS text came through", ac and ac[0]["acars"]["text"] == "HELLO FROM ONE" and ac[0]["bps"] == 1800, str(ac[0]["acars"] if ac else ""))


if __name__ == "__main__":
    main()
    print("ALL PASS")
