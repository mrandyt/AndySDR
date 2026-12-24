"""Signal processing: channel selection, filtering, demodulation, squelch, spectrum."""
import numpy as np
from scipy import fft as sfft
from scipy import signal

IF_RATE = 240000      # first decimation stage output
AUDIO_RATE = 48000    # every demodulator delivers 48 kHz
BLOCK_SECONDS = 0.05  # processing block length
SQ_HANG_BLOCKS = 5     # squelch hang time = 5 blocks = 0.25 s
NB_FACTOR = 6.0        # noise blanker: samples this many times above the median level are removed

PREFERRED_RATES = [2400000, 1920000, 2880000, 6000000, 4800000, 3840000, 7200000, 960000]

# mode -> (channel half-bandwidth Hz, description)
MODES = {
    "NFM":  (6000, "Narrow FM (12.5 kHz) – PMR, amateur, business radio, marine"),
    "FM":   (8500, "FM (25 kHz) – older wide-channel FM"),
    "WFM":  (100000, "Wide FM broadcast (stations 87.5–108 MHz)"),
    "AM":   (4500, "AM – airband 118–137 MHz, HF broadcast"),
    "USB":  (1500, "Upper sideband – HF voice above 10 MHz, WEFAX, digital HF"),
    "LSB":  (1500, "Lower sideband – amateur HF voice below 10 MHz"),
    "CW":   (250, "Morse code (700 Hz tone)"),
    "DIG":  (6250, "Digital voice/data (12.5 kHz) – DMR, P25, NXDN, dPMR, M17, POCSAG"),
    "DIG25": (12500, "Wide digital (25 kHz) – TETRA, wide P25"),
}

# Selectable channel-filter widths (total Hz) per mode: (Hz, label).  The first entry marked default=True
# is what the mode uses when nothing is chosen (twice the half-bandwidth in MODES above).
BANDWIDTHS = {
    "NFM":   [(500, "0.5 kHz – very narrow"), (1000, "1 kHz"), (2000, "2 kHz"), (3000, "3 kHz"),
              (6000, "6 kHz – 6.25 kHz channels"), (8000, "8 kHz"), (10000, "10 kHz"), (12000, "12 kHz – standard narrow (default)"),
              (15000, "15 kHz"), (20000, "20 kHz")],
    "FM":    [(500, "0.5 kHz – very narrow"), (1000, "1 kHz"), (2000, "2 kHz"), (3000, "3 kHz"),
              (12500, "12.5 kHz"), (15000, "15 kHz"), (17000, "17 kHz – 25 kHz channels (default)"), (20000, "20 kHz"),
              (25000, "25 kHz"), (30000, "30 kHz")],
    "AM":    [(500, "0.5 kHz – very narrow"), (1000, "1 kHz"), (2000, "2 kHz"), (3000, "3 kHz"),
              (4000, "4 kHz – narrow"), (6000, "6 kHz"), (8000, "8 kHz – 8.33 kHz airband"), (9000, "9 kHz – broadcast (default)"),
              (12000, "12 kHz"), (15000, "15 kHz – 25 kHz airband"), (20000, "20 kHz")],
    "USB":   [(500, "0.5 kHz – very narrow"), (1000, "1 kHz"), (1800, "1.8 kHz"), (2000, "2 kHz"), (2400, "2.4 kHz – communications"), (2700, "2.7 kHz – standard SSB"),
              (3000, "3 kHz (default)"), (3600, "3.6 kHz – wide"), (4500, "4.5 kHz")],
    "LSB":   [(500, "0.5 kHz – very narrow"), (1000, "1 kHz"), (1800, "1.8 kHz"), (2000, "2 kHz"), (2400, "2.4 kHz – communications"), (2700, "2.7 kHz – standard SSB"),
              (3000, "3 kHz (default)"), (3600, "3.6 kHz – wide"), (4500, "4.5 kHz")],
    "CW":    [(100, "100 Hz – very narrow"), (200, "200 Hz"), (300, "300 Hz"), (500, "500 Hz (default)"), (800, "800 Hz"), (1200, "1.2 kHz")],
    "DIG":   [(500, "0.5 kHz – very narrow"), (1000, "1 kHz"), (2000, "2 kHz"), (3000, "3 kHz"),
              (8000, "8 kHz"), (9000, "9 kHz – M17"), (10000, "10 kHz"), (12500, "12.5 kHz (default)"), (15000, "15 kHz")],
    "DIG25": [(20000, "20 kHz"), (25000, "25 kHz (default)"), (30000, "30 kHz"), (36000, "36 kHz")],
    "WFM":   [(200000, "200 kHz – broadcast FM (fixed)")],
}
MAX_CHAN_BW = 44000          # the channel filter works at the 48 kHz audio rate


