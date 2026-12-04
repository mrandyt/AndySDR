"""WSPR: weak signal propagation reports.  Beacons send their callsign, locator and power in 2-minute slots that
start on every even UTC minute; AndySDR decodes each slot and shows who was heard, from where and how strongly.

Listen in USB on a WSPR dial frequency (e.g. 14.0956 MHz).  The signals sit in a 200 Hz window centred 1500 Hz
above the dial.  For each slot this module turns the 48 kHz USB audio into 375 samples/s complex baseband centred on
that window and hands it to `wspr_decode` (decoders_src/wspr: the GPL-3.0 decoder from rtlsdr-wsprd, which comes
from K1JT/K9AN's wsprd).  Spots come back as FT8-style messages so the FT8 page lists and maps them too.
"""
import logging
import os
import re
import subprocess
import tempfile
import threading
import time

import numpy as np
from scipy import signal

log = logging.getLogger("andysdr.wspr")

AUDIO_RATE = 48000
RATE = 375                       # the decoder's sample rate
SLOT = 120                       # a WSPR slot: every even UTC minute
LISTEN = 116                     # seconds recorded per slot (a transmission lasts 110.6 s, starting 1 s in)
LEAD = 1.0                       # silence put in front, so a signal that starts 1 s after the minute sits 2 s in

# USB dial frequencies (Hz), lowest first
DIALS = {"630m": 474200, "160m": 1836600, "80m": 3568600, "60m": 5364700, "40m": 7038600, "30m": 10138700,
         "20m": 14095600, "17m": 18104600, "15m": 21094600, "12m": 24924600, "10m": 28124600, "6m": 50293000,
         "2m": 144489000}

_LINE = re.compile(r"^WSPR\s+([\d.]+)\s+(-?[\d.]+)\s+(-?[\d.]+)\s+(-?\d+)\s+(\S+)\s+(\S+)\s+(\S+)")


def match_dial(freq, tol=1500):
    """The WSPR band whose dial frequency this is, or None."""
    for band, f in DIALS.items():
        if abs(freq - f) <= tol:
            return band
    return None


def parse_line(line):
    m = _LINE.match(line.strip())
    if not m:
        return None
    mhz, snr, dt, drift, call, loc, pwr = m.groups()
    loc = "" if loc in ("-", "?") else loc
    try:
        dbm = int(pwr)
    except ValueError:
        dbm = None
    return {"mhz": float(mhz), "snr": float(snr), "dt": float(dt), "drift": int(drift),
            "call": "" if call == "?" else call.strip("<>"), "grid": loc, "dbm": dbm}


def to_baseband(audio48k):
    """48 kHz USB audio -> complex 375 S/s, 0 Hz = 1500 Hz audio (the middle of the WSPR window)."""
    # 6 kHz first (not 3 kHz: there 1500 Hz would sit on the Nyquist frequency and the mirror image of the real
    # audio would land on top of the wanted window); after the shift the image is at -3 kHz and the last filter
    # removes it
    x = signal.resample_poly(np.asarray(audio48k, np.float64), 1, 8)             # 6 kHz, real
    n = np.arange(len(x))
    z = x * np.exp(-2j * np.pi * 1500.0 * n / 6000.0)
    return signal.resample_poly(z, 1, 16).astype(np.complex64)                  # 375 Hz, complex


def write_iq(path, z):
    """float32 I, Q interleaved, in the decoder's sign convention (it reads Q negated, as wsprsim writes it)."""
    out = np.empty(2 * len(z), np.float32)
    out[0::2] = z.real
    out[1::2] = -z.imag
    out.tofile(path)


def run_decoder(exe, z, dial, workdir, timeout=90):
    os.makedirs(workdir, exist_ok=True)
    fd, path = tempfile.mkstemp(suffix=".iq", dir=workdir)
    os.close(fd)
    try:
        write_iq(path, z)
        flags = 0x08000000 if os.name == "nt" else 0           # no console window
        r = subprocess.run([exe, path, str(int(dial))], capture_output=True, text=True, timeout=timeout,
                           cwd=workdir, creationflags=flags)
        return [d for d in (parse_line(l) for l in r.stdout.splitlines()) if d]
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


class WsprDecoder:
    """Feed it 48 kHz USB audio; after each 2-minute slot it calls on_spot(dict) once per station heard."""

    def __init__(self, exe, workdir, on_spot=None, on_log=None, dial=None, clock=time.time, runner=None):
        self.exe, self.workdir = exe, workdir
        self.on_spot = on_spot or (lambda m: None)
        self.log = on_log or (lambda s: None)
        self.dial = dial
        self.clock = clock
        self.runner = runner or run_decoder
        self.slot = None
        self.buf, self.n = [], 0
        self.t_first = None
        self.busy = False
        self.alive = True
        self.slots = 0
        self.spots = 0

    def process(self, audio):
        if not self.alive:
            return
        now = self.clock()
        slot = int(now // SLOT) * SLOT
        if self.slot is None or slot != self.slot:
            self._finish()
            self.slot, self.buf, self.n, self.t_first = slot, [], 0, now - len(audio) / AUDIO_RATE
        if self.n < LISTEN * AUDIO_RATE:
            self.buf.append(np.asarray(audio, np.float32))
            self.n += len(audio)
            if self.n >= LISTEN * AUDIO_RATE:
                self._finish()

    def _finish(self):
        if self.slot is None or not self.buf:
            return
        x, slot, late = np.concatenate(self.buf), self.slot, max(0.0, (self.t_first or self.slot) - self.slot)
        self.buf, self.n = [], LISTEN * AUDIO_RATE + 1          # nothing more for this slot
        if late > 3.0 or len(x) < 0.85 * LISTEN * AUDIO_RATE:
            self.log("WSPR: waiting for the start of the next 2-minute slot (even minute)")
            return
        if self.busy:
            self.log("WSPR: still decoding the last slot - skipped one")
            return
        dial = self.dial() if self.dial else 0
        self.busy = True
        threading.Thread(target=self._decode, args=(x, slot, dial, late), name="wspr-decode", daemon=True).start()

    def _decode(self, x, slot, dial, late):
        try:
            z = to_baseband(x)
            pad = np.zeros(int(round((LEAD + late) * RATE)), np.complex64)
            z = np.concatenate([pad, z])[: SLOT * RATE]
            z = np.concatenate([z, np.zeros(SLOT * RATE - len(z), np.complex64)])   # always the full 2 minutes
            spots = self.runner(self.exe, z, dial, self.workdir)
            label = time.strftime("%H:%M", time.gmtime(slot))
            self.slots += 1
            for s in spots:
                rf = int(round(s["mhz"] * 1e6))
                msg = {"slot": label, "utc": label, "proto": "WSPR", "score": s["snr"], "snr": s["snr"], "dt": s["dt"],
                       "hz": int(rf - dial) if dial else None, "rf": rf, "drift": s["drift"], "call": s["call"],
                       "grid": s["grid"], "to": "", "cq": True, "dbm": s["dbm"],
                       "text": " ".join(str(v) for v in (s["call"], s["grid"], f"{s['dbm']} dBm" if s["dbm"] is not None else "") if v)}
                self.spots += 1
                self.on_spot(msg)
            self.log(f"WSPR slot {label} UTC: {len(spots)} station(s) heard")
        except FileNotFoundError:
            self.log("WSPR decoder (wspr_decode) is missing – see Help › Decoders")
        except Exception as e:                           # noqa: BLE001
            log.exception("wspr decode")
            self.log(f"WSPR decoder error: {e}")
        finally:
            self.busy = False

    def stop(self):
        self.alive = False
