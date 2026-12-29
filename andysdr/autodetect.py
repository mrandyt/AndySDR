"""Automatic signal identification.

Looks at about one second of the received channel and works out what kind of transmission it is,
so AndySDR can switch to the right demodulator and start the right decoder by itself:

  4FSK 4800 Bd + 30 ms TDMA bursts  -> DMR            (DSD-FME, DMR)
  4FSK 4800 Bd continuous            -> P25 / DMR repeater / YSF  (DSD-FME, auto)
  4FSK 2400 Bd                       -> NXDN 48 or dPMR (dPMR inside PMR446)
  2FSK 512/1200/2400 Bd, wide dev.   -> POCSAG / FLEX pager (multimon-ng)
  AFSK 1200/2200 Hz tones            -> APRS / packet (multimon-ng)
  DTMF tone pairs                    -> DTMF (multimon-ng)
  SSTV (1200 Hz sync + 1500-2300)    -> SSTV pictures (built in)
  1500-2300 Hz fax tones, no sync    -> WEFAX charts (built in, SSB only)
  wide 25 kHz, non-constant envelope -> TETRA (shown only – UK Airwave is encrypted)
  GMSK 8000 Bd, 12.5 kHz + 20 ms sync -> TETRAPOL (Tetrapol-kit; signalling only – not used in the UK)
  otherwise                          -> analogue voice (FM with CTCSS tone reported, AM, SSB) – no decoder

Where it is matters too (22 Dec 2026): below 25 MHz there is no digital voice, pager, TETRA(POL) or 1200 Bd packet to
find, and SSTV is only named on HF near its calling frequencies (see HF_TOP / SSTV_HF).
"""
import time

import numpy as np
from scipy import signal

from . import tetrapol

FS = 48000
WIN = 48000            # analyse one second at a time
HOP = 19200            # ...and again every 0.4 s
CTCSS = [67.0, 69.3, 71.9, 74.4, 77.0, 79.7, 82.5, 85.4, 88.5, 91.5, 94.8, 97.4, 100.0, 103.5, 107.2, 110.9,
         114.8, 118.8, 123.0, 127.3, 131.8, 136.5, 141.3, 146.2, 151.4, 156.7, 162.2, 167.9, 173.8, 179.9,
         186.2, 192.8, 203.5, 210.7, 218.1, 225.7, 233.6, 241.8, 250.3]
DTMF_LO, DTMF_HI = [697, 770, 852, 941], [1209, 1336, 1477, 1633]

SETTLE_WINDOW = 8        # classifications (about 3 s) looked back over...
SETTLE_MIN = 6           # ...once at least this many are in
SETTLE_MAJORITY = 5      # a guess seen this often in the window is a real answer; fewer, with 3+ different guesses = unsettled
# DMR, P25, NXDN and dPMR all look like 4FSK, and the symbol rate that tells them apart flips on a noisy carrier.
# Once one of them has settled, another from this family must hold for this many results in a row to take over.
DIG_FAMILY = {"DMR", "P25 / DMR", "Digital 4FSK", "dPMR", "NXDN / dPMR"}
SWITCH_RUN = 4
UNSETTLED = "Unidentified signal"
UNSETTLED_LABEL = "Unidentified signal – try a decoder by hand"
_LP_CH = signal.firwin(129, 8500, fs=FS)          # 12.5/25 kHz channel for FSK analysis
_LP_DISC = signal.firwin(63, 6000, fs=FS)


# Where TETRA is actually allocated. Outside these a 25 kHz digital carrier is something else, and saying so is
# more use than naming a system that cannot be there.
TETRA_BANDS = ((380e6, 400e6),      # emergency services across Europe, the UK's Airwave among them
               (410e6, 430e6),      # civil and commercial TETRA
               (450e6, 470e6),      # TETRA in a number of countries, business radio in others
               (806e6, 825e6), (851e6, 870e6),
               (870e6, 876e6), (915e6, 921e6))
