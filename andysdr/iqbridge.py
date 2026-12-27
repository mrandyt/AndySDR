"""rtl_tcp-compatible IQ server.

Lets external programs (SatDump for GOES HRIT) use the receiver AndySDR already
has open – RSP2pro, RTL-SDR, anything – by connecting to it as if it were an `rtl_tcp` server:

    4-byte "RTL0" magic, tuner type, gain count   (12 bytes)
    then unsigned 8-bit interleaved I/Q at the sample rate the client asked for.

The radio thread calls :meth:`feed` with each block of complex samples; the block is frequency-shifted so
the wanted signal sits at DC, resampled to the requested rate, converted to 8 bit and sent to the client.
A client that cannot keep up simply loses blocks – the radio is never slowed down.
"""
import logging
import queue
import socket
import struct
import threading

import numpy as np
from scipy import signal

log = logging.getLogger("andysdr.iqbridge")
from .dsp import Mixer  # noqa: E402
from .quietlog import swallowed  # noqa: E402


class _Fir:
    """Resample by up/down with a FIR filter, history carried from block to block (block length: a multiple of `down`)."""

    def __init__(self, up, down, taps):
        self.U, self.D = int(up), int(down)
        self.h = (np.asarray(taps) * self.U).astype(np.float32)
        need = int(np.ceil((len(self.h) - 1) / self.U))
        self.H = int(np.ceil(need / self.D)) * self.D
        self.hist = np.zeros(self.H, np.complex64)
        self.M = None
        if self.U == 1:
            # y[i] = sum of h[j] * buf[i*D - j].  With the input laid out in rows of D samples that is one matrix product
            # (several times faster than upfirdn) and a short sum over the K rows each output sample reaches back to.
            self.K = self.H // self.D
            h = np.zeros(self.K * self.D + 1)
            h[:len(self.h)] = self.h
            self.h0 = np.complex64(h[0])
            self.M = np.array([[h[(self.K - k) * self.D - d] for k in range(self.K)] for d in range(self.D)], np.complex64)

    def process(self, x):
        buf = np.concatenate((self.hist, x))
        if self.M is not None:
            D, K, n = self.D, self.K, len(x) // self.D
            z = buf[:(n + K - 1) * D].reshape(-1, D) @ self.M
            y = self.h0 * buf[K * D:(K + n) * D:D]
            for k in range(K):
                y += z[k:k + n, k]
            self.hist = buf[len(buf) - self.H:]
            return y
        a = self.H * self.U // self.D
        y = signal.upfirdn(self.h, buf, self.U, self.D)[a:a + len(x) * self.U // self.D]
        self.hist = buf[len(buf) - self.H:]
        return y


class FastDown:
    """fs -> out in two short filters instead of one very long one (27 Dec: STD-C on the RSP2 at 6 MS/s).

    The single filter used before took most of the time a block lasts at 4.8 and 6 MS/s, so the receiver's queue overflowed
    and samples were lost.  The first filter only has to stop what would fold onto the wanted slice, which few taps do at
    the high rate; the second one cuts the slice out at a rate where it is cheap."""

    def __init__(self, fs, out, cut=0.46):
        fs, out = int(fs), int(out)
        self.fs, self.out = fs, out
        ds = [d for d in range(1, max(1, fs // (4 * out)) + 1) if fs % d == 0]
        pre = max([d for d in ds if (fs // d) % out == 0] or ds)       # a whole-number second step is the cheap kind
        mid = fs // pre
        self.stages = []
        if pre > 1:
            n, beta = signal.kaiserord(80.0, (mid - out) / (fs / 2.0))
            self.stages.append(_Fir(1, pre, signal.firwin(n | 1, mid / 2.0, window=("kaiser", beta), fs=fs)))
        g = int(np.gcd(mid, out))
        up, down = out // g, mid // g
        self.stages.append(_Fir(up, down, signal.firwin(24 * max(up, down) + 1, cut * out, window=("kaiser", 7.0), fs=mid * up)))
        self.step = pre * down                     # whole output samples come from input in multiples of this
        self.rest = np.zeros(0, np.complex64)

    def process(self, x):
        if len(self.rest):
            x = np.concatenate((self.rest, x))
        n = len(x) - len(x) % self.step
        self.rest = x[n:].copy()
        x = x[:n]
        if n:
            for s in self.stages:
                x = s.process(x)
        return x


class IqBridge:
    def __init__(self, out_rate=None, host="127.0.0.1", port=0, agc_target=None):
        self.out_rate = out_rate          # Hz; None = same as the radio
        self.agc_target = agc_target      # None: every block is scaled to its own peak (SatDump).  A number: a slow gain that keeps
                                          # the background noise at about this many 8-bit steps (rtl_433 judges pulses by level, so
                                          # the scale must not jump from block to block)
        self._rms = 0.0
        self.host, self.port = host, port
        self.srv = None
        self.client = None
        self.q = queue.Queue(maxsize=40)
        self.alive = False
        self.mixer = Mixer()
        self.sent = 0
        self.dropped = 0
        self._resamp = None
        self.cmds = []                    # (cmd, value) received from the client – informational
        self.tap = None                   # optional callback(complex iq at the client's rate, wanted signal at DC) – used by AERO's carrier finder
        self.lp_hz = 0                    # optional extra channel filter in front of the client: total width in Hz around the wanted signal (0 = none).
                                          # Applied after the tap, so the carrier finder still sees the whole stream.
        self._lp_key = None
        self._lp_sos = None
        self._lp_zi = None

    # ---------------------------------------------------------------- server
    def start(self):
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind((self.host, self.port))
        self.srv.listen(1)
        self.port = self.srv.getsockname()[1]
        self.alive = True
        threading.Thread(target=self._accept, name="iqbridge-accept", daemon=True).start()
        threading.Thread(target=self._send, name="iqbridge-send", daemon=True).start()
        return self.port

    def stop(self):
        self.alive = False
        for s in (self.client, self.srv):
            try:
                if s:
                    s.close()
            except OSError:
                pass
        self.client = self.srv = None
        try:
            self.q.put_nowait(None)
        except queue.Full:
            pass

    def _accept(self):
        while self.alive:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            c.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            try:
                c.sendall(b"RTL0" + struct.pack(">II", 5, 29))        # R820T, 29 gain steps
            except OSError:
                continue
            self.client = c
            threading.Thread(target=self._read_cmds, args=(c,), daemon=True).start()

    def _read_cmds(self, c):
        buf = b""
        try:
            while self.alive:
                d = c.recv(256)
                if not d:
                    break
                buf += d
                while len(buf) >= 5:
                    cmd, val = struct.unpack(">BI", buf[:5])
                    buf = buf[5:]
                    self.cmds.append((cmd, val))
                    if cmd == 2 and not self.out_rate:                # set sample rate
                        self.out_rate = int(val)
        except OSError:
            pass
        if self.client is c:
            self.client = None

    def _send(self):
        while self.alive:
            b = self.q.get()
            if b is None:
                return
            c = self.client
            if not c:
                continue
            try:
                c.sendall(b)
                self.sent += len(b)
            except OSError:
                self.client = None

    # ---------------------------------------------------------------- channel filter
    def set_lowpass(self, width_hz):
        """Total width in Hz of the extra channel filter (the wanted signal sits at DC); 0 or None switches it off."""
        w = int(width_hz or 0)
        self.lp_hz = w if w > 0 else 0

    def _lowpass(self, iq, rate):
        """6th-order Butterworth low-pass, half the width either side of DC, carried over from block to block."""
        rate = float(rate or self.out_rate or 0)
        key = (self.lp_hz, rate)
        if self._lp_key != key:
            wn = min(0.95, (self.lp_hz / 2.0) / (rate / 2.0))
            self._lp_sos = signal.butter(6, wn, output="sos")
            self._lp_zi = np.zeros((self._lp_sos.shape[0], 2), dtype=np.complex128)
            self._lp_key = key
        y, self._lp_zi = signal.sosfilt(self._lp_sos, iq.astype(np.complex128), zi=self._lp_zi)
        return y.astype(np.complex64)

    # ---------------------------------------------------------------- samples
    def convert(self, iq, fs, offset=0.0):
        """Complex samples at fs Hz (the wanted signal `offset` Hz from DC) -> unsigned 8-bit I/Q bytes at the client's rate."""
        if offset:
            iq = self.mixer.process(iq, offset, fs)
        out = self.out_rate or fs
        if abs(out - fs) > 1:
            if out > fs:
                g = int(np.gcd(int(fs), int(out)))
                iq = signal.resample_poly(iq, int(out) // g, int(fs) // g).astype(np.complex64)
            else:
                if self._resamp is None or (self._resamp.fs, self._resamp.out) != (int(fs), int(out)):
                    self._resamp = FastDown(fs, out)
                iq = self._resamp.process(np.asarray(iq, np.complex64))
        if self.tap is not None and len(iq):
            try:
                self.tap(iq)
            except Exception:  # noqa: BLE001 - a broken observer must never stop the data
                swallowed(log, "iqbridge:136")
        if self.lp_hz and len(iq):
            iq = self._lowpass(iq, out)
        if self.agc_target and len(iq):
            rms = float(np.sqrt(np.mean(np.abs(iq) ** 2))) + 1e-9
            # follow the noise floor slowly; a burst of signal may only nudge it up a little
            self._rms = rms if self._rms == 0.0 else self._rms + 0.05 * (min(rms, self._rms * 1.5) - self._rms)
            scale = float(np.clip(self.agc_target / self._rms, 1.0, 100000.0))     # was 4000: the RSP2 at 6 MS/s is quieter than that allowed for
        else:
            peak = max(float(np.max(np.abs(iq))), 1e-6) if len(iq) else 1.0
            scale = 127.0 / max(peak, 0.5)                # raw ADC-ish scale; avoid blowing up quiet blocks
        u = np.empty(len(iq) * 2, np.uint8)
        # + 128, not + 127.5: storing as whole numbers cuts the fraction off, so 127.5 left every sample half a step low.  That
        # is a false carrier right on the wanted one, and on a quiet stream it cost STD-C about 4 dB (27 Dec)
        u[0::2] = np.clip(iq.real * scale + 128.0, 0, 255)
        u[1::2] = np.clip(iq.imag * scale + 128.0, 0, 255)
        return u.tobytes()

    def feed(self, iq, fs, offset=0.0):
        """iq: complex samples at fs Hz; the wanted signal is `offset` Hz away from DC."""
        if not self.alive or not self.client:
            return
        try:
            self.q.put_nowait(self.convert(iq, fs, offset))
        except queue.Full:
            self.dropped += 1
