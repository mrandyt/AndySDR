"""Software filter for the 137 MHz Meteor LRPT channel (optional, off by default).

The second receiver already mixes the Meteor carrier to 0 Hz and decimates to 240 kS/s before the samples are
written for SatDump. This filter sits between those two steps. It keeps the LRPT channel (about 120 kHz wide, so
a passband of +/- 65 kHz) and attenuates everything outside it. Optionally it also notches out one named
interferer, given as an offset in Hz from the carrier.

It cannot undo overload or broadband noise picked up before the dongle; it only removes what lies outside the
channel, and it can remove one tone inside the channel's neighbourhood.
"""
import numpy as np
from scipy import signal

PASS_HALF_HZ = 65000.0       # half the passband: the LRPT channel is about 120 kHz wide
TRANS_HZ = 25000.0           # transition width (the filter rolls off between PASS and PASS + TRANS)
NOTCH_HALF_HZ = 2000.0       # half-width of the notch
NTAPS = 255                  # odd, so the group delay is a whole number of samples


def build_taps(fs, notch_hz=None, ntaps=NTAPS):
    """Complex FIR taps: a lowpass around 0 Hz, minus a bandpass at notch_hz (if given)."""
    fs = float(fs)
    cutoff = PASS_HALF_HZ + TRANS_HZ / 2.0
    # real lowpass, then shifted by 0 Hz (complex but real-valued)
    lp = signal.firwin(ntaps, cutoff, fs=fs).astype(np.complex64)
    if notch_hz is None or abs(notch_hz) < 1.0:
        return lp
    n = np.arange(ntaps) - (ntaps - 1) / 2.0
    band = signal.firwin(ntaps, NOTCH_HALF_HZ, fs=fs).astype(np.float64)
    bp = band * np.exp(2j * np.pi * float(notch_hz) * n / fs)     # bandpass centred on notch_hz
    notch = np.zeros(ntaps, np.complex128)
    notch[(ntaps - 1) // 2] = 1.0                                 # delta
    notch = notch - bp
    h = np.convolve(lp.astype(np.complex128), notch)              # lowpass * (delta - bandpass)
    return h.astype(np.complex64)


class LrptFilter:
    """Stateful filter: call process() on consecutive blocks of 240 kS/s complex samples."""

    def __init__(self, fs=240000):
        self.fs = float(fs)
        self.enabled = False
        self._notch = None
        self._h = None
        self._hist = None

    def configure(self, enabled, notch_hz=None):
        enabled = bool(enabled)
        notch = None if not notch_hz else float(notch_hz)
        if enabled != self.enabled or notch != self._notch or self._h is None:
            self._h = build_taps(self.fs, notch)
            self._notch = notch
            self._hist = None                 # new taps: restart the filter memory
        self.enabled = enabled

    def process(self, x):
        if not self.enabled or self._h is None:
            return x
        x = np.asarray(x, np.complex64)
        m = len(self._h) - 1
        if self._hist is None:
            self._hist = np.zeros(m, np.complex64)
        buf = np.concatenate((self._hist, x))
        y = np.convolve(buf, self._h, mode="valid")
        self._hist = buf[-m:].copy()
        return y.astype(np.complex64)

    def reset(self):
        self._hist = None


def response_db(h, fs, freqs_hz):
    """Gain in dB of complex taps h at each frequency in freqs_hz (for the tests and the help text)."""
    w = np.exp(-2j * np.pi * np.asarray(freqs_hz, float)[:, None] * np.arange(len(h))[None, :] / fs)
    H = w @ h.astype(np.complex128)
    return 20 * np.log10(np.maximum(np.abs(H), 1e-12))