TETRA_BW_MIN = 18000.0      # a 25 kHz channel; below this it is a 12.5 kHz system measured generously
TETRA_BW_MAX = 30000.0
TETRA_ENV_MIN = 0.18        # pi/4-DQPSK does not hold a constant envelope ...
TETRA_ENV_MAX = 1.5         # ... but it does not swing wildly either: above this it is bursty, not a carrier


# 22 Dec 2026 (Andy: "incorrect decoder?", "it also uses sstv decoder on lower hf"): the classifier looked only at the
# signal, never at where it was, so a steady carrier at 2.705 MHz was "NXDN 4800 or dPMR" and hum or a utility station on
# 3.25 / 3.385 MHz was "SSTV picture".  The log of 21-22 Dec shows the same on 4.42, 4.77, 8.59, 10.74 and 15.04 MHz.
# Digital voice (DMR, P25, NXDN, dPMR), pagers, TETRAPOL and 1200 Bd packet do not exist below about 25 MHz, and SSTV on
# HF sits on a handful of calling frequencies (IARU Region 1 and North America).
HF_TOP = 25e6
SSTV_HF = (3735e3, 3845e3, 3857e3, 7040e3, 7171e3, 10132e3, 14230e3, 14233e3, 14236e3, 18117e3, 21340e3, 24927e3,
           24975e3, 28680e3)
SSTV_HALF = 25e3            # picture signals are heard a little either side of the calling frequency


def is_hf(freq):
    """True when the tuned frequency is known and below 25 MHz (0 = not known: nothing is ruled out)."""
    f = float(freq or 0)
    return 0 < f < HF_TOP


def sstv_possible(freq):
    """SSTV pictures: anywhere above 25 MHz (CB, 10 m, 2 m, the ISS), on HF only near a calling frequency."""
    f = float(freq or 0)
    return not is_hf(f) or any(abs(f - c) <= SSTV_HALF for c in SSTV_HF)


def _in_band(freq, bands):
    f = float(freq or 0)
    return any(lo <= f <= hi for lo, hi in bands)


def _tetra_note(freq):
    """What is worth knowing about a TETRA carrier here, which is usually whether anything can come out of it."""
    if 380e6 <= float(freq or 0) <= 400e6:
        # Public-safety TETRA in Europe runs TEA2 air-interface encryption, which covers the data as well as the
        # speech. Nothing decodes it, so the useful thing to say is "do not spend an evening on this".
        return "emergency services: encrypted, no voice or data will decode"
    return "unencrypted networks decode; public-safety ones do not"


def _band_power(freqs, p, f0, half):
    m = (freqs > f0 - half) & (freqs < f0 + half)
    return float(p[m].sum())


def _line_strength(x, rates, fs=FS):
    """Strength of spectral lines at the candidate symbol rates in x (e.g. squared derivative)."""
    x = x - x.mean()
    X = np.abs(np.fft.rfft(x * np.hanning(len(x)))) ** 2
    f = np.fft.rfftfreq(len(x), 1 / fs)
    out = {}
    for r in rates:
        pk = (f > r * 0.985) & (f < r * 1.015)
        ref = ((f > r * 0.8) & (f < r * 0.95)) | ((f > r * 1.05) & (f < r * 1.2))
        out[r] = float(X[pk].max() / (np.median(X[ref]) + 1e-20)) if pk.any() and ref.any() else 0.0
    return out


def _levels(d):
    """Number of clusters in the FM discriminator output (2 = 2FSK, 4 = 4FSK, 0 = continuous)."""
    lim = np.percentile(np.abs(d), 99) * 1.15 + 1e-9
    h, _ = np.histogram(np.clip(d, -lim, lim), bins=60, range=(-lim, lim))
    h = np.convolve(h, np.ones(3) / 3, mode="same")
    pk, _ = signal.find_peaks(h, prominence=h.max() * 0.15, distance=4)
    return len(pk)


