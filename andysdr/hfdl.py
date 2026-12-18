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
import time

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


# ================================================================================================ radio part
# Input: complex samples at 3 per symbol (5400 Hz), already through the matched filter, signal centred on 0 Hz.
# 1. find the two A sequences with a *differential* correlator (immune to carrier frequency and phase),
# 2. refine timing and frequency on the known A1 / A2 symbols, 3. identify M1, 4. take a complex gain from every known
# block (A1 A2 M1 and all the T training sequences), interpolate it over the data symbols, 5. hand them to decode_user_data.
A_SYM = 1.0 - 2.0 * A_BITS.astype(float)
_DIFF = A_SYM[1:] * A_SYM[:-1]                               # 126 values +-1
M1_SYM = [1.0 - 2.0 * s.astype(float) for s in M1_SEQ]
PREAMBLE_SYMS = 2 * A_LEN + M1_LEN + M2_LEN + 9 * T_LEN       # 531: A1 A2 M1 M2 9 x T
T0_SYM = T_SYMS[0]
SYNC_THRESHOLD = 0.35
M1_THRESHOLD = 0.30


def frame_symbols_total(m1):
    return PREAMBLE_SYMS + PARAMS[m1][1] * (DATA_FRAME_LEN + T_LEN)


def _interp(y, t):
    """Cubic (Lagrange) interpolation of the complex array y at fractional positions t."""
    i = np.floor(t).astype(np.int64)
    mu = t - i
    c0 = -mu * (mu - 1) * (mu - 2) / 6.0
    c1 = (mu + 1) * (mu - 1) * (mu - 2) / 2.0
    c2 = -(mu + 1) * mu * (mu - 2) / 2.0
    c3 = (mu + 1) * mu * (mu - 1) / 6.0
    return c0 * y[i - 1] + c1 * y[i] + c2 * y[i + 1] + c3 * y[i + 2]


def sync_metric(y):
    """Differential correlation of the A1+A2 pair at every sample.  Returns rho (0..1) and the complex sum, both
    indexed by the sample where A1 starts (same length as y, zero padded)."""
    from scipy import signal
    n = len(y)
    rho = np.zeros(n)
    cplx = np.zeros(n, complex)
    for p in range(3):
        s = y[p::3]
        if len(s) < 2 * A_LEN + 4:
            continue
        z = s[1:] * np.conj(s[:-1])
        c = signal.fftconvolve(z, _DIFF[::-1], mode="valid")
        e = signal.fftconvolve(np.abs(z), np.ones(A_LEN - 1), mode="valid")
        m = len(c) - A_LEN
        if m <= 0:
            continue
        cs = c[:m] + c[A_LEN:A_LEN + m]
        es = e[:m] + e[A_LEN:A_LEN + m]
        idx = 3 * np.arange(m) + p
        rho[idx] = np.abs(cs) / np.maximum(es, 1e-12)
        cplx[idx] = cs
    return rho, cplx


class Frame:
    """One decoded (or failed) frame."""
    __slots__ = ("m1", "pdu", "crc_ok", "freq_hz", "snr_db", "train_err", "start", "kind", "length")

    def __repr__(self):
        return "Frame(m1=%s %s bps crc_ok=%s snr=%.1f dB freq=%+.1f Hz)" % (
            self.m1, BIT_RATES[self.m1] if self.m1 is not None else "?", self.crc_ok, self.snr_db, self.freq_hz)


def pdu_check(pdu):
    """(kind, ok): MPDU header FCS (the SPDU check comes with the message layer)."""
    if not len(pdu):
        return "", False
    if pdu[0] & 1:
        hl = mpdu_header_len(pdu)
        return "MPDU", bool(hl) and fcs_ok(pdu, hl)
    return "SPDU", len(pdu) >= 66 and fcs_ok(pdu, 64)


