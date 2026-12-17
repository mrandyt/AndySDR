"""HFDL (High Frequency Data Link, aircraft data on 3-22 MHz) decoder, built in.

HFDL is 1800 baud PSK (BPSK / QPSK / 8PSK) in a 3 kHz USB channel (the signal sits 1440 Hz above the listed
frequency).  A frame is  A1 A2 (127 symbol BPSK sync) | M1 (127, says which of 8 frame types follows) | M2 (15) |
9 x T (15 symbol training) | N x [30 data symbols + 15 training symbols].  Data symbols are descrambled (phase flip by a
15 bit LFSR), de-interleaved and decoded with a K=7 rate 1/2 convolutional code (rate 1/4 = every chip sent twice).

Written from the open-source dumphfdl by Tomasz Lemiech (SQ5BPF/szpajder), GPL-3.0, whose descrambler, de-interleaver,
Viterbi decoder and frame tables are ported here bit for bit (tests/test_hfdl_fec.py checks them against its code).
Stage 1 of the AndySDR port: this file holds the bit level (symbols -> bytes).  The radio part (channel filter, frame
sync) and the message layers (MPDU / SPDU / LPDU / ACARS) follow in the next stages.
"""
import numpy as np

SYMRATE = 1800
SPS = 3
A_LEN, M1_LEN, M2_LEN, T_LEN = 127, 127, 15, 15
DATA_FRAME_LEN = 30
SINGLE_SLOT_FRAMES, DOUBLE_SLOT_FRAMES = 72, 168
PREKEY_LEN = 448
CARRIER_OFFSET_HZ = 1440
M_BPSK, M_PSK4, M_PSK8 = 1, 2, 3                 # bits per symbol

# frame types by "M shift": (bits per symbol, data frames, code rate (1/n), de-interleaver column shift)
PARAMS = [
    (M_BPSK, SINGLE_SLOT_FRAMES, 4, 17),         # 300 bps, single slot
    (M_BPSK, SINGLE_SLOT_FRAMES, 2, 17),         # 600
    (M_PSK4, SINGLE_SLOT_FRAMES, 2, 17),         # 1200
    (M_PSK8, SINGLE_SLOT_FRAMES, 2, 17),         # 1800
    (M_BPSK, DOUBLE_SLOT_FRAMES, 4, 23),         # 300 bps, double slot
    (M_BPSK, DOUBLE_SLOT_FRAMES, 2, 23),         # 600
    (M_PSK4, DOUBLE_SLOT_FRAMES, 2, 23),         # 1200
    (M_PSK8, DOUBLE_SLOT_FRAMES, 2, 23),         # 1800
]
BIT_RATES = [300, 600, 1200, 1800, 300, 600, 1200, 1800]

# preamble sequences
A_OCTETS = bytes([0b01011011, 0b10111100, 0b01110100, 0b01010111, 0b00000011, 0b11011001, 0b10001001, 0b00111001,
                  0b11110010, 0b00001000, 0b11010101, 0b00110110, 0b10010100, 0b00101100, 0b00110010, 0b11111110])
A_BITS = np.unpackbits(np.frombuffer(A_OCTETS, np.uint8))[:A_LEN]
M1_BITS = np.array([
    0, 1, 1, 1, 0, 1, 1, 0, 1, 1, 1, 1, 0, 1, 0, 0, 0, 1, 0, 1, 1, 0, 0,
    1, 0, 1, 1, 1, 1, 1, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 1, 1, 0, 0, 1, 1, 0, 1, 1,
    0, 0, 0, 1, 1, 1, 0, 0, 1, 1, 1, 0, 1, 0, 1, 1, 1, 0, 0, 0, 0, 1, 0, 0, 1, 1,
    0, 0, 0, 0, 0, 1, 0, 1, 0, 1, 0, 1, 1, 0, 1, 0, 0, 1, 0, 0, 1, 0, 1, 0, 0, 1,
    1, 1, 1, 0, 0, 1, 0, 0, 0, 1, 1, 0, 1, 0, 1, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1], np.uint8)
M_SHIFTS = [72, 82, 113, 123, 61, 103, 93, 9]
M1_SEQ = [np.array([M1_BITS[(s + j) % M1_LEN] for j in range(M1_LEN)], np.uint8) for s in M_SHIFTS]
T_WORD = 0x9AF                                   # training sequence, 15 bits, first sent = MSB
T_BITS = np.array([(T_WORD >> (T_LEN - 1 - i)) & 1 for i in range(T_LEN)], np.uint8)
T_SYMS = {0: 1.0 - 2.0 * T_BITS.astype(float), 1: 2.0 * T_BITS.astype(float) - 1.0}   # by (bitmask & 1)