def _tone_dominance(d):
    """How much of the FM discriminator's power sits in its two strongest narrow lines.

    A steady tone - a test tone, a pip, a paging alert, a sub-tone idling, mains hum - puts nearly all of it there
    (0.99), while real data spreads it out (DMR 0.01, POCSAG 0.03-0.17) and so does speech (0.02, or 0.35 when a
    sub-tone is the only thing on the channel).  A sine wave is flatter-topped than speech, so without this test a
    plain tone measures like 2FSK and gets read as a pager.
    """
    x = np.asarray(d, dtype=np.float64)
    if len(x) < 256:
        return 0.0
    x = x - x.mean()
    X = np.abs(np.fft.rfft(x * np.hanning(len(x)))) ** 2
    X = X[1:]                                     # DC is not a tone
    tot = float(X.sum())
    if tot <= 0:
        return 0.0
    took = 0.0
    for _ in range(2):
        i = int(np.argmax(X))
        took += float(X[max(0, i - 3):i + 4].sum())
        X[max(0, i - 3):i + 4] = 0.0
    return took / tot


def _kurtosis(d):
    d = d - d.mean()
    v = np.mean(d ** 2) + 1e-20
    return float(np.mean(d ** 4) / v ** 2)


class KeptOff:
    """Decoders you turned off by hand, so Auto ID does not start them again on that channel (29 Dec: "Turn off" on APRS brought the
    sound back for three seconds, then the next packet started the decoder again).  Only the ones that silence the sound;
    forgotten after an hour, or when you pick the decoder yourself."""
    DECODERS, KEEP_S = ("data", "pager", "tetra", "tetrapol"), 3600.0

    def __init__(self):
        self._t = {}

    @staticmethod
    def _key(dec, freq):
        return dec, int(round(float(freq or 0) / 5000.0))

    def off(self, dec, freq):
        if dec in self.DECODERS:
            self._t[self._key(dec, freq)] = time.monotonic()

    def on(self, dec, freq):
        self._t.pop(self._key(dec, freq), None)

    def has(self, dec, freq):
        t = self._t.get(self._key(dec, freq))
        return t is not None and time.monotonic() - t < self.KEEP_S