class HfdlPhy:
    def __init__(self, on_frame=None):
        self.on_frame = on_frame
        self.y = np.zeros(0, complex)
        self.base = 0                    # absolute index of y[0]
        self.scan = 0                    # absolute index to start looking for A1 from
        self.found = 0                   # sync peaks examined
        self.rho_hist = []               # best A1+A2 sync score of each recent look (about 40 s)
        self.m1_ok = 0
        self.frames = 0
        self.good = 0

    # --------------------------------------------------------------------------------------------- streaming
    def process(self, y):
        self.y = np.concatenate((self.y, np.asarray(y, complex)))
        out = []
        while True:
            r = self._next()
            if r is None:
                break
            if r is False:                 # need more samples
                break
            if isinstance(r, Frame):
                out.append(r)
        keep = max(0, self.scan - self.base - 3 * 200)
        if keep > 20000:
            self.y = self.y[keep:]
            self.base += keep
        return out

    def _next(self):
        """Handle the next sync candidate.  Returns a Frame, True (candidate rejected, go on), False (wait for more
        data) or None (nothing left to look at)."""
        lo = self.scan - self.base
        seg = self.y[lo:]
        if len(seg) < 3 * (PREAMBLE_SYMS + 20):
            return None
        rho, cplx = sync_metric(seg[:len(seg)])
        valid = len(seg) - 3 * (2 * A_LEN + 8)
        rho[max(valid, 0):] = 0
        cand = int(np.argmax(rho))
        self.rho_hist.append(float(rho[cand]))
        if len(self.rho_hist) > 100:
            del self.rho_hist[:-100]
        if rho[cand] < SYNC_THRESHOLD:
            self.scan = self.base + lo + max(valid, 0) - 3 * 8
            return None
        # local maximum refinement: take the strongest within +-1 symbol
        a = max(0, cand - 4)
        cand = a + int(np.argmax(rho[a:cand + 5]))
        t0 = lo + cand                          # index in self.y
        self.found += 1
        res = self._frame_at(t0, cplx[cand])
        if res is False:
            self.scan = self.base + t0 - 6
            return False
        if res is None:
            self.scan = self.base + t0 + 3 * (A_LEN + 10)
            return True
        self.scan = self.base + int(t0) + res.length - 6
        return res

    # --------------------------------------------------------------------------------------------- one frame
    def _frame_at(self, t0, c_diff):
        y = self.y
        dphi = float(np.angle(c_diff))                    # carrier rotation per symbol from the differential peak
        need = 3 * (PREAMBLE_SYMS + 6)
        if t0 + need > len(y) or t0 < 3:
            return False
        # ---- timing: coherent A1/A2 correlation on a grid of fractional offsets around the differential peak
        i2 = np.arange(2 * A_LEN)
        a2 = np.concatenate((A_SYM, A_SYM))
        rot = np.exp(-1j * dphi * i2)
        best, best_off = -1.0, 0.0
        for off in np.arange(-1.75, 1.76, 0.25):
            u = _interp(y, t0 + off + 3.0 * i2) * rot
            g1 = abs(np.sum(u[:A_LEN] * a2[:A_LEN])) + abs(np.sum(u[A_LEN:] * a2[A_LEN:]))
            if g1 > best:
                best, best_off = g1, off
        t0 = t0 + best_off
        # ---- frequency refinement from the phase step between the two A blocks
        u = _interp(y, t0 + 3.0 * i2)
        g1 = np.sum(u[:A_LEN] * rot[:A_LEN] * A_SYM)
        g2 = np.sum(u[A_LEN:] * rot[A_LEN:] * A_SYM)
        dphi += float(np.angle(g2 * np.conj(g1))) / A_LEN
        # ---- all preamble symbols up to the end of the training sequences
        n = PREAMBLE_SYMS
        t_idx = np.arange(n)
        u = _interp(y, t0 + 3.0 * t_idx)
        u = u * np.exp(-1j * dphi * t_idx)
        # ---- M1: which of the eight frame types?
        g1 = np.sum(u[:A_LEN] * A_SYM)
        g2 = np.sum(u[A_LEN:2 * A_LEN] * A_SYM)
        ph1 = np.angle(g1)
        slope = float(np.angle(g2 * np.conj(g1))) / A_LEN
        k = np.arange(M1_LEN)
        m1_idx = 2 * A_LEN + k
        ref = np.exp(-1j * (ph1 + slope * (m1_idx - (A_LEN - 1) / 2.0)))
        um = u[m1_idx] * ref
        norm = float(np.sum(np.abs(um))) + 1e-12
        cm = [abs(np.sum(um * M1_SYM[j])) / norm for j in range(8)]
        m1 = int(np.argmax(cm))
        if cm[m1] < M1_THRESHOLD:
            return None
        self.m1_ok += 1
        total = frame_symbols_total(m1)
        if t0 + 3 * (total + 6) > len(y):
            return False
        f = Frame()
        f.m1, f.start = m1, self.base + int(t0)
        # ---- everything: symbols, carrier from the known blocks
        t_idx = np.arange(total)
        u = _interp(y, t0 + 3.0 * t_idx) * np.exp(-1j * dphi * t_idx)
        known = [(0, A_LEN, A_SYM), (A_LEN, A_LEN, A_SYM), (2 * A_LEN, M1_LEN, M1_SYM[m1])]
        for kk in range(9):
            known.append((2 * A_LEN + M1_LEN + M2_LEN + kk * T_LEN, T_LEN, T0_SYM))
        data_pos = []
        pos = PREAMBLE_SYMS
        for j in range(PARAMS[m1][1]):
            data_pos.append(pos)
            known.append((pos + DATA_FRAME_LEN, T_LEN, T0_SYM))
            pos += DATA_FRAME_LEN + T_LEN
        cen = np.array([s + (ln - 1) / 2.0 for s, ln, _ in known])
        g = np.array([np.sum(u[s:s + ln] * np.conj(sym.astype(complex))) / ln for s, ln, sym in known])
        order = np.argsort(cen)
        cen, g = cen[order], g[order]
        ph = np.unwrap(np.angle(g))
        mag = np.abs(g)
        d_idx = np.concatenate([np.arange(p, p + DATA_FRAME_LEN) for p in data_pos])
        gp = np.interp(d_idx, cen, ph)
        gm = np.interp(d_idx, cen, mag)
        data = u[d_idx] / np.maximum(gm, 1e-9) * np.exp(-1j * gp)
        # quality: error on the T training blocks
        tb = [(s, ln, sym) for s, ln, sym in known if ln == T_LEN]
        err = []
        bad = 0
        for s, ln, sym in tb:
            gi = np.interp(s + (ln - 1) / 2.0, cen, ph)
            gmi = np.interp(s + (ln - 1) / 2.0, cen, mag)
            r = u[s:s + ln] / max(gmi, 1e-9) * np.exp(-1j * gi)
            err.append(np.mean(np.abs(r - sym) ** 2))
            bad += int(np.sum(np.real(r) * sym < 0))
        f.snr_db = float(-10 * np.log10(max(np.mean(err), 1e-6)))
        f.train_err = bad / float(len(tb) * T_LEN)
        f.freq_hz = dphi * SYMRATE / (2 * np.pi)
        pdu = decode_user_data(data, m1)
        f.pdu = pdu
        f.kind, f.crc_ok = pdu_check(pdu)
        self.frames += 1
        if f.crc_ok:
            self.good += 1
        f.length = 3 * total
        if self.on_frame:
            self.on_frame(f)
        return f


