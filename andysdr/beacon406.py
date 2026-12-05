"""COSPAS-SARSAT 406 MHz distress beacons (EPIRB / ELT / PLB): finds the half-second bursts anywhere in
406.020-406.045 MHz and decodes them.

Signal: an unmodulated carrier for 160 ms, then 400 bit/s biphase-L data phase-modulated +/-1.1 rad: 15 bits of
1s (bit sync), a 9-bit frame sync (000101111 normal, 011010000 self-test) and 88 (short) or 120 (long) message bits.
Shown: the 15-hex beacon ID, country, beacon type, self-test or not, and for the standard location protocols a coarse
position (1/4 degree, about +/-15 km).  BCH error checks say whether the message came through intact.

UK law: you may receive these, but must not pass on what you hear.  A real (non-test) distress with a position: call
999 and ask for the Coastguard.
"""
import time

import numpy as np

RATE = 48000                     # the 48 kHz I/Q AndySDR gives decoders, centred on the tuned frequency
CENTRE = 406032500               # tune here: 406.0325 MHz covers 406.020-406.045 MHz
BIT = 400.0
SYNC_N = "111111111111111000101111"
SYNC_T = "111111111111111011010000"
G1 = int("1001101101100111100011", 2)          # BCH(82,61) generator, PDF-1
G2 = int("1010100111001", 2)                   # BCH(38,26) generator, PDF-2

MID = {232: "United Kingdom", 233: "United Kingdom", 234: "United Kingdom", 235: "United Kingdom", 250: "Ireland",
       226: "France", 227: "France", 228: "France", 211: "Germany", 218: "Germany", 244: "Netherlands", 245: "Netherlands",
       246: "Netherlands", 205: "Belgium", 219: "Denmark", 220: "Denmark", 257: "Norway", 258: "Norway", 259: "Norway",
       265: "Sweden", 266: "Sweden", 230: "Finland", 224: "Spain", 225: "Spain", 247: "Italy", 263: "Portugal",
       237: "Greece", 239: "Greece", 240: "Greece", 241: "Greece", 209: "Cyprus", 210: "Cyprus", 212: "Cyprus",
       229: "Malta", 248: "Malta", 249: "Malta", 256: "Malta", 236: "Gibraltar", 338: "USA", 366: "USA", 367: "USA",
       368: "USA", 369: "USA", 316: "Canada", 503: "Australia", 512: "New Zealand", 273: "Russia", 412: "China",
       431: "Japan", 432: "Japan", 538: "Marshall Islands", 636: "Liberia", 351: "Panama", 352: "Panama", 353: "Panama",
       354: "Panama", 355: "Panama", 356: "Panama", 357: "Panama", 370: "Panama", 371: "Panama", 372: "Panama",
       373: "Panama", 477: "Hong Kong", 563: "Singapore", 564: "Singapore", 565: "Singapore", 566: "Singapore"}
LOC_PROTO = {0b0010: "EPIRB (MMSI)", 0b0011: "ELT (24-bit address)", 0b0100: "ELT (serial)", 0b0101: "ELT (operator)",
             0b0110: "EPIRB (serial)", 0b0111: "PLB (serial)", 0b1100: "Ship security", 0b1110: "Test (standard location)"}
USER_PROTO = {0b010: "EPIRB (maritime)", 0b110: "EPIRB (radio callsign)", 0b001: "ELT (aviation)", 0b011: "Serial",
              0b000: "Orbitography", 0b111: "Test", 0b100: "National", 0b101: "Spare"}


def bch_ok(bits, g, nk):
    """bits: string of 0/1 (data + check bits); True if the remainder by the generator is zero."""
    v = int(bits, 2)
    deg = g.bit_length() - 1
    for i in range(len(bits) - 1, deg - 1, -1):
        if v >> i & 1:
            v ^= g << (i - deg)
    return v == 0


def parse(msg, test):
    """msg: bits 25.. of the frame as a 0/1 string (88 or 120 long)."""
    b = lambda a, z: msg[a - 25:z - 24]                  # bits a..z, numbered as in C/S T.001
    long_msg = msg[0] == "1"
    proto_flag = msg[1]
    country = int(b(27, 36), 2)
    idbits = b(26, 85)
    if proto_flag == "0" and int(b(37, 40), 2) in LOC_PROTO:   # the ID uses the 'no position' default bits
        idbits = idbits[:39] + "011111111101111111111"
    hexid = "%015X" % int(idbits, 2)
    out = {"hex": hexid, "country": MID.get(country, f"MID {country}"), "mid": country, "long": long_msg,
           "selftest": test, "ok1": bch_ok(b(25, 106), G1, 61)}
    if long_msg and len(msg) >= 120:
        out["ok2"] = bch_ok(b(107, 144), G2, 26)
    if proto_flag == "1":                                 # user protocols
        out["type"] = USER_PROTO.get(int(b(37, 39), 2), "user protocol")
    else:
        code = int(b(37, 40), 2)
        out["type"] = LOC_PROTO.get(code, f"location protocol {code}")
        if long_msg and code in LOC_PROTO:                 # coarse position, 1/4 degree
            lat = int(b(66, 74), 2) / 4.0
            lon = int(b(76, 85), 2) / 4.0
            default = b(65, 85) == "011111111101111111111"
            if not default and lat <= 90 and lon <= 180:
                out["lat"] = -lat if b(65, 65) == "1" else lat
                out["lon"] = -lon if b(75, 75) == "1" else lon
    return out