class SignalClassifier:
    def __init__(self):
        self.reset()

    def reset(self, forget=False):
        """Clear the buffers. A squelch gap keeps the settled mode (a control channel goes quiet between bursts);
        a retune passes forget=True, because the next signal may be a different thing."""
        self.iq = []
        self.audio = []
        self.n = 0
        self.new = 0
        self.primed = False
        self.history = []       # recent kinds, for a stable decision
        self.last = None
        if forget or not hasattr(self, "settled"):
            self.settled = None  # the last result that was stable, kept while a digital kind is being checked

    # ------------------------------------------------------------------
    def collect(self, out):
        """Add one 50 ms block. Once a second of signal is held, returns (iq, audio) – and again every 0.4 s after
        that (sliding window), so a transmission is recognised about a second after it starts, not two."""
        iq = out.get("iq48")
        if iq is None:                      # WFM broadcast – nothing to identify
            return None
        self.iq.append(np.asarray(iq, np.complex64))
        self.audio.append(np.asarray(out["audio_ungated"], np.float32))
        self.n += len(iq)
        self.new += len(iq)
        have = sum(len(a) for a in self.iq)
        if have < WIN or (self.primed and self.new < HOP):
            return None
        iq = np.concatenate(self.iq)[-WIN:]
        audio = np.concatenate(self.audio)[-WIN:]
        self.iq, self.audio = [iq], [audio]          # keep the last second for the next, overlapping analysis
        self.new, self.primed = 0, True
        return iq, audio

    def feed(self, out, mode, freq):
        """Feed one 50 ms block and classify in-line (used by the tests)."""
        got = self.collect(out)
        if got is None:
            return None
        return self.decide(self.classify(got[0], got[1], mode, freq))

    def decide(self, res):
        """Smooth successive results so one odd second does not flip the decoder."""
        if res is None:
            self.history.clear()
            return None
        self.history = (self.history + [res["kind"]])[-SETTLE_WINDOW:]
        # report a kind once it has been seen twice running (one second is enough for strong data)
        stable = self.history[-3:].count(res["kind"]) >= 2 or res.get("conf", 0) > 0.88
        # A signal that does not look like any one thing: three or more different guesses in the last few seconds and none
        # of them in the majority.  Say so, once, instead of starting and stopping a different decoder every second.
        if res.get("conf", 0) <= 0.88 and len(self.history) >= SETTLE_MIN:
            top = max(self.history.count(k) for k in set(self.history))
            if top < SETTLE_MAJORITY and len(set(self.history)) >= 3:
                res = dict(res, kind=UNSETTLED, label=UNSETTLED_LABEL, decoder="", sub="auto", mode=None, conf=0.3)
                stable = True
        # Keep a settled digital mode: a different one from the same family must come up SWITCH_RUN times in a row.
        if (stable and self.settled is not None and res["kind"] != self.settled["kind"]
                and res["kind"] in DIG_FAMILY and self.settled["kind"] in DIG_FAMILY
                and self.history[-SWITCH_RUN:] != [res["kind"]] * SWITCH_RUN):
            res = dict(self.settled)
        res["stable"] = stable
        self.last = res
        if stable:
            self.settled = res
        return res

    # ------------------------------------------------------------------
    def classify(self, iq, audio, mode, freq=0):
        # ---- is there anything there?  occupied bandwidth & SNR from the 48 kHz spectrum
        f, P = signal.welch(iq, fs=FS, nperseg=1024, return_onesided=False)
        f, P = np.fft.fftshift(f), np.fft.fftshift(P)
        Pdb = 10 * np.log10(P + 1e-20)
        # noise floor: the quietest part of the flat region (the receiver filter rolls off above 16 kHz)
        floor = float(np.percentile(Pdb[np.abs(f) < 16000], 12))
        inband = np.abs(f) < 6500
        snr = float(np.max(Pdb[inband]) - floor)
        if not np.isfinite(snr) or snr < 9:        # (NaN compares false with everything: a dropped buffer must not pass as a signal)
            return None
        # occupied bandwidth = span holding 99 % of the power above the noise floor
        sel = np.abs(f) < 16000
        pw = np.where(Pdb[sel] > floor + 6, P[sel] - 10 ** (floor / 10), 0.0)
        cpw = np.cumsum(pw) / (pw.sum() + 1e-30)
        fs_ = f[sel]
        bw = float(fs_[np.searchsorted(cpw, 0.995)] - fs_[np.searchsorted(cpw, 0.005)]) if pw.sum() > 0 else 0.0

        # ---- envelope and FM discriminator of a 12.5/25 kHz channel
        wide = bw > 15000
        x = signal.lfilter(signal.firwin(129, 12500 if wide else 8500, fs=FS), 1, iq)[200:]
        env = np.abs(x)
        env_full = float(np.std(env) / (np.mean(env) + 1e-12))
        # TDMA radios (DMR handsets) are off half the time – only analyse while the carrier is up
        onmask = signal.medfilt((env > 0.35 * np.percentile(env, 90)).astype(float), 49) > 0.5
        act = np.flatnonzero(onmask)
        # only judge the stretch where the transmitter was keyed (it may start or stop mid-window)
        a0, a1 = (int(act[0]), int(act[-1]) + 1) if len(act) else (0, len(onmask))
        duty = float(onmask[a0:a1].mean()) if a1 - a0 > FS * 0.3 else float(onmask.mean())
        on = env[onmask]
        env_cv = float(np.std(on) / (np.mean(on) + 1e-12)) if len(on) > 100 else 1.0
        d = np.angle(x[1:] * np.conj(x[:-1])) * FS / (2 * np.pi)
        d = signal.lfilter(_LP_DISC, 1, d)
        m = onmask[1:]
        # shrink the mask a little so burst edges do not count
        m = signal.medfilt(m.astype(float), 1) > 0.5
        m &= np.roll(m, 120) & np.roll(m, -120)
        dfull = np.where(m, d, 0.0)[100:]
        d = d[m][100:] if m.sum() > 4000 else d[100:]

        pure_tone = _tone_dominance(dfull) > 0.6      # one steady whistle, not data: never a digital system
        hf = is_hf(freq)                              # below 25 MHz: no digital voice, pagers, TETRA(POL) or 1200 Bd packet
        info = {"snr": round(snr, 1), "bw": round(bw / 1000, 1), "duty": round(duty, 2), "cv": round(env_cv, 2)}

        def R(kind, label, decoder="", sub="auto", dmode=None, conf=0.7, **extra):
            r = {"kind": kind, "label": label, "decoder": decoder, "sub": sub, "mode": dmode, "conf": conf}
            r.update(info)
            r.update(extra)
            return r

        # ---- TETRA: a 25 kHz channel carrying pi/4-DQPSK, which does not hold a constant envelope.
        #
        # There is no proof of modulation here - that would need correlation against TETRA's own training
        # sequences - so this is a description of the shape of the signal, and the guards matter. It used to accept
        # anything over 15 kHz wide, which is most of a 12.5 kHz channel measured generously, so ordinary business
        # radio on 165, 168, 454 and 469 MHz was being announced as TETRA and a decoder started on it that could
        # never produce anything. Measured on those real signals: the false ones ran 15.1 to 17.5 kHz, while real
        # TETRA on 380.7875 MHz measured 20.7 kHz. A 25 kHz channel is simply wider than that, so the floor is
        # raised to where a 12.5 kHz system cannot reach. The envelope now has a ceiling too: TETRA's varies, but
        # modestly - one of the false calls swung at 4.4, which is a bursty signal, not a carrier.
        tetra_shape = (TETRA_BW_MIN < bw < TETRA_BW_MAX and snr > 15 and TETRA_ENV_MIN < env_full < TETRA_ENV_MAX
                       and duty > 0.75 and mode not in ("AM", "USB", "LSB", "CW") and not hf)
        if tetra_shape and _in_band(freq, TETRA_BANDS):
            return R("TETRA", "TETRA (π/4-DQPSK, 25 kHz) – " + _tetra_note(freq), "tetra", "", dmode="DIG25", conf=0.8)
        if tetra_shape:
            # The right shape, but nowhere TETRA is allocated. Say what can actually be seen rather than naming a
            # system on the strength of a bandwidth, and start no decoder: there is nothing for one to do.
            return R("Digital (unidentified)", "Wideband digital carrier, about %.0f kHz – the right shape for TETRA "
                     "but outside the bands TETRA uses, so it is something else" % (bw / 1000.0), "", "",
                     dmode="DIG25", conf=0.45)

        # ---- TETRAPOL: GMSK 8000 Bd in 12.5 kHz (constant envelope).  A cheap 8000 Bd line test first, then the
        # real proof: the frame-sync pattern that repeats every 20 ms (tetrapol.probe).
        if (not wide and snr > 12 and env_cv < 0.35 and not pure_tone and not hf
                and mode not in ("AM", "USB", "LSB", "CW") and len(dfull) > 8000):
            if _line_strength(np.diff(dfull) ** 2, [8000])[8000] > 40:
                tp = tetrapol.probe(iq)
                if tp:
                    return R("TETRAPOL", "TETRAPOL (GMSK 8000 Bd, 12.5 kHz) – signalling only, speech is not decodable",
                             "tetrapol", "", dmode="DIG", conf=0.92, frames=tp["frames"])

        # ---- audio-tone signals (work in FM and SSB): SSTV, WEFAX, AFSK/APRS, DTMF
        tone = self._tones(audio, mode, freq)
        if tone:
            tone.update(info)
            return tone

        if mode == "CW":
            return R("Morse (CW)", "Morse (CW)", conf=0.5)

        # ---- FSK digital: symbol rate lines + discriminator levels
        if env_cv < 0.35 and not pure_tone and mode not in ("USB", "LSB") and not hf:
            dd = np.diff(dfull) ** 2
            lines = _line_strength(dd, [512, 1200, 1600, 2400, 3200, 4800])
            best = max(lines, key=lines.get)
            for r in sorted(lines):          # a 1200 Bd signal also shows a 2400 Hz harmonic (exactly one octave up, no more:
                # a DMR signal has a weak 1200 Hz line from its frame structure, which must not turn 4800 Bd into 1200 = "pager")
                if r < best and best == 2 * r and lines[r] > 12 and lines[r] > 0.1 * lines[best]:
                    best = r
                    break
            strength = lines[best]
            dev = float(np.percentile(np.abs(d), 95))
            lev = _levels(d)
            k = _kurtosis(d)
            info.update(baud=best, line=round(strength, 1), dev=round(dev), levels=lev, kurt=round(k, 2))
            # A real 4FSK / 2FSK signal has a flat, few-level discriminator (kurtosis about 1.2-2.5; the real DMR recording
            # measures 2.4).  Speech and noise are peaky (3 and up) and only brush a weak "symbol rate" line by chance, so a
            # weak line needs the flat shape too; a strong line is believed on its own.
            if strength > 12 and dev > 900 and (k < 2.9 or strength > 45):
                if best == 4800:
                    burst = 0.3 < duty < 0.7 and a1 - a0 > FS * 0.3 and self._tdma(env[a0:a1])
                    if burst:
                        return R("DMR", "DMR (4FSK 4800 Bd, TDMA bursts)", "dsd", "dmr", "DIG", 0.9)
                    if 144e6 <= freq <= 146e6 or 430e6 <= freq <= 440e6:
                        return R("Digital 4FSK", "Digital 4FSK 4800 Bd – DMR repeater / P25 / Fusion / M17",
                                 "dsd", "auto", "DIG", 0.75)
                    return R("P25 / DMR", "P25 Phase 1 or DMR repeater (4FSK 4800 Bd)", "dsd", "auto", "DIG", 0.8)
                if best == 2400 and (k >= 1.75 or (lev != 2 and k > 1.15)):      # 4FSK is flatter-topped than speech but not as flat as 2FSK; the level count alone is unreliable in noise
                    if 446.0e6 <= freq <= 446.2e6:
                        return R("dPMR", "dPMR446 (4FSK 2400 Bd)", "dsd", "dpmr", "DIG", 0.85)
                    return R("NXDN / dPMR", "NXDN 4800 or dPMR (4FSK 2400 Bd)", "dsd", "nxdn48", "DIG", 0.75)
                # a 2FSK pager has a very flat discriminator (kurtosis about 1.25); a noisy 4FSK that happens to show
                # two clusters (dPMR, NXDN) measures 2 or more
                if best in (512, 1200, 2400, 1600, 3200) and k < 1.75:
                    name = "FLEX" if best in (1600, 3200) else f"POCSAG {best}"
                    return R("Pager", f"Pager – {name} (2FSK {best} Bd)", "pager", "auto", None, 0.85)
        # ---- analogue voice: FM, AM or single sideband, judged from the signal itself (not from the mode that happens
        # to be selected) so the right demodulator can be chosen.  A mode is only named when the evidence is clear;
        # an idle carrier (nobody talking) says nothing about FM or AM and leaves the mode alone.
        ana = self._analogue(x, d, env_cv, snr)
        ct = self._ctcss(d) if ana != "SSB" else None
        if 118e6 <= float(freq or 0) <= 137e6 and ana not in ("USB", "LSB"):
            # civil airband speech is always AM: an AM carrier a few kHz off tune reads as "FM" from its discriminator,
            # and the airband search showed "Analogue FM voice" on every stop (13 Dec)
            return R("AM voice", "AM voice (airband)", dmode="AM", conf=0.85)
        if ana in ("USB", "LSB"):
            return R("SSB voice", f"Single-sideband voice ({ana})", dmode=ana, conf=0.8)
        if ana == "AM":
            return R("AM voice", "AM voice", dmode="AM", conf=0.8)
        if ana == "FM":
            return R("FM voice", "Analogue FM voice" + (f" · CTCSS {ct} Hz" if ct else ""), dmode="NFM", conf=0.8, ctcss=ct)
        return R("FM voice", "Analogue FM voice" + (f" · CTCSS {ct} Hz" if ct else ""), conf=0.6, ctcss=ct)

    # ------------------------------------------------------------------
    def _analogue(self, x, d, env_cv, snr):
        """'FM', 'AM', 'USB', 'LSB' or None (cannot tell - e.g. a carrier with nobody talking).
        x = the channel-filtered IQ, d = the FM discriminator output (keyed stretch), env_cv = envelope variation."""
        if snr < 10 or len(x) < 8000:
            return None
        n = len(x)
        X = np.fft.fftshift(np.fft.fft(x * np.hanning(n)))
        P = np.abs(X) ** 2
        f = np.fft.fftshift(np.fft.fftfreq(n, 1 / FS))
        band = np.abs(f) < 5000
        tot = float(P[band].sum()) + 1e-20
        pk = int(np.argmax(np.where(band, P, 0)))
        carrier = float(P[np.abs(f - f[pk]) < 40].sum()) / tot          # share of the power in one steady line
        # sideband balance: around the carrier when there is one (an AM signal is symmetric about it, even when the radio
        # is tuned a few hundred Hz off), else around the tuned frequency (a suppressed-carrier sideband sits on one side)
        ref = float(f[pk]) if carrier > 0.25 else 0.0
        pos = float(P[(f > ref + 150) & (f < ref + 3500)].sum()) + 1e-20
        neg = float(P[(f < ref - 150) & (f > ref - 3500)].sum()) + 1e-20
        asym = 10 * np.log10(pos / neg)
        # a single sideband: no carrier line, all the energy on one side, a strongly varying envelope
        if carrier < 0.2 and abs(asym) > 9 and env_cv > 0.45:
            return "USB" if asym > 0 else "LSB"
        # Speech has its energy between 300 and 2800 Hz; the receiver's own noise rises towards 5 kHz.  That shape,
        # measured on the envelope (AM) or on the discriminator (FM), is the evidence - a carrier with nobody talking,
        # or plain noise, is flat there and is not named.
        def shape(v):
            fv, Pv = signal.welch(v, fs=FS, nperseg=2048)
            return float(Pv[(fv > 300) & (fv < 2800)].sum()) / (float(Pv[(fv > 4500) & (fv < 6000)].sum()) + 1e-20)
        env = np.abs(x)
        env_shape = shape(env - env.mean())
        # AM: a steady carrier with the envelope following the speech
        if carrier > 0.25 and abs(asym) < 6 and env_cv > 0.06 and env_shape > 8:
            return "AM"
        # FM voice: constant envelope and a discriminator that carries speech
        if env_cv < 0.2 and env_shape < 8 and len(d) > 4000 and float(np.std(d)) > 150 and shape(d) > 4.0:
            return "FM"
        return None

    # ------------------------------------------------------------------
    def _tdma(self, env):
        """DMR handsets transmit 27.5 ms bursts every 60 ms – look for that on/off pattern."""
        p = env.astype(np.float64) ** 2
        k = FS // 1000
        pm = p[: len(p) // k * k].reshape(-1, k).mean(1)      # 1 ms power
        hi = np.percentile(pm, 90) + 1e-20
        on = (pm > hi * 0.25).astype(float)
        duty = on.mean()
        if not 0.3 < duty < 0.7:
            return False
        o = on - on.mean()
        ac = np.correlate(o, o, "full")[len(o) - 1:]
        ac /= ac[0] + 1e-12
        return ac[60] > 0.5 and ac[30] < 0.0

    def _ctcss(self, d):
        dd = signal.decimate(signal.decimate(d, 8), 6)          # 1 kHz
        if len(dd) < 600:
            return None
        X = np.abs(np.fft.rfft(dd * np.hanning(len(dd)), 8192)) ** 2
        f = np.fft.rfftfreq(8192, 1 / 1000)
        band = (f > 60) & (f < 260)
        i = int(np.argmax(np.where(band, X, 0)))
        if X[i] < 25 * np.median(X[band]):
            return None
        best = min(CTCSS, key=lambda c: abs(c - f[i]))
        return best if abs(best - f[i]) < 1.5 else None

    def _tones(self, audio, mode, freq=0):
        a = audio - audio.mean()
        if np.std(a) < 1e-4:
            return None
        f, P = signal.welch(a, fs=FS, nperseg=4096)
        tot = float(P[(f > 300) & (f < 3400)].sum()) + 1e-20
        # AFSK1200 (APRS / packet): energy at 1200 and 2200 Hz
        p12, p22 = _band_power(f, P, 1200, 200), _band_power(f, P, 2200, 200)
        if (p12 + p22) / tot > 0.5 and p12 / tot > 0.12 and p22 / tot > 0.1 and 0.25 < p12 / p22 < 4 and not is_hf(freq):
            return {"kind": "APRS", "label": "AFSK 1200 – APRS / packet data", "decoder": "data", "sub": "auto",
                    "mode": None, "conf": 0.85}
        # DTMF: one low-group and one high-group tone
        # (summed over the four tones of each group: a run of different digits spreads the energy over several tones)
        lo = sum(_band_power(f, P, t, 20) for t in DTMF_LO)
        hi = sum(_band_power(f, P, t, 20) for t in DTMF_HI)
        if (lo + hi) / tot > 0.6 and min(lo, hi) / tot > 0.2:
            return {"kind": "DTMF", "label": "DTMF tones", "decoder": "data", "sub": "auto", "mode": None,
                    "conf": 0.8}
        # SSTV / WEFAX: a single swept tone between 1100 and 2300 Hz
        z = signal.hilbert(signal.sosfilt(signal.butter(4, (1000, 2500), "bandpass", fs=FS, output="sos"), a))
        inst = np.diff(np.unwrap(np.angle(z))) * FS / (2 * np.pi)
        inst = signal.medfilt(inst[200:], 9)
        amp = np.abs(z[201:])
        steady = float(np.std(amp) / (np.mean(amp) + 1e-12))
        in_band = float(np.mean((inst > 1100) & (inst < 2350)))
        if in_band < 0.85 or steady > 0.45:
            return None
        sync = float(np.mean(np.abs(inst - 1200) < 60))
        pix = float(np.mean((inst > 1450) & (inst < 2350)))
        spread = float(np.std(inst[(inst > 1450) & (inst < 2350)])) if pix > 0.1 else 0.0
        if 0.008 < sync < 0.25 and pix > 0.55 and sstv_possible(freq):
            return {"kind": "SSTV", "label": "SSTV picture", "decoder": "sstv", "sub": "auto", "mode": None,
                    "conf": 0.85}
        if sync < 0.01 and pix > 0.85 and spread > 120 and mode in ("USB", "LSB"):
            return {"kind": "WEFAX", "label": "Weather fax (WEFAX)", "decoder": "wefax", "sub": "auto",
                    "mode": None, "conf": 0.8}
        return None