# ================================================================================================ wideband front end
IF_RATE = 240000
CARRIER_OFFSET_HZ_ = 1440


def band_groups(span_khz=165):
    """Split the assigned HFDL frequencies into groups that fit the receiver's 240 kS/s window.
    [{"center_hz": VFO frequency to tune to, "freqs": [kHz...], "label": "8 MHz (13)"}]"""
    from .hfdl_systable import all_frequencies
    freqs = sorted(all_frequencies())
    groups, cur = [], [freqs[0]]
    for f in freqs[1:]:
        if f - cur[0] > span_khz:
            groups.append(cur)
            cur = [f]
        else:
            cur.append(f)
    groups.append(cur)
    out = []
    for g in groups:
        centre = int((g[0] + g[-1]) * 500 + CARRIER_OFFSET_HZ)       # kHz -> Hz, middle of the signals (they sit 1.44 kHz up)
        out.append({"center_hz": centre, "freqs": [int(f) for f in g],
                    "label": "%g MHz (%d ch)" % (round(centre / 1e6, 1), len(g))})
    return out


def group_order(groups, hour_utc):
    """Group indices, most promising first for this time of day (UK: low bands at night, higher ones by day)."""
    import math
    day = max(0.0, math.sin(math.pi * (hour_utc - 6) / 14.0)) if 6 <= hour_utc <= 20 else 0.0
    want = 5.0 + 9.0 * day                                            # MHz
    return sorted(range(len(groups)), key=lambda i: abs(math.log(groups[i]["center_hz"] / 1e6 / want)))


