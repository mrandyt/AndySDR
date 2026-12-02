"""MPT1327 trunked radio: decodes the control channel of a UK MPT1327 system (still used by some fleets, taxis,
utilities and councils; sub-bands around 176.5-184.5 and 201.5-207.5 MHz, also 162.5 and 420-440 MHz).

The control channel carries 1200 bit/s FFSK (1200 Hz = 1, 1800 Hz = 0) on an NFM carrier.  Messages are 64-bit
codewords: 48 information bits and 16 check bits.  Every radio and group has a 20-bit address, a prefix (0-127) and an
ident (1-8100), shown here as PREFIX/IDENT.  The useful messages are GTC ("go to traffic channel": a call between
two addresses is set up on channel N), the acknowledgements and the Ahoy availability checks; the Aloha invitations
that fill every slot only show that the control channel is there.

The codeword check and the message table come from osmocom-analog's MPT1327 code,
(C) 2021 by Andreas Eversberg <jolly@eversberg.eu>, GNU GPL version 3 or later - AndySDR is GPL-3.0-or-later too.
"""
import numpy as np
from scipy import signal

FS_IN, FS = 48000, 9600
SPB = 8                             # samples per bit at 9600 Hz
MASK64 = (1 << 64) - 1
SYNC, SYNT = 0xC4D7, 0x3B28         # control channel / traffic channel sync words
REPEAT_S = 10.0                     # the same codeword again within this time is not reported again

MESSAGES = {
    (0, 0, 0): ('ALH', 'Aloha: Any single codeword message invited'),
    (0, 0, 1): ('ALHS', 'Aloha: Messages invited, except RQD'),
    (0, 0, 2): ('ALHD', 'Aloha: Messages invited, except RQS'),
    (0, 0, 3): ('ALHE', 'Aloha: Emergency requests (RQE) only invited'),
    (0, 0, 4): ('ALHR', 'Aloha: Registration (RQR) or emergency requests (RQE) invited'),
    (0, 0, 5): ('ALHX', 'Aloha: Messages invited, except RQR'),
    (0, 0, 6): ('ALHF', 'Aloha: Fall-back mode'),
    (0, 1, 0): ('ACK', 'Ack: General acknowledgement'),
    (0, 1, 1): ('ACKI', 'Ack: Intermediate acknowledgement, more signalling to follow'),
    (0, 1, 2): ('ACKQ', 'Ack: Acknowledge, call queued'),
    (0, 1, 3): ('ACKX', 'Ack: Acknowledge, message rejected'),
    (0, 1, 4): ('ACKV', 'Ack: Acknowledge, called unit unavailable'),
    (0, 1, 5): ('ACKE', 'Ack: Acknowledge emergency call'),
    (0, 1, 6): ('ACKT', 'Ack: Acknowledge, try on given address'),
    (0, 1, 7): ('ACKB', 'Ack: Acknowledge, call-back, or negative acknowledgement'),
    (0, 2, 0): ('AHY', 'Ahoy: General availability check'),
    (0, 2, 1): ('AHYSpare', 'Ahoy: Spare for customisation'),
    (0, 2, 2): ('AHYX', 'Ahoy: Cancel alert/waiting state'),
    (0, 2, 5): ('AHYP', 'Ahoy: Called Unit Presence Monitoring'),
    (0, 2, 6): ('AHYQ', 'Ahoy: Status message'),
    (0, 2, 7): ('AHYC', 'Ahoy: Short data invitation'),
    (0, 3, 1): ('MAINT', 'Misc: Call maintenance message'),
    (0, 3, 3): ('MOVE', 'Misc: Move to specified control channel'),
}


def checkbits(w):
    """The 16 check bits a 64-bit codeword should end with (15 CRC bits and an even parity bit)."""
    check, parity = 0, 0
    for b in range(48):
        bit = (w >> (63 - b)) & 1
        parity ^= bit
        if bit != (check >> 15):
            check ^= 0x6815
        check = (check << 1) & 0xFFFF
    check ^= 0x0002
    for b in range(1, 16):
        parity ^= (check >> b) & 1
    return check ^ parity


def valid(w):
    return checkbits(w) == (w & 0xFFFF)


def parse(w):
    """An address codeword -> dict, or None for a data codeword."""
    if not (w >> 63) & 1:
        return None
    pfix, ident1 = (w >> 56) & 0x7F, (w >> 43) & 0x1FFF
    if not (w >> 42) & 1:
        return {"msg": "GTC", "desc": "Go to traffic channel", "pfix": pfix, "ident1": ident1,
                "chan": (w >> 31) & 0x3FF, "ident2": (w >> 18) & 0x1FFF}
    cat, typ, func = (w >> 39) & 7, (w >> 37) & 3, (w >> 34) & 7
    short, desc = MESSAGES.get((cat, typ, func), (f"CAT{cat}", f"Category {cat} message"))
    d = {"msg": short, "desc": desc, "pfix": pfix, "ident1": ident1}
    if cat == 0 and typ in (1, 2):
        d["ident2"] = (w >> 21) & 0x1FFF
    if short == "MAINT":
        d["chan"] = (w >> 24) & 0x3FF
    return d