# the 19 tap pulse (root-Nyquist, 3 samples per symbol) dumphfdl uses as its matched filter
MF_TAPS = np.array([
    -0.0170974647427123, 0.01148231492068473, 0.03138375667422348, 0.009454398851680437,
    -0.04161644170893816, -0.06451564801420356, -0.005495792933327306, 0.1316404671361545,
    0.2759693160697777, 0.3375901874933208, 0.2759693160697777, 0.1316404671361545,
    -0.005495792933327306, -0.06451564801420356, -0.04161644170893816, 0.009454398851680437,
    0.03138375667422348, 0.01148231492068473, -0.0170974647427123])

PSK4_GRAY = [0, 1, 3, 2]                         # symbol number at angle k * 90 deg
PSK8_GRAY = [0, 1, 3, 2, 6, 7, 5, 4]             # symbol number at angle k * 45 deg


# ------------------------------------------------------------------------------------------------------ CRC
def _crc_table():
    t = []
    for i in range(256):
        c = i
        for _ in range(8):
            c = (c >> 1) ^ 0x8408 if c & 1 else c >> 1
        t.append(c)
    return t


_CRC = _crc_table()


def crc16(data, init=0xFFFF):
    """CRC-16/CCITT as dumphfdl's crc16_ccitt() (reflected 0x1021)."""
    c = init
    for b in data:
        c = (c >> 8) ^ _CRC[(c ^ b) & 0xFF]
    return c


def fcs_ok(buf, hdr_len):
    """True when the two octets after the first hdr_len octets are the (little endian) FCS of those octets."""
    if len(buf) < hdr_len + 2:
        return False
    return (buf[hdr_len] | (buf[hdr_len + 1] << 8)) == (crc16(bytes(buf[:hdr_len])) ^ 0xFFFF)


def mpdu_header_len(buf):
    """Length of the MPDU header (without its FCS) or None if the buffer is too short.  Octet 0 bit 0 = MPDU,
    bit 1 = downlink."""
    if not len(buf):
        return None
    if buf[0] & 0x02:                                     # downlink: 6 octets + one length octet per LPDU
        return 6 + ((buf[0] >> 2) & 0xF)
    n = ((buf[0] & 0x70) >> 4) + 1                        # uplink: 2 octets + (aircraft, LPDU count/flags, sizes...) each
    hl = 2
    for _ in range(n):
        if len(buf) < hl + 2:
            return None
        hl += 2 + (buf[hl + 1] >> 4)
    return hl


# ----------------------------------------------------------------------------------------------- descrambler
def _lfsr_bits(n, numbits=15, genpoly=0x4001, init=0x4D4B):
    """The m-sequence liquid-dsp's msequence_advance() produces (same one dumphfdl uses)."""
    mask = (1 << numbits) - 1
    state = init
    out = np.zeros(n, np.uint8)
    for i in range(n):
        fb = bin(state & genpoly).count("1") & 1               # liquid returns the bit it shifts in
        out[i] = fb
        state = ((state << 1) | fb) & mask
    return out


DESCRAMBLER_PERIOD = 120
SCRAMBLE = _lfsr_bits(DESCRAMBLER_PERIOD)        # restarts every 120 data symbols


