"""HFDL inside AndySDR: the decoder manager starts it, feeds it the 240 kS/s samples and passes ACARS text to AIRCRAFT TEXT."""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from andysdr import acars, hfdl as H   # noqa: E402
from andysdr.decoders import DecoderManager, DECODERS   # noqa: E402
import hfdl_tx as TX                   # noqa: E402
from test_hfdl_band import channel_iq, check   # noqa: E402


class _Store:
    def __init__(self):
        self.rows = []

    def add_acars(self, m, freq_hz=0):
        self.rows.append((m, freq_hz))


def main():
    sent = []
    dm = DecoderManager({}, lambda kind, d: sent.append((kind, d)))
    store = _Store()
    dm.datalink = store
    check("HFDL is a built-in decoder", "hfdl" in DECODERS and DECODERS["hfdl"]["exe"] is None)
    check("it shows as ready in the menu", any(d["id"] == "hfdl" and d["ready"] for d in dm.available()))
    g = [x for x in H.band_groups() if 8900 < x["center_hz"] / 1000 < 8905][0]
    check("starts", dm.start("hfdl") and dm.hfdl is not None and dm.active == "hfdl")
    dm.hfdl.set_channels(g["center_hz"], g["freqs"])

    chars, crc = acars.build_block(text="WX REQUEST EGLL")
    pdu = TX.mpdu_from_lpdus([TX.with_fcs(bytes([0x0D, 0xFF, 0xFF, 0x01]) + bytes(chars) + bytes(crc) + b"\x7f")], "down", src=0x11, dst=7)
    sym = TX.shape(TX.frame_symbols(pdu, 2, seed=5))
    rng = np.random.default_rng(3)
    iq = channel_iq(np.concatenate((np.zeros(3 * 700, complex), sym)) * 0.6, (8912 - g["center_hz"] / 1000.0) * 1000, 8.0, 10)
    iq = iq + 0.05 * (rng.standard_normal(len(iq)) + 1j * rng.standard_normal(len(iq)))
    for i in range(0, len(iq), 12000):           # the engine hands over 50 ms blocks
        dm.feed({"iq240": iq[i:i + 12000].astype(np.complex64)})

    msgs = [d for k, d in sent if k == "hfdl_msg"]
    check("the message reached the HFDL list", len(msgs) == 1 and msgs[0]["freq"] == 8912000, str(msgs))
    check("ACARS text went to AIRCRAFT TEXT", len(store.rows) == 1 and store.rows[0][0]["text"] == "WX REQUEST EGLL"
          and store.rows[0][0]["via"] == "HFDL" and store.rows[0][1] == 8912000, str(store.rows))
    st = [d for k, d in sent if k == "datalink_status" and "hfdl" in d]
    check("status is reported", bool(st) and st[-1]["hfdl"]["good"] == 1, str(st[-1] if st else ""))
    check("log is kept for a new browser", len(dm.hfdl_log) == 1)
    dm.stop()
    check("stops cleanly", dm.hfdl is None and dm.active is None)
    dm.feed({"iq240": iq[:12000].astype(np.complex64)})
    print("ALL PASS")


if __name__ == "__main__":
    main()