def addr(pfix, ident):
    return f"{pfix}/{ident}"


class Mpt1327:
    def __init__(self, clock=None):
        import time
        self.clock = clock or time.time
        self.sos = signal.butter(6, 3000, "lowpass", fs=FS_IN, output="sos")
        self.reset()

    def reset(self):
        self.zi = signal.sosfilt_zi(self.sos) * 0
        self.dphase = 0
        self.k = 0                        # sample index at 9600 Hz (tone phase)
        self.tail = np.zeros(0, dtype=complex), np.zeros(0, dtype=complex)
        self.d = np.zeros(0)              # tone difference, one value per sample
        self.pos = SPB - 1                # where the next bit is read in self.d
        self.w = 0                        # the last 64 bits
        self.nbits = 0
        self.ok_at = []                   # bit numbers where a valid codeword ended
        self.seen = {}                    # codeword -> when reported
        self.control_t = 0.0              # when an Aloha (control channel) was last heard
        self.messages = 0
        self._sync_at = -999

    def feed(self, audio48):
        """NFM audio at 48 kHz.  Returns the new messages (dicts)."""
        y, self.zi = signal.sosfilt(self.sos, np.asarray(audio48, dtype=np.float64), zi=self.zi)
        step = FS_IN // FS
        x = y[(-self.dphase) % step::step]
        self.dphase = (self.dphase + len(audio48)) % step
        n = self.k + np.arange(len(x))
        self.k += len(x)
        a = x * np.exp(-2j * np.pi * 1200 / FS * (n % FS))
        b = x * np.exp(-2j * np.pi * 1800 / FS * (n % FS))
        a = np.concatenate((self.tail[0], a))
        b = np.concatenate((self.tail[1], b))
        self.tail = a[-(SPB - 1):], b[-(SPB - 1):]
        ca = np.convolve(a, np.ones(SPB), "valid")       # one bit's worth of each tone, at every sample
        cb = np.convolve(b, np.ones(SPB), "valid")
        self.d = np.concatenate((self.d, np.abs(ca) - np.abs(cb)))
        return self._bits()

    def _bits(self):
        out = []
        blk = SPB * 64
        while len(self.d) - self.pos >= blk + SPB:
            best, best_o = -1.0, 0
            for o in range(-4, 5):                       # bit timing: where the decisions are clearest (up to half a bit)
                idx = self.pos + o + SPB * np.arange(64)
                if idx[0] < 0:
                    continue
                v = float(np.mean(np.abs(self.d[idx])))
                if o == 0:
                    v *= 1.05                            # keep the timing unless another is clearly better
                if v > best:
                    best, best_o = v, o
            idx = self.pos + best_o + SPB * np.arange(64)
            for v in self.d[idx]:
                out += self._bit(1 if v > 0 else 0)
            self.pos = int(idx[-1]) + SPB
            cut = self.pos - SPB
            if cut > 0:
                self.d = self.d[cut:]
                self.pos -= cut
        return out

    def _bit(self, bit):
        self.w = ((self.w << 1) | bit) & MASK64
        self.nbits += 1
        if (self.w & 0xFFFF) in (SYNC, SYNT):
            self._sync_at = self.nbits
        if self.nbits < 64 or not valid(self.w):
            return []
        n = self.nbits
        self.ok_at = [x for x in self.ok_at if n - x <= 256] + [n]
        confirmed = (n - 64) in self.ok_at or (n - 128) in self.ok_at
        if not confirmed and n - self._sync_at in (64, 128):       # first codewords after a sync word
            confirmed = True
        if not confirmed:
            return []
        m = parse(self.w)
        if m is None:
            return []
        now = self.clock()
        if m["msg"].startswith("ALH"):
            self.control_t = now
            return []
        if now - self.seen.get(self.w, -1e9) < REPEAT_S:
            return []
        self.seen = {k: t for k, t in self.seen.items() if now - t < REPEAT_S}
        self.seen[self.w] = now
        self.messages += 1
        m["t"] = now
        return [m]

    def status(self):
        now = self.clock()
        return {"control": now - self.control_t < 5.0, "messages": self.messages}


def describe(m):
    """One message -> (who, to, text) for the history list."""
    a1 = addr(m["pfix"], m["ident1"])
    a2 = addr(m["pfix"], m["ident2"]) if "ident2" in m else ""
    if m["msg"] == "GTC":
        return a2, a1, f"Call set up on channel {m['chan']}"
    return a2 or a1, a1 if a2 else "", f"{m['msg']}: {m['desc']}" + (f" (channel {m['chan']})" if "chan" in m else "")
