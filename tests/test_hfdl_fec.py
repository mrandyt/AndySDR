"""HFDL bit level: scrambler, de-interleaver, soft demapper, Viterbi, CRC, and a symbols -> bytes round trip."""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from andysdr import hfdl as H          # noqa: E402
import hfdl_tx as TX                   # noqa: E402

# the first 240 bits of liquid-dsp 1.6's msequence(m=15, genpoly 0x4001, init 0x4d4b) - what dumphfdl descrambles with
LIQUID_MSEQ = ("00010011000110111100010000100101000011111000110000010101111011111100110101101010111011001001100101101110"
               "0010001101101000011110110110000010100100100000011000111000000010000101111111100000110101010111111011001100"
               "101010010001000110011100001111")


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        raise SystemExit(1)


def main():
    check("descrambler = liquid msequence", "".join(map(str, H._lfsr_bits(240))) == LIQUID_MSEQ)
    check("CRC-16/X-25 check value", H.crc16(b"123456789") ^ 0xFFFF == 0x906E)
    check("A sequence is 127 bits, T is 0x9AF", len(H.A_BITS) == 127 and int("".join(map(str, H.T_BITS)), 2) == 0x9AF)
    for m1 in range(8):
        perm = H.deinterleave_perm(m1)
        check("de-interleaver %d is a permutation" % m1, len(set(perm.tolist())) == len(perm) == H.PARAMS[m1][1] * 30 * H.PARAMS[m1][0])

    # clean round trip, every frame type, both carrier polarities
    rng = np.random.default_rng(5)
    for m1 in range(8):
        cap = TX.capacity_bits(m1) // 8 - 2
        pdu = bytes(rng.integers(0, 256, cap, dtype=np.uint8))
        for inv in (False, True):
            syms = TX.data_symbols(pdu, m1) * (-1.0 if inv else 1.0)
            out = H.decode_user_data(syms, m1, inverted=inv)
            check("round trip type %d (%d bps) inverted=%s" % (m1, H.BIT_RATES[m1], inv), out[:len(pdu)] == pdu)

    # noisy round trip: error correction has to earn its keep (snr = Es/N0 in dB)
    for m1, snr in ((0, 0), (1, 3), (2, 6), (3, 10), (7, 10)):
        cap = TX.capacity_bits(m1) // 8 - 2
        pdu = bytes(rng.integers(0, 256, cap, dtype=np.uint8))
        syms = TX.data_symbols(pdu, m1)
        sigma = np.sqrt(0.5 * 10 ** (-snr / 10))
        syms = syms + sigma * (rng.standard_normal(len(syms)) + 1j * rng.standard_normal(len(syms)))
        out = H.decode_user_data(syms, m1)
        check("noisy type %d at %d dB" % (m1, snr), out[:len(pdu)] == pdu)

    # a whole MPDU through the CRC
    pdu = TX.mpdu_downlink([30, 40, 12])
    hl = H.mpdu_header_len(pdu)
    check("MPDU header length", hl == 9 and H.fcs_ok(pdu, hl))
    bad = bytearray(pdu)
    bad[3] ^= 0x10
    check("corrupted MPDU header fails FCS", not H.fcs_ok(bytes(bad), hl))
    syms = TX.data_symbols(pdu, 1)
    out = H.decode_user_data(syms, 1)
    check("MPDU through frame type 1 passes FCS", H.fcs_ok(out, H.mpdu_header_len(out)) and out[:len(pdu)] == pdu)


if __name__ == "__main__":
    main()
    print("ALL PASS")
