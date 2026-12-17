"""A small HFDL transmitter, written from dumphfdl's receiver code, used only by the tests (bit level and radio level).

pdu bytes -> (bit reverse) -> K=7 r=1/2 convolutional code -> [every chip twice for the 300 bps types] -> interleave ->
PSK symbols -> scramble ; around them the preamble  (prekey, A, A, M1, M2, 9 x T)  and a T after every 30 data symbols."""
import numpy as np

from andysdr import hfdl as H


def _parity(x):
    return bin(x).count("1") & 1


def conv_encode(bits):
    """libfec's encoder for polys 0x6d / 0x4f: register = (reg<<1)|bit, two coded bits per input bit."""
    out = np.zeros(2 * len(bits), np.uint8)
    reg = 0
    for i, b in enumerate(bits):
        reg = ((reg << 1) | int(b)) & 0x7F
        out[2 * i] = _parity(reg & H.V27POLYA)
        out[2 * i + 1] = _parity(reg & H.V27POLYB)
    return out


def capacity_bits(m1):
    scheme, segs, rate, _ = H.PARAMS[m1]
    return segs * H.DATA_FRAME_LEN * scheme // rate              # information bits in one frame


def pdu_to_coded_bits(pdu, m1):
    """Information bytes (padded with zeros; the last six information bits must be zero for the code to end in state 0)."""
    nbits = capacity_bits(m1)
    nbytes = (nbits + 7) // 8
    if len(pdu) > nbytes - 1:
        raise ValueError("PDU of %d octets does not fit frame type %d (%d)" % (len(pdu), m1, nbytes - 1))
    buf = bytes(pdu) + bytes(nbytes - len(pdu))
    bits = np.unpackbits(np.frombuffer(H.reverse_bits(buf), np.uint8))[:nbits]
    bits[-6:] = 0
    coded = conv_encode(bits)
    if H.PARAMS[m1][2] == 4:
        coded = np.repeat(coded, 2)
    return coded


def data_symbols(pdu, m1):
    scheme, segs, _rate, _ = H.PARAMS[m1]
    coded = pdu_to_coded_bits(pdu, m1)
    perm = H.deinterleave_perm(m1)
    pushed = np.zeros(len(coded), np.uint8)
    pushed[perm] = coded                                          # receiver: deinterleaved[j] = pushed[perm[j]]
    b = pushed.reshape(-1, scheme)
    sym = np.zeros(len(b), int)
    for k in range(scheme):
        sym = (sym << 1) | b[:, k]
    if scheme == H.M_BPSK:
        pts = np.where(sym == 0, 1.0, -1.0).astype(complex)
    else:
        order = H.PSK4_GRAY if scheme == H.M_PSK4 else H.PSK8_GRAY
        ang = np.array([order.index(int(s)) for s in sym])
        pts = np.exp(2j * np.pi * ang / (2 ** scheme))
    return pts * H.scramble_signs(len(pts))


def frame_symbols(pdu, m1, prekey=True, polarity=1.0, seed=7):
    """Every symbol of one frame, unit amplitude.  polarity -1 = the whole thing 180 degrees out."""
    rng = np.random.default_rng(seed)
    parts = []
    if prekey:
        parts.append(np.exp(2j * np.pi * rng.integers(0, 2, H.PREKEY_LEN) / 2))      # +-1, content unknown to the receiver
    a = np.where(H.A_BITS == 0, 1.0, -1.0).astype(complex)
    parts += [a, a, np.where(H.M1_SEQ[m1] == 0, 1.0, -1.0).astype(complex)]
    parts.append(np.exp(2j * np.pi * rng.integers(0, 2, H.M2_LEN) / 2))              # M2 (skipped by the receiver)
    t = H.T_SYMS[0].astype(complex)
    parts += [t] * 9
    d = data_symbols(pdu, m1)
    for k in range(0, len(d), H.DATA_FRAME_LEN):
        parts.append(d[k:k + H.DATA_FRAME_LEN])
        parts.append(t)
    return np.concatenate(parts) * polarity


def shape(symbols, taps=None, sps=3):
    """Zero stuff and filter with the root-Nyquist pulse (taps normalised so the symbol peak is 1)."""
    taps = H.MF_TAPS if taps is None else taps
    up = np.zeros(len(symbols) * sps, complex)
    up[::sps] = symbols
    return np.convolve(up, taps / taps.max() * 1.0)[:len(up) + len(taps) - 1]


def mpdu_downlink(payload_lens, src=0x5A, dst=0x07, fill=None, seed=1):
    """A downlink MPDU with a good header FCS.  payload_lens = LPDU sizes (1..256).  Returns bytes."""
    rng = np.random.default_rng(seed)
    n = len(payload_lens)
    hdr = bytearray(6 + n)
    hdr[0] = 0x03 | (n << 2)                                      # MPDU, downlink, LPDU count
    hdr[1] = dst & 0x7F
    hdr[2] = src
    hdr[3:6] = bytes(rng.integers(0, 256, 3, dtype=np.uint8))
    for i, ln in enumerate(payload_lens):
        hdr[6 + i] = ln - 1
    fcs = H.crc16(bytes(hdr)) ^ 0xFFFF
    body = b"".join(bytes(rng.integers(0, 256, ln, dtype=np.uint8)) for ln in payload_lens)
    return bytes(hdr) + bytes([fcs & 0xFF, fcs >> 8]) + body


def with_fcs(body):
    f = H.crc16(bytes(body)) ^ 0xFFFF
    return bytes(body) + bytes([f & 0xFF, f >> 8])


def rev3(icao):
    return H.reverse_bits(bytes([(icao >> 16) & 0xFF, (icao >> 8) & 0xFF, icao & 0xFF]))


def mpdu_from_lpdus(lpdus, direction="down", src=0x5A, dst=0x07, aircraft=None):
    """lpdus: list of LPDU bytes WITH their FCS.  Down: src = aircraft id, dst = ground station.  Up: src = GS, aircraft id given."""
    n = len(lpdus)
    if direction == "down":
        hdr = bytearray(6 + n)
        hdr[0] = 0x03 | (n << 2)
        hdr[1] = dst & 0x7F
        hdr[2] = src
        for i, l in enumerate(lpdus):
            hdr[6 + i] = len(l) - 1
    else:
        hdr = bytearray([0x01, src & 0x7F, aircraft, n << 4]) + bytearray(len(l) - 1 for l in lpdus)
    return with_fcs(bytes(hdr)) + b"".join(lpdus)


def spdu(gs=7):
    b = bytearray(64)
    b[0] = 0x06
    b[1] = gs | 0x80
    b[2], b[3] = 0x34, 0x12
    b[52] = 3
    b[53], b[54] = 52, 0x30
    return with_fcs(bytes(b))