def demod(iq):
    """One burst of 48 kHz complex samples starting near the carrier -> (frame bits string, test flag) or None."""
    n0 = int(0.05 * RATE)                                  # the start of a capture is always the carrier
    if len(iq) < int(0.45 * RATE):
        return None
    seg = iq[:n0]
    sp = np.abs(np.fft.fft(seg * np.hanning(len(seg)), 1 << 16))
    f = np.fft.fftfreq(1 << 16, 1 / RATE)[np.argmax(sp)]
    t = np.arange(len(iq)) / RATE
    z = iq * np.exp(-2j * np.pi * f * t)
    c = z[:n0]
    # fine frequency from the phase step between the two halves of the carrier, then its phase
    h = len(c) // 2
    df = np.angle(np.sum(c[h:] * np.conj(c[:h]))) / (2 * np.pi * h / RATE)
    z = z * np.exp(-2j * np.pi * df * t)
    z = z * np.exp(-1j * np.angle(np.sum(z[:n0])))
    p = np.imag(z) / (np.abs(z) + 1e-9)                    # sin(phase): + for +1.1 rad, - for -1.1 rad
    spb = RATE / BIT
    start = 0
    best_off, best_m, best_bits = 0, -1.0, ""
    for off in range(0, int(spb), 6):
        bits, m = [], 0.0
        i = start + off
        while i + spb < len(p) and len(bits) < 240:
            a = p[int(i):int(i + spb / 2)].sum()
            c = p[int(i + spb / 2):int(i + spb)].sum()
            bits.append("1" if a > c else "0")
            m += abs(a - c)
            i += spb
        if m > best_m:
            best_off, best_m, best_bits = off, m, "".join(bits)
    best = None
    s = best_bits
    for sync, test in ((SYNC_N, False), (SYNC_T, True)):
        for ss in (s, s.translate(str.maketrans("01", "10"))):
            j = ss.find(sync)
            if j >= 0 and len(ss) >= j + 24 + 88 and (best is None or j < best[2]):
                msg = ss[j + 24:j + 24 + 120] if ss[j + 24] == "1" else ss[j + 24:j + 24 + 88]
                best = (msg, test, j)
    return None if best is None else (best[0], best[1])


class Beacon406Decoder:
    """Feed 48 kHz I/Q (centred on 406.0325 MHz); on_beacon(dict) once per burst decoded."""

    def __init__(self, on_beacon=None, on_log=None, centre=CENTRE):
        self.on_beacon = on_beacon or (lambda d: None)
        self.log = on_log or (lambda s: None)
        self.centre = centre
        self.buf = np.zeros(0, np.complex64)
        self.noise = None
        self.capture = None
        self.seen = {}
        self.fails = 0                   # bursts heard but not decoded (kept silent; shown in status only)
        self.decoded = 0
        self._last_try = 0.0
        self._hits = 0                   # consecutive windows with an in-band carrier (to spot a continuous signal)
        self._mute_until = 0.0           # stop trying for a while after a continuous carrier or a run of failures

    def process(self, iq):
        iq = np.asarray(iq, np.complex64)
        if self.capture is not None:
            self.capture = np.concatenate([self.capture, iq])
            if len(self.capture) >= int(0.66 * RATE):
                self._burst(self.capture)
                self.capture = None
            return
        now = time.time()
        self.buf = np.concatenate([self.buf, iq])[-int(0.05 * RATE) * 4:]
        n = int(0.02 * RATE)
        if len(self.buf) < n:
            return
        x = self.buf[-n:]
        sp = np.abs(np.fft.fft(x * np.hanning(n))) ** 2
        peak, med = float(sp.max()), float(np.median(sp)) + 1e-20
        if self.noise is None:
            self.noise = med
        self.noise = 0.98 * self.noise + 0.02 * med
        strong = peak > 300 * self.noise                   # a carrier ~25 dB over the noise
        if not strong:
            self._hits = 0
            return
        self._hits += 1
        # a real beacon is a ~0.5 s burst then silence.  A signal that stays strong for seconds is a continuous carrier
        # (a birdie or another service), not a beacon: stop trying for a minute instead of re-capturing it forever.
        if self._hits > 60:                                # ~1.2 s of unbroken carrier
            self._mute_until = now + 60
            self._hits = 0
            return
        if now < self._mute_until or now - self._last_try < 1.5:
            return
        self._last_try = now
        self.capture = self.buf[-n:].copy()
        self.buf = np.zeros(0, np.complex64)

    def _burst(self, iq):
        try:
            r = demod(iq)
        except Exception:                                  # noqa: BLE001
            self.fails += 1
            return
        if not r:
            self.fails += 1                                # stay silent: only a decoded beacon is worth the log
            return
        d = parse(*r)
        self.decoded += 1
        d["t"] = time.time()
        sp = np.abs(np.fft.fft(iq[: int(0.12 * RATE)], 1 << 14))
        d["freq"] = int(self.centre + np.fft.fftfreq(1 << 14, 1 / RATE)[np.argmax(sp)])
        key = d["hex"]
        last = self.seen.get(key)
        self.seen[key] = d["t"]
        d["repeat"] = bool(last and d["t"] - last < 600)
        self.on_beacon(d)