class _Chan:
    def __init__(self, khz, on_frame):
        self.khz = khz
        self.phy = HfdlPhy(on_frame=on_frame)
        self.zi = np.zeros(len(MF_TAPS) - 1, complex)
        self.level = 0.0
        self.hist = []                   # recent block levels (linear power), about 40 s
        self.frames = 0
        self.good = 0
        self.snr = None
        self.last = 0.0


class HfdlBand:
    """Reads every HFDL channel inside the receiver's 240 kS/s window at once.

    An FFT channelizer cuts each channel out (centre 1.44 kHz above the assigned frequency, 5.4 kS/s), the matched
    filter and HfdlPhy do the rest, and hfdl_msg turns good PDUs into messages."""
    NFFT = 128000                        # 0.533 s of input per block ...
    ADV = 96000                          # ... of which 0.4 s is new
    K = 2880                             # channel samples out of one block (5400 / 240000 * NFFT)
    KADV = 2160
    MARGIN = 360                         # channel samples thrown away at each end (overlap save)

    def __init__(self, on_message=None, on_status=None):
        from .hfdl_msg import Hfdl
        self.on_message, self.on_status = on_message, on_status
        self.msg = Hfdl()
        self.center = 0
        self.ch = {}
        self.buf = np.zeros(0, np.complex64)
        self.sync = 0
        self.frames = 0
        self.good = 0
        self.bad = 0
        self.last_status = 0.0
        j = np.arange(self.K) - self.K // 2
        f = j * (5400.0 / self.K)
        w = np.ones(self.K)
        edge = np.abs(f)
        w[edge > 1700] = 0.0
        m = (edge > 1300) & (edge <= 1700)
        w[m] = 0.5 * (1 + np.cos(np.pi * (edge[m] - 1300) / 400.0))
        self.win = w
        self.t0 = time.time()

    def set_channels(self, center_hz, freqs_khz):
        """Receiver now centred on center_hz; decode these assigned frequencies (kHz).  Keeps the state of channels that stay."""
        self.center = int(center_hz)
        keep = {}
        for k in freqs_khz:
            keep[k] = self.ch.get(k) or _Chan(k, lambda fr, k=k: self._frame(k, fr))
        if set(keep) != set(self.ch) or True:
            self.buf = np.zeros(0, np.complex64)             # a new centre makes the old samples useless
            for c in keep.values():
                c.zi[:] = 0
                c.phy = HfdlPhy(on_frame=lambda fr, k=c.khz: self._frame(k, fr))
        self.ch = keep

    # ------------------------------------------------------------------------------------------------ input
    def process(self, iq):
        x = np.asarray(iq, np.complex64)
        if not len(x) or not self.ch:
            return
        self.in_p = 0.9 * getattr(self, "in_p", 0.0) + 0.1 * float(np.mean(np.abs(x) ** 2))
        self.buf = np.concatenate((self.buf, x))
        while len(self.buf) >= self.NFFT:
            self._block(self.buf[:self.NFFT])
            self.buf = self.buf[self.ADV:]
        now = time.time()
        if self.on_status and now - self.last_status > 1.0:
            self.last_status = now
            self.on_status(self.status())

    def _block(self, x):
        X = np.fft.fft(x)
        K = self.K
        for khz, c in self.ch.items():
            fc = khz * 1000.0 - self.center + CARRIER_OFFSET_HZ
            kc = int(round(fc * self.NFFT / IF_RATE))
            idx = (kc - K // 2 + np.arange(K)) % self.NFFT
            y = np.fft.ifft(np.fft.ifftshift(X[idx] * self.win)) * (K / self.NFFT)
            y = y[self.MARGIN:self.MARGIN + self.KADV]
            p = float(np.mean(np.abs(y) ** 2))
            c.level = 0.7 * c.level + 0.3 * p
            c.hist.append(p)
            if len(c.hist) > 100:
                del c.hist[:-100]
            ym, c.zi = signal_lfilter(MF_TAPS, y, c.zi)
            c.phy.process(ym)
    
    def _frame(self, khz, fr):
        c = self.ch.get(khz)
        self.frames += 1
        if c:
            c.frames += 1
        if not fr.crc_ok:
            self.bad += 1
            return
        self.good += 1
        self.last_status = 0.0                  # tell the screen about it on the next block
        if c:
            c.good += 1
            c.snr = fr.snr_db
            c.last = time.time()
        msgs = self.msg.decode(fr.pdu, khz)
        for m in msgs:
            m["bps"] = BIT_RATES[fr.m1]
            m["snr"] = round(fr.snr_db, 1)
            m["slot"] = "double" if PARAMS[fr.m1][1] > 100 else "single"
            m["off_hz"] = round(fr.freq_hz, 1)
        if msgs and self.on_message:
            self.on_message(msgs)

    def status(self):
        per = []
        for khz, c in sorted(self.ch.items()):
            h = np.array(c.hist) if c.hist else np.array([1e-12])
            floor = float(np.percentile(h, 10)) + 1e-12
            peak = float(h.max()) + 1e-12
            rh = c.phy.rho_hist
            per.append({"khz": khz, "gs": _gs_names(khz), "level_db": round(float(10 * np.log10(c.level + 1e-12)), 1),
                        "floor_db": round(float(10 * np.log10(floor)), 1), "burst_db": round(float(10 * np.log10(peak / floor)), 1),
                        "rho": round(max(rh), 2) if rh else 0.0, "frames": c.frames, "good": c.good,
                        "snr": None if c.snr is None else round(c.snr, 1), "ago": None if not c.last else round(time.time() - c.last)})
        floors = [p["floor_db"] for p in per]
        return {"center_hz": self.center, "channels": len(self.ch), "sync": sum(c.phy.found for c in self.ch.values()),
                "frames": self.frames, "good": self.good, "bad": self.bad, "msgs": dict(self.msg.stats),
                "in_db": round(float(10 * np.log10(getattr(self, "in_p", 0.0) + 1e-12)), 1),
                "floor_db": round(float(np.median(floors)), 1) if floors else None,
                "need_rho": SYNC_THRESHOLD, "per": per}


def _gs_names(khz):
    """Short names of the ground stations that use this assigned frequency, e.g. "Shannon, Reykjavik"."""
    from .hfdl_systable import STATIONS, all_frequencies
    ids = all_frequencies().get(int(khz), [])
    return ", ".join(STATIONS[i][0].split(",")[0] for i in ids if i in STATIONS)


def signal_lfilter(taps, y, zi):
    from scipy import signal
    return signal.lfilter(taps, 1.0, y, zi=zi)