def scramble_signs(num_symbols):
    """+1 / -1 per data symbol: -1 where the descrambler says 'flip the phase by 180 degrees'."""
    reps = -(-num_symbols // DESCRAMBLER_PERIOD)
    s = np.tile(SCRAMBLE, reps)[:num_symbols]
    return 1.0 - 2.0 * s.astype(float)


# ---------------------------------------------------------------------------------------------- de-interleaver
_PERM = {}
ROWS, POP_ROW_SHIFT = 40, 9


def deinterleave_perm(m1):
    """perm such that  deinterleaved[j] = pushed[perm[j]]  for frame type m1 (port of dumphfdl's table walk)."""
    if m1 in _PERM:
        return _PERM[m1]
    scheme, segs, _rate, shift = PARAMS[m1]
    cols = segs * DATA_FRAME_LEN * scheme // ROWS
    n = cols * ROWS
    table = np.full((ROWS, cols), -1, np.int64)
    row = col = 0
    for i in range(n):                           # push
        table[row, col] = i
        row += 1
        if row == ROWS:
            row = 0
            col += 1
        col -= shift
        if col < 0:
            col += cols
    perm = np.empty(n, np.int64)
    row = col = 0
    for j in range(n):                           # pop
        perm[j] = table[row, col]
        row = (row + POP_ROW_SHIFT) % ROWS
        if row == 0:
            col += 1
    _PERM[m1] = perm
    return perm


# ------------------------------------------------------------------------------------------------ soft demodulator
def _constellation(scheme):
    """(points, bit patterns) of the Gray coded PSK constellation, bit 0 of a pattern = first soft bit (MSB)."""
    if scheme == M_BPSK:
        pts = np.array([1.0, -1.0], complex)
        syms = [0, 1]
    elif scheme == M_PSK4:
        pts = np.exp(2j * np.pi * np.arange(4) / 4)
        syms = PSK4_GRAY
    else:
        pts = np.exp(2j * np.pi * np.arange(8) / 8)
        syms = PSK8_GRAY
    bits = np.array([[(s >> (scheme - 1 - b)) & 1 for b in range(scheme)] for s in syms], np.uint8)
    return pts, bits


_CONST = {s: _constellation(s) for s in (M_BPSK, M_PSK4, M_PSK8)}
_SOFT_GAIN = {M_BPSK: 32.0, M_PSK4: 64.0, M_PSK8: 154.0}


def soft_demod(symbols, scheme):
    """Soft bits (0 = sure 0 ... 255 = sure 1), shape (n * scheme,), first bit of each symbol first.
    Symbols are expected on the unit circle (amplitude normalised) with the phase already corrected."""
    pts, bits = _CONST[scheme]
    s = np.asarray(symbols, complex)
    d2 = np.abs(s[:, None] - pts[None, :]) ** 2                   # (n, points)
    out = np.empty((len(s), scheme), np.float64)
    for b in range(scheme):
        d0 = np.min(np.where(bits[None, :, b] == 0, d2, np.inf), axis=1)
        d1 = np.min(np.where(bits[None, :, b] == 1, d2, np.inf), axis=1)
        out[:, b] = 127.5 - _SOFT_GAIN[scheme] * (d1 - d0)       # bit 0 nearer -> low value
    return np.clip(np.rint(out), 0, 255).astype(np.uint8).reshape(-1)


# ------------------------------------------------------------------------------------------- Viterbi (libfec viterbi27)
V27POLYA, V27POLYB = 0x6D, 0x4F


def _parity(x):
    return bin(x).count("1") & 1


_BT0 = np.array([255 if _parity((2 * i) & V27POLYA) else 0 for i in range(32)], np.int64)
_BT1 = np.array([255 if _parity((2 * i) & V27POLYB) else 0 for i in range(32)], np.int64)
_IDX = np.arange(32)


def viterbi27(soft, nbits):
    """Decode 2*nbits soft symbols (0..255) -> nbits bits, packed MSB first (libfec's behaviour, including that
    the last six decisions are never written, exactly as dumphfdl calls it).  Returns bytes."""
    soft = np.asarray(soft, np.int64)
    dec = np.zeros((nbits + 6, 64), np.uint8)
    old = np.full(64, 63, np.int64)
    old[0] = 0
    for t in range(nbits):
        s0, s1 = int(soft[2 * t]), int(soft[2 * t + 1])
        metric = (_BT0 ^ s0) + (_BT1 ^ s1)
        m0 = old[:32] + metric
        m1 = old[32:] + (510 - metric)
        d_a = m0 > m1
        new = np.empty(64, np.int64)
        new[0::2] = np.where(d_a, m1, m0)
        adj = metric + metric - 510
        m0b = m0 - adj
        m1b = m1 + adj
        d_b = m0b > m1b
        new[1::2] = np.where(d_b, m1b, m0b)
        dec[t, 0::2] = d_a
        dec[t, 1::2] = d_b
        old = new
    data = bytearray((nbits + 7) // 8)
    endstate = 0
    n = nbits
    while n:
        n -= 1
        k = int(dec[n + 6, endstate >> 2]) if n + 6 < nbits + 6 else 0
        endstate = (endstate >> 1) | (k << 7)
        data[n >> 3] = endstate & 0xFF
    return bytes(data)


_REV = bytes(int("{:08b}".format(i)[::-1], 2) for i in range(256))


def reverse_bits(b):
    return b.translate(_REV)


# ----------------------------------------------------------------------------------------------------- frame data
def decode_user_data(symbols, m1, inverted=False):
    """The data symbols of one frame (after equalisation / carrier recovery, unit amplitude) -> PDU bytes.
    `inverted` = the sync found the carrier 180 degrees out (bitmask & 1 in dumphfdl)."""
    scheme, segs, rate, _shift = PARAMS[m1]
    n = segs * DATA_FRAME_LEN
    s = np.asarray(symbols, complex)
    if len(s) != n:
        raise ValueError("frame type %d needs %d data symbols, got %d" % (m1, n, len(s)))
    s = s * scramble_signs(n) * (-1.0 if inverted else 1.0)
    soft = soft_demod(s, scheme)
    soft = soft[deinterleave_perm(m1)]
    if rate == 4:                                                 # every chip was sent twice: take the mean
        a, b = soft[0::2].astype(np.int64), soft[1::2].astype(np.int64)
        soft = ((a & b) + ((a ^ b) >> 1)).astype(np.uint8)
    nbits = len(soft) // 2
    return reverse_bits(viterbi27(soft, nbits))
