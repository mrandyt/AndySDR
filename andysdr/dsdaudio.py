"""Decoded digital voice from DSD-FME, played through AndySDR instead of straight to the sound card.

DSD-FME is started with  -o udp:127.0.0.1:<port>  (its "UDP blaster"), so the voice comes back here.  AndySDR then
treats it like any other sound: the VOLUME knob works, remote listeners hear it, and the mute / recording work too.

The blaster sends 8 kHz audio in one of four shapes, depending on the mode (from dsd_audio2.c):
    float stereo 320 values (1280 bytes), float mono 160 (640), 16-bit stereo 320 (640), 16-bit mono 160 (320).
640 bytes can be either, so the contents decide: DSD's floats sit in the 16-bit range (+/-32767), and as floats
they are finite and modest; read as floats, 16-bit audio gives nonsense (huge or NaN values).
Stereo is the two DMR timeslots; they are added together.
"""
import logging
import socket
import threading
import time
from collections import deque

import numpy as np

from .quietlog import swallowed

log = logging.getLogger("andysdr.dsdaudio")

RATE_IN, RATE_OUT = 8000, 48000
UP = RATE_OUT // RATE_IN
PREBUFFER = int(0.12 * RATE_OUT)       # wait for 120 ms before playing, so the start of a call is not choppy
MAX_BUF = int(2.0 * RATE_OUT)          # never fall more than 2 s behind


def decode_packet(data):
    """bytes from DSD-FME's UDP blaster -> mono float32 at 8 kHz, scaled -1..1."""
    n = len(data)
    if n % 4 == 0:
        f = np.frombuffer(data, dtype="<f4")
        if np.all(np.isfinite(f)) and np.max(np.abs(f)) < 40000 and (n in (1280, 640)):
            ok_float = True
            # 16-bit audio read as float: most values are denormal or huge; real float audio is mostly 0 or > 1e-3
            small = np.count_nonzero((np.abs(f) > 0) & (np.abs(f) < 1e-6))
            if small > len(f) // 4:
                ok_float = False
            if ok_float:
                stereo = len(f) == 320
                x = f.astype(np.float32) / 32768.0
                if stereo:
                    x = x[0::2] + x[1::2]
                return np.clip(x, -1, 1)
    s = np.frombuffer(data[: n // 2 * 2], dtype="<i2").astype(np.float32) / 32768.0
    if len(s) == 320:                       # 16-bit stereo: the two timeslots
        s = s[0::2] + s[1::2]
    return np.clip(s, -1, 1)


class DsdAudio:
    """Receives DSD-FME's voice on a local UDP port and hands it out in blocks at 48 kHz."""

    def __init__(self):
        self.sock = None
        self.port = 0
        self._buf = deque()
        self._n = 0
        self._lock = threading.Lock()
        self._playing = False
        self._run = False
        self.prebuffer = PREBUFFER       # a receiver that takes its sound in bigger, burstier blocks sets this higher
        self.got_s = 0.0                 # seconds of decoded voice received from DSD-FME / played out (for checking, 13 Dec)
        self.played_s = 0.0
        self.last_rx = 0.0

    def start(self):
        if self.sock is not None:
            return self.port
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.bind(("127.0.0.1", 0))
        s.settimeout(0.5)
        self.sock, self.port = s, s.getsockname()[1]
        self._run = True
        threading.Thread(target=self._loop, name="dsdaudio", daemon=True).start()
        log.info("DSD-FME voice comes back on udp 127.0.0.1:%d", self.port)
        return self.port

    def stop(self):
        self._run = False
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None
        self.clear()

    def clear(self):
        with self._lock:
            self._buf.clear()
            self._n = 0
            self._playing = False

    def push(self, data):
        x = decode_packet(data)
        if not len(x):
            return
        y = np.repeat(x, UP).astype(np.float32)          # 8 -> 48 kHz (the voice is 4 kHz wide; the browser filters)
        y = np.convolve(y, np.ones(UP, dtype=np.float32) / UP, mode="same")
        with self._lock:
            self._buf.append(y)
            self._n += len(y)
            self.got_s += len(y) / 48000.0
            self.last_rx = time.time()
            while self._n > MAX_BUF and self._buf:
                self._n -= len(self._buf.popleft())

    def _loop(self):
        while self._run and self.sock is not None:
            try:
                data = self.sock.recv(65536)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                self.push(data)
            except Exception:      # noqa: BLE001
                swallowed(log, "dsdaudio:push")

    def take(self, n):
        """n samples at 48 kHz for this audio block (silence while there is nothing, or while pre-buffering)."""
        with self._lock:
            if not self._playing:
                if self._n < max(self.prebuffer, PREBUFFER):
                    return None
                self._playing = True
            if self._n == 0:
                self._playing = False
                return None
            out = np.zeros(n, dtype=np.float32)
            k = 0
            while k < n and self._buf:
                a = self._buf[0]
                m = min(n - k, len(a))
                out[k:k + m] = a[:m]
                k += m
                if m == len(a):
                    self._buf.popleft()
                else:
                    self._buf[0] = a[m:]
            self._n -= k
            self.played_s += k / 48000.0
            if self._n <= 0:
                self._n = 0
                self._playing = False
            return out