def default_bandwidth(mode):
    return int(MODES.get(mode, MODES["NFM"])[0] * 2)


def pick_sample_rate(available):
    for r in PREFERRED_RATES:
        if r in available:
            return r
    return 2400000


class FirDecimator:
    """Stateful polyphase FIR decimator (block length must be a multiple of D)."""

    def __init__(self, decim, cutoff_hz, fs, ntaps=None, complex_=True):
        self.D = int(decim)
        if ntaps is None:
            ntaps = max(31, 8 * self.D + 1)
        self.h = signal.firwin(ntaps, cutoff_hz, fs=fs).astype(np.float32)
        H = int(np.ceil((len(self.h) - 1) / self.D)) * self.D
        self.H = H
        self.hist = np.zeros(H, np.complex64 if complex_ else np.float32)

    def process(self, x):
        buf = np.concatenate((self.hist, x))
        y = signal.upfirdn(self.h, buf, 1, self.D)
        start = self.H // self.D
        out = y[start:start + len(x) // self.D]
        self.hist = buf[-self.H:]
        return out


class RationalDecimator(FirDecimator):
    """Polyphase resampler by up/down (e.g. 1 MS/s -> 240 kS/s = 6/25) with filter history carried between blocks."""

    def __init__(self, up, down, cutoff_hz, fs, ntaps=401):
        self.U, self.D = int(up), int(down)
        self.h = (signal.firwin(ntaps, cutoff_hz, fs=fs * self.U) * self.U).astype(np.float32)
        need = int(np.ceil((len(self.h) - 1) / self.U))
        self.H = int(np.ceil(need / self.D)) * self.D          # history, a multiple of `down` so the phase lines up
        self.hist = np.zeros(self.H, np.complex64)

    def process(self, x):
        buf = np.concatenate((self.hist, x))
        y = signal.upfirdn(self.h, buf, self.U, self.D)
        start = self.H * self.U // self.D
        out = y[start:start + len(x) * self.U // self.D]
        self.hist = buf[-self.H:]
        return out


class StatefulFIR:
    def __init__(self, taps):
        self.b = np.asarray(taps)
        self.zi = np.zeros(len(self.b) - 1, np.complex128)

    def process(self, x):
        y, self.zi = signal.lfilter(self.b, 1.0, x, zi=self.zi)
        return y


class StatefulIIR:
    def __init__(self, b, a):
        self.b, self.a = b, a
        self.zi = np.zeros(max(len(a), len(b)) - 1)

    def process(self, x):
        y, self.zi = signal.lfilter(self.b, self.a, x, zi=self.zi)
        return y


class Mixer:
    """Continuous-phase frequency shifter."""

    def __init__(self):
        self.phase = 0.0

    def process(self, x, freq, fs):
        if freq == 0:
            return x
        w = -2 * np.pi * freq / fs
        key = (len(x), w)
        if getattr(self, "_key", None) != key:            # the ramp only depends on tune offset and block size: reuse it
            self._ramp = np.exp(1j * (w * np.arange(len(x)))).astype(np.complex64)
            self._key = key
        osc = self._ramp * np.complex64(np.exp(1j * self.phase))
        self.phase = (self.phase + w * len(x)) % (2 * np.pi)
        return x * osc


class Spectrum:
    """Averaged FFT for the spectrum / waterfall display."""

    def __init__(self, size=2048):
        self.size = size
        self.win = signal.windows.blackmanharris(size).astype(np.float32)
        self.wsum = float(np.sum(self.win) ** 2)
        self.avg = None

    def process(self, x, alpha=0.5):
        n = self.size
        frames = len(x) // n
        if frames == 0:
            return self.avg
        frames = min(frames, 16)
        seg = x[: frames * n].reshape(frames, n) * self.win
        p = np.mean(np.abs(np.fft.fftshift(np.fft.fft(seg, axis=1), axes=1)) ** 2, axis=0) / self.wsum
        db = 10 * np.log10(p + 1e-20)
        if getattr(self, "dc_fill", True) and n >= 64:
            # the receiver's own spike at exactly the centre frequency (DC offset of the mixer) is not a signal:
            # paint over the middle bins with the level either side of it
            c, k = n // 2, max(2, n // 1024)
            side = np.concatenate([db[c - 4 * k:c - 2 * k], db[c + 2 * k + 1:c + 4 * k + 1]])
            db[c - 2 * k:c + 2 * k + 1] = np.median(side)
        if not np.all(np.isfinite(db)):
            return self.avg                            # a bad block (NaN / inf samples) is skipped, never averaged in
        if self.avg is None or len(self.avg) != n or not np.all(np.isfinite(self.avg)):
            # one NaN in the running average kept it NaN for good: the waterfall stayed black until a restart (8 Dec)
            self.avg = db
        else:
            self.avg = alpha * db + (1 - alpha) * self.avg
        return self.avg


class MeterHold:
    """A steady signal reading: the strongest block of the last 0.4 s. A DMR handset sends 30 ms in every 60, so single
    50 ms blocks read up to ~2 dB apart on a signal that has not changed (Andy, 24 Dec, 167.925 MHz)."""
    HOLD_S = 0.4

    def __init__(self):
        self.seen = []

    def feed(self, db, now):
        self.seen = [(t, v) for t, v in self.seen if 0 <= now - t < self.HOLD_S] + [(now, float(db))]
        return round(max(v for _, v in self.seen), 1)


class DisplaySpectrum:
    """The fine spectrum the main waterfall is painted from, made the way SDR++ makes its own: one long FFT (up to
    65536 points, Nuttall window) for each row, with no averaging over time (Andy, 24 Dec: SDR++ "seems more
    sensitive"). The averaged 4096-point Spectrum above spreads the noise over 16 times fewer bins, so a weak narrow
    carrier sat about 12 dB nearer the noise. Spectrum still feeds the scanner, squelch and gain tests, whose limits
    are set for it; this one is only for looking at."""

    def __init__(self, size=65536):
        self.size = size
        self._win = None

    def process(self, x, dc_fill=True):
        nz = min(len(x), self.size)
        if nz < 256:
            return None
        if self._win is None or len(self._win) != nz:
            self._win = signal.windows.nuttall(nz).astype(np.float32)
            self._ref = 20 * np.log10(float(np.sum(self._win)))
            self._n = 1 << int(np.ceil(np.log2(nz)))       # a block shorter than the FFT is padded with zeros
        n = self._n
        X = np.fft.fftshift(sfft.fft(np.asarray(x[:nz], np.complex64) * self._win, n))
        db = 10 * np.log10(X.real ** 2 + X.imag ** 2 + 1e-20) - self._ref
        if not np.all(np.isfinite(db)):
            return None
        if dc_fill and n >= 4096:                          # the mixer's own spike: cover it with the noise beside it
            c, k = n // 2, n // 2048
            db[c - k:c + k + 1] = db[c + 2 * k:c + 4 * k + 1]
        return db


DISP_MIN_DB, DISP_MAX_DB = -170.0, 0.0      # what the bytes 0..255 of a fine frame mean on the screen's dB scale


def display_bytes(db, lo, hi):
    """Fine dB -> bytes, on the same screen scale as the normal frame, where lo..hi is shown as -130..-10."""
    shown = -130.0 + (db - lo) * (120.0 / (hi - lo))
    return np.clip((shown - DISP_MIN_DB) * (255.0 / (DISP_MAX_DB - DISP_MIN_DB)), 0, 255).astype(np.uint8).tobytes()


def pool_max(data, bins):
    """Fewer bins for a screen on the network, keeping the strongest of each group so no signal is lost."""
    a = np.frombuffer(data, np.uint8)
    if bins >= len(a) or len(a) % bins:
        return data
    return a.reshape(bins, -1).max(axis=1).tobytes()


class _Chain:
    def __init__(self, *stages):
        self.stages = [s for s in stages if s is not None]

    def process(self, x):
        for s in self.stages:
            x = s.process(x)
        return x


class Receiver:
    """One channel receiver: tuned offset -> 48 kHz audio + side outputs for decoders."""

    def __init__(self, fs):
        self.fs = int(fs)
        self.mixer = Mixer()
        if self.fs % IF_RATE == 0:
            self.D1 = self.fs // IF_RATE
            self.stage1 = FirDecimator(self.D1, 100000, self.fs)
        else:
            # rates such as 10 MS/s are not a whole multiple of 240 kS/s: decimate to 1 MS/s, then resample 6/25
            from math import gcd
            pre = next(d for d in (10, 8, 5, 4, 2, 1) if self.fs % d == 0 and (self.fs // d) % 1000 == 0)
            mid = self.fs // pre
            g = gcd(IF_RATE, mid)
            self.D1 = pre
            first = FirDecimator(pre, 350000, self.fs, ntaps=41) if pre > 1 else None
            second = RationalDecimator(IF_RATE // g, mid // g, 100000, mid)
            self.stage1 = _Chain(first, second)
        self.stage2 = FirDecimator(IF_RATE // AUDIO_RATE, 20000, IF_RATE, ntaps=61)
        self.mode = None
        self.bw = 0                      # chosen channel width in Hz (0 = the mode's default)
        self.bw_lookup = lambda mode: 0  # engine hook: remembered width for a mode when it is selected
        self.set_mode("NFM")
        self.deemph_us = 50
        self.last_iq = np.complex64(1)
        self.last_if = np.complex64(1)
        self.squelch_db = -60.0
        self.sq_open = False
        self.level_db = -120.0
        self.audio_hpf = StatefulIIR(*signal.butter(2, 250, "highpass", fs=AUDIO_RATE))
        self.audio_lpf = StatefulIIR(*signal.butter(4, 3400, "lowpass", fs=AUDIO_RATE))
        self.agc_gain = 1.0
        self.am_car = None               # AM carrier level (tracks fades slowly) - makes AM loudness independent of signal strength
        self.nb_on = True                # impulse noise blanker (ignition, switching noise) for AM / SSB / CW
        self.nb_hits = 0
        self.hang = 0                    # squelch hang: keeps the audio open briefly so word endings are not chopped
        self.cw_mix = Mixer()
        self.ssb_mix = Mixer()
        self.notch = AudioNotch(AUDIO_RATE)   # manual / auto notch on what you listen to (decoders get the untouched audio)

    # ------------------------------------------------------------------
    def set_mode(self, mode):
        if mode not in MODES:
            mode = "NFM"
        if mode == self.mode:
            return
        self.mode = mode
        try:
            self.bw = int(self.bw_lookup(mode) or 0)
        except Exception:
            self.bw = 0
        if mode == "WFM":
            self.chan = None
            self.wfm_dec = FirDecimator(IF_RATE // AUDIO_RATE, 15000, IF_RATE, ntaps=61, complex_=False)
            self._make_deemph()
        else:
            self._build_channel()

    def bandwidth(self):
        """Effective channel-filter width in Hz."""
        return int(self.bw) if self.bw else default_bandwidth(self.mode)

    def set_bandwidth(self, hz):
        """Choose the channel-filter width (total Hz) for the current mode; 0 = the mode's default."""
        hz = int(hz or 0)
        if self.mode == "WFM":
            return
        if hz:
            hz = max(50, min(MAX_CHAN_BW, hz))
        if hz == self.bw:
            return
        self.bw = hz
        self._build_channel()

    def _build_channel(self):
        mode = self.mode
        width = self.bandwidth()
        half = width / 2.0
        if mode in ("USB", "LSB"):
            # complex band-pass from 150 Hz up to 150 Hz + width (mirrored for LSB)
            n_taps = 129 if width >= 2000 else (257 if width >= 1500 else 1023)
            lp = signal.firwin(n_taps, half, fs=AUDIO_RATE)
            shift = (150 + half) * (1 if mode == "USB" else -1)
            n = np.arange(len(lp))
            taps = lp * np.exp(2j * np.pi * shift * n / AUDIO_RATE)
            self.chan = StatefulFIR(taps)
        else:
            n_taps = 129 if half > 1000 else (255 if half >= 200 else 1023)
            self.chan = StatefulFIR(signal.firwin(n_taps, half, fs=AUDIO_RATE))

    def _make_deemph(self):
        tau = getattr(self, "deemph_us", 50) * 1e-6
        # single pole de-emphasis at 48 kHz
        a = np.exp(-1.0 / (AUDIO_RATE * tau))
        self.deemph = StatefulIIR(np.array([1 - a]), np.array([1, -a]))

    # ------------------------------------------------------------------
    def _discriminator(self, x, last_attr):
        last = getattr(self, last_attr)
        prev = np.concatenate(([last], x[:-1]))
        setattr(self, last_attr, x[-1] if len(x) else last)
        return np.angle(x * np.conj(prev)).astype(np.float32)

    def process(self, iq, offset_hz):
        """Returns dict(audio, disc, iq48, level_db, squelch_open)."""
        x = self.mixer.process(iq, offset_hz, self.fs)
        x = self.stage1.process(x)                     # 240 kS/s
        if self.nb_on and self.mode in ("AM", "USB", "LSB", "CW"):
            x = self._blank_impulses(x)
        out = {"iq240": x}
        if self.mode == "WFM":
            p = float(np.mean(np.abs(x) ** 2)) if len(x) else 1e-12
            d = self._discriminator(x, "last_if")       # radians/sample at 240k
            out["mpx"] = d                              # the whole multiplex: RDS is on its 57 kHz subcarrier
            a = self.wfm_dec.process(d)                 # 48 kHz
            a = self.deemph.process(a) * 0.6
            out["disc"] = a.astype(np.float32)
            out["iq48"] = None
            audio = a
        else:
            y = self.stage2.process(x)                  # 48 kS/s complex
            out["iq48"] = y.astype(np.complex64)
            c = self.chan.process(y)
            p = float(np.mean(np.abs(c) ** 2)) if len(c) else 1e-12
            m = self.mode
            if m in ("NFM", "FM", "DIG", "DIG25"):
                d = self._discriminator(c.astype(np.complex64), "last_iq")
                out["disc"] = d
                scale = 1.0 / (2 * np.pi * (2500 if m != "FM" else 5000) / AUDIO_RATE) * 0.35
                audio = self.audio_lpf.process(self.audio_hpf.process(d * scale))
            elif m == "AM":
                audio = self._am_demod(c)
                out["disc"] = audio
            elif m in ("USB", "LSB"):
                audio = self._agc(np.real(c))
                out["disc"] = audio
            elif m == "CW":
                audio = self._agc(np.real(self.cw_mix.process(c, -700, AUDIO_RATE)))
                out["disc"] = audio
            else:
                audio = np.zeros(len(c), np.float32)
                out["disc"] = audio
        self.level_db = 10 * np.log10(p + 1e-20)
        # squelch with 3 dB hysteresis
        if self.squelch_db <= -119:
            self.sq_open = True
        elif self.sq_open:
            self.sq_open = self.level_db > self.squelch_db - 3
        else:
            self.sq_open = self.level_db > self.squelch_db
        out["audio_ungated"] = np.clip(audio, -1, 1).astype(np.float32)
        if self.sq_open or self.squelch_db <= -119:
            self.hang = SQ_HANG_BLOCKS
        elif self.hang > 0:
            self.hang -= 1
        audio_open = self.sq_open or self.hang > 0
        listen = self.notch.process(out["audio_ungated"]) if self.notch.enabled else out["audio_ungated"]
        out["audio"] = listen if audio_open else np.zeros_like(out["audio_ungated"])
        out["level_db"] = self.level_db
        out["squelch_open"] = self.sq_open
        return out

    def _am_demod(self, c):
        """Envelope AM detector referenced to the carrier: audio = envelope / carrier - 1, so a strong and a weak
        station sound equally loud, and fades are followed smoothly (no block-by-block pumping)."""
        env = np.abs(c).astype(np.float32)
        if not len(env):
            return env
        m = float(np.mean(env)) + 1e-9
        old = self.am_car if self.am_car else m
        alpha = 0.6 if m > old else 0.12                   # attack fast, release slowly
        new = old + (m - old) * alpha
        self.am_car = new
        car = np.linspace(old, new, len(env), dtype=np.float32)
        a = (env / car - 1.0) * 0.5
        return self.audio_hpf.process(np.clip(a, -1.5, 1.5))

    def _blank_impulses(self, x):
        """Impulse noise blanker: zero the few samples that stand far above the typical level."""
        if len(x) < 64:
            return x
        mag = np.abs(x)
        ref = float(np.median(mag)) + 1e-12
        hit = mag > ref * NB_FACTOR
        n = int(hit.sum())
        if n == 0 or n > len(x) * 0.15:                    # nothing to remove - or the signal itself is bursty: leave it alone
            return x
        hit = np.convolve(hit.astype(np.uint8), np.ones(5, np.uint8), "same") > 0      # widen a little around each spike
        self.nb_hits += n
        y = x.copy()
        y[hit] = 0
        return y

    def _agc(self, a):
        peak = float(np.max(np.abs(a))) if len(a) else 0.0
        target = 0.3
        if peak > 1e-9:
            want = target / peak
            # fast attack, slow release
            if want < self.agc_gain:
                self.agc_gain = want
            else:
                self.agc_gain = self.agc_gain * 0.9 + want * 0.1
        new = min(self.agc_gain, 1e5)
        old = getattr(self, "_agc_prev", new)
        self._agc_prev = new
        self.agc_gain = new
        if len(a) and abs(new - old) > 1e-9 * max(new, old):
            return a * np.linspace(old, new, len(a), dtype=np.float32)        # ramp, so block-to-block gain steps do not click or pump
        return a * new


def find_peaks_db(spec_db, fs, center, threshold_db, min_sep_hz=10000):
    """Detect live carriers in a spectrum (dBFS bins). Returns list of (freq_hz, level_db)."""
    if spec_db is None:
        return []
    n = len(spec_db)
    floor = float(np.median(spec_db))
    bin_hz = fs / n
    # ignore the outer 8% (filter roll-off) and DC spike
    lo, hi = int(n * 0.08), int(n * 0.92)
    s = spec_db.copy()
    s[:lo] = floor
    s[hi:] = floor
    dc = n // 2
    s[dc - 2: dc + 3] = floor
    dist = max(1, int(min_sep_hz / bin_hz))
    idx, _ = signal.find_peaks(s, height=floor + threshold_db, distance=dist)
    return [(center + (i - n / 2) * bin_hz, float(s[i])) for i in idx]


class AudioNotch:
    """Notch filters on the listening audio: one manual notch (you pick the pitch) and an auto-notch that finds steady
    whistles / heterodynes / carriers in the audio and removes them (up to MAX_AUTO at a time).  Speech passes."""
    MAX_AUTO = 3
    NFFT = 4096                  # analysis block (85 ms at 48 kHz, 11.7 Hz per bin)
    LO_HZ, HI_HZ = 220, 3800     # where the auto-notch looks
    PEAK_DB = 15.0               # a tone must stand this far above its surroundings ...
    NEED_BLOCKS = 12             # ... for about a second before it is notched
    DROP_BLOCKS = 30             # and is released about 2.5 s after it has gone

    def __init__(self, fs=AUDIO_RATE):
        self.fs = fs
        self.man_on = False
        self.man_hz = 1000.0
        self.man_q = 20.0
        self.auto_on = False
        self._man = None                       # [b, a, zi]
        self.auto = []                         # [{"hz", "b", "a", "zi"}]
        self._buf = np.zeros(0, np.float32)
        self._win = np.hanning(self.NFFT).astype(np.float32)
        self._cand = {}                        # bin -> persistence counter
        self.active = []                       # Hz of the auto notches in use (shown in the GUI)

    @staticmethod
    def _coef(hz, q, fs):
        return signal.iirnotch(hz / (fs / 2.0), q)

    def configure(self, man_on=None, man_hz=None, man_q=None, auto_on=None):
        if man_hz is not None:
            self.man_hz = float(np.clip(man_hz, 100, 3800))
        if man_q is not None:
            self.man_q = float(np.clip(man_q, 3, 60))
        if man_on is not None:
            self.man_on = bool(man_on)
        if auto_on is not None:
            self.auto_on = bool(auto_on)
            if not self.auto_on:
                self.auto, self.active, self._cand = [], [], {}
        b, a = self._coef(self.man_hz, self.man_q, self.fs)
        self._man = [b, a, self._man[2] if self._man else np.zeros(2)]

    @property
    def enabled(self):
        return self.man_on or self.auto_on

    def _analyse(self, x):
        """Look for steady narrow peaks; add / release auto notches."""
        n = self.NFFT
        seg = x[:n] * self._win
        p = np.abs(np.fft.rfft(seg)) ** 2 + 1e-18
        db = 10 * np.log10(p)
        k0, k1 = int(self.LO_HZ * n / self.fs), int(self.HI_HZ * n / self.fs)
        # local floor: running median of the surroundings (+-40 bins), cheap version on a coarse grid
        floor = signal.medfilt(db, 81)
        seen = set()
        for k in range(k0 + 3, k1 - 3):
            if db[k] < floor[k] + self.PEAK_DB or db[k] < db[k - 1] or db[k] < db[k + 1]:
                continue
            if db[k] - max(db[k - 4], db[k + 4]) < 9:      # must be narrow: far fewer dB a few bins away
                continue
            seen.add(k)
        new = {}
        for k in seen:
            c = next((kk for kk in self._cand if abs(kk - k) <= 1), None)
            new[k] = min(self._cand.get(c, 0) + 2, self.DROP_BLOCKS + self.NEED_BLOCKS) if c is not None else 2
        for kk, v in self._cand.items():
            if not any(abs(kk - k) <= 1 for k in seen) and v > 1:
                new[kk] = v - 1
        self._cand = new
        for k, v in new.items():
            hz = k * self.fs / n
            have = next((t for t in self.auto if abs(t["hz"] - hz) < 25), None)
            if v >= self.NEED_BLOCKS * 2 and have is None and len(self.auto) < self.MAX_AUTO:
                # refine the pitch (parabolic interpolation)
                d1, d2, d3 = db[k - 1], db[k], db[k + 1]
                off = 0.5 * (d1 - d3) / (d1 - 2 * d2 + d3) if (d1 - 2 * d2 + d3) != 0 else 0
                f = (k + off) * self.fs / n
                b, a = self._coef(f, 35.0, self.fs)
                self.auto.append({"hz": f, "b": b, "a": a, "zi": np.zeros(2)})
            elif v <= 0 and have is not None:
                self.auto.remove(have)
        for kk in [kk for kk, v in self._cand.items() if v <= 0]:
            del self._cand[kk]
        # release notches whose tone has gone (counter fell to nothing)
        live = {round(k * self.fs / n) for k, v in self._cand.items()}
        self.auto = [t for t in self.auto if any(abs(t["hz"] - h) < 30 for h in live)]
        self.active = [round(t["hz"]) for t in self.auto]

    def process(self, x):
        if not self.enabled or len(x) == 0:
            return x
        y = x.astype(np.float64)
        if self.auto_on:
            self._buf = np.concatenate((self._buf, x.astype(np.float32)))
            while len(self._buf) >= self.NFFT:
                self._analyse(self._buf)
                self._buf = self._buf[self.NFFT // 2:]          # 50 % overlap
        if self.man_on and self._man is not None:
            b, a, zi = self._man
            y, zi = signal.lfilter(b, a, y, zi=zi)
            self._man[2] = zi
        for t in self.auto:
            y, t["zi"] = signal.lfilter(t["b"], t["a"], y, zi=t["zi"])
        return y.astype(np.float32)
