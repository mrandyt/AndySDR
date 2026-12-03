"""Weather balloon hunter: finds a radiosonde anywhere in 400 - 406 MHz, locks on to it, keeps its gain right.

UK sondes (Vaisala RS41) can be on any 100 kHz channel in 401 - 406 MHz and the channel changes from launch to
launch, so the hunter looks for itself:

  scan    the RSP2 steps across the band in four 2.4 MHz views; in each, signals standing 10 dB above the noise are
          noted (a sonde is a steady ~10 kHz wide carrier for the whole two-hour flight).
  try     each new signal, strongest first, is tuned in NFM with the RS41 decoder listening; a sonde sends a frame
          every second, so if no frame arrives within a few seconds it is not a sonde: it is set aside for a while.
  track   a signal that gave frames is followed.  Every couple of minutes the gain is nudged up or down and kept
          where the most frames decode (with a full second-by-second stream either way, the lower gain is kept:
          less chance of overload as the balloon rises).  No frames for 90 s: the balloon has landed, burst out of
          range or faded - back to scanning.

The engine feeds tick() with the spectrum and the decoder's frame count, and carries out what it returns.
"""
import numpy as np

BAND = (400.05e6, 406.0e6)
HOPS = (400.9e6, 402.6e6, 404.3e6, 406.0e6)       # 2.4 MHz views, edges overlapping, 399.9 - 407.0 MHz
USABLE = 0.42                                       # fraction of the sample rate either side of centre that is clean
DWELL_S = 1.6                                       # time on each view before reading it (the spectrum settles)
PEAK_DB = 4.0                                       # after averaging over a sonde's ~10 kHz width
SMOOTH_HZ = 8e3
HINT_ASIDE_S = 3 * 60                               # a SondeHub balloon not heard yet is tried again this often
MERGE_HZ = 15e3
TRY_S = 9.0
SET_ASIDE_S = 20 * 60                               # a signal that is not a sonde is not tried again for this long
LOST_S = 90.0
LOST_SET_ASIDE_S = 30 * 60
GAIN_EVERY_S = 120.0
GAIN_TEST_S = 30.0
GAIN_STEP = 8.0
GAIN_RANGE = (20.0, 85.0)


def find_signals(spec_db, center, fs, band=BAND, peak_db=PEAK_DB):
    """Signals standing peak_db above the noise in one view: [(freq Hz, dB above noise)], strongest first."""
    s = np.asarray(spec_db, dtype=float)
    n = len(s)
    if n < 16:
        return []
    k = max(1, int(round(SMOOTH_HZ / (fs / n))))
    if k > 1:                                       # a sonde spreads over ~10 kHz: average across that before judging
        s = 10 * np.log10(np.convolve(10 ** (s / 10), np.ones(k) / k, mode="same"))
    floor = float(np.median(s))
    f = center - fs / 2 + (np.arange(n) + 0.5) * fs / n
    ok = (np.abs(f - center) < USABLE * fs) & (f >= band[0]) & (f <= band[1]) & (s > floor + peak_db)
    found = []
    half = floor + peak_db / 2
    i, idx = 0, np.where(ok)[0]
    seen = np.zeros(n, bool)
    for i in idx:                                   # each signal: the middle of the run of bins it covers
        if seen[i]:
            continue
        a = b = i
        while a > 0 and s[a - 1] > half:
            a -= 1
        while b < n - 1 and s[b + 1] > half:
            b += 1
        seen[a:b + 1] = True
        found.append((float((f[a] + f[b]) / 2), float(np.max(s[a:b + 1]) - floor)))
    found.sort(key=lambda x: -x[1])
    merged = []
    for fr, d in found:
        if all(abs(fr - m[0]) > MERGE_HZ for m in merged):
            merged.append((round(fr / 1e3) * 1e3, d))
    return merged


class SondeHunter:
    def __init__(self, start_gain=50.0):
        self.state = "scan"
        self.hop = 0
        self.hop_t = None
        self.cands = {}                 # freq -> dB, found in this sweep
        self.aside = {}                 # freq -> until when it is not tried
        self.freq = None                # the signal being tried / tracked
        self.t_state = 0.0
        self.frames0 = 0
        self.last_frames = 0
        self.last_frame_t = 0.0
        self.gain = float(start_gain)
        self.gain_test = None           # {"from", "to", "t0", "frames0", "base_rate"}
        self.gain_t = 0.0
        self.next_up = True             # gain tests take turns: a step up, then a step down
        self.rate_win = []              # (t, frames) while tracking
        self.found = []                 # tracked sondes this run: freq
        self.note = "looking"
        self._prev_frames = 0
        self.hints = []                 # balloons SondeHub says are up near you: [{"freq", "serial", "km", "alt"}]

    def set_hints(self, hints):
        self.hints = sorted(hints or [], key=lambda h: h.get("km") or 1e9)

    # ------------------------------------------------------------------ helpers
    def _aside(self, f, now, secs):
        self.aside[round(f / 1e3) * 1e3] = now + secs

    def _is_aside(self, f, now):
        return any(abs(f - k) < MERGE_HZ and now < t for k, t in self.aside.items())

    def _rate(self, now, secs):
        """Frames per second over the last secs while tracking."""
        w = [x for x in self.rate_win if now - x[0] <= secs]
        if len(w) < 2 or w[-1][0] - w[0][0] < secs * 0.6:
            return None
        return (w[-1][1] - w[0][1]) / max(1e-6, w[-1][0] - w[0][0])

    def status(self):
        return {"state": self.state, "freq": self.freq, "gain": round(self.gain, 1), "note": self.note,
                "found": list(self.found), "up": len(self.hints)}

    # ------------------------------------------------------------------ the loop
    def tick(self, now, spec_db, center, fs, frames):
        """Called about once a second.  Returns a list of commands: {"center": Hz}, {"tune": Hz}, {"gain": dB},
        {"event": text}."""
        out = []
        if frames < self._prev_frames:                  # the decoder was restarted: its count starts again
            self.frames0 = self.last_frames = 0
            self.rate_win = []
        self._prev_frames = frames
        if self.state == "scan":
            if self.hop == 0 and self.hop_t is None:          # before each sweep: balloons SondeHub knows are up
                for h in self.hints:
                    if not self._is_aside(h["freq"], now):
                        out = self._try(h["freq"], now, frames)
                        self.hint = h
                        self.note = (f"checking {h['freq'] / 1e6:.3f} MHz - SondeHub: {h.get('serial', '?')}"
                                     + (f", {h['km']:.0f} km away" if h.get("km") is not None else "")
                                     + (f", {h['alt'] / 1000:.1f} km up" if h.get("alt") is not None else ""))
                        return out
            if self.hop_t is None:
                self.hop_t = now
                self.note = f"looking around {HOPS[self.hop] / 1e6:.1f} MHz"
                return [{"center": HOPS[self.hop]}]
            if now - self.hop_t < DWELL_S or abs(center - HOPS[self.hop]) > 1e3:
                return out
            for f, d in find_signals(spec_db, center, fs):
                if not self._is_aside(f, now):
                    self.cands[f] = max(d, self.cands.get(f, 0.0))
            self.hop += 1
            if self.hop < len(HOPS):
                self.hop_t = now
                self.note = f"looking around {HOPS[self.hop] / 1e6:.1f} MHz"
                return [{"center": HOPS[self.hop]}]
            self.hop, self.hop_t = 0, None                   # a whole sweep done
            if not self.cands:
                return out
            f = max(self.cands, key=self.cands.get)
            self.cands.pop(f)
            return self._try(f, now, frames)
        if self.state == "try":
            if frames > self.frames0:
                self.state = "track"
                self.last_frame_t = now
                self.last_frames = frames
                self.gain_t = now
                self.rate_win = [(now, frames)]
                if self.freq not in self.found:
                    self.found.append(self.freq)
                self.note = f"tracking a balloon on {self.freq / 1e6:.3f} MHz"
                return [{"event": f"Weather balloon found on {self.freq / 1e6:.3f} MHz - tracking it"}]
            if now - self.t_state >= TRY_S:
                hinted = any(abs(self.freq - h["freq"]) < MERGE_HZ for h in self.hints)
                self._aside(self.freq, now, HINT_ASIDE_S if hinted else SET_ASIDE_S)
                nxt = [f for f in sorted(self.cands, key=self.cands.get, reverse=True) if not self._is_aside(f, now)]
                if nxt:
                    self.cands.pop(nxt[0])
                    return self._try(nxt[0], now, frames)
                self.cands = {}
                self.state, self.freq = "scan", None
                return out
            return out
        # track
        if frames > self.last_frames:
            self.last_frames = frames
            self.last_frame_t = now
        self.rate_win.append((now, frames))
        self.rate_win = [x for x in self.rate_win if now - x[0] <= 300]
        if now - self.last_frame_t > LOST_S:
            lost = self.freq
            self._aside(lost, now, HINT_ASIDE_S if any(abs(lost - h["freq"]) < MERGE_HZ for h in self.hints) else LOST_SET_ASIDE_S)
            self.state, self.freq, self.gain_test = "scan", None, None
            self.hop, self.hop_t = 0, None
            self.note = "balloon lost - looking again"
            return [{"event": f"Weather balloon on {lost / 1e6:.3f} MHz lost (landed or out of range) - looking for others"}]
        return out + self._regulate(now)

    def _try(self, f, now, frames):
        self.state, self.freq, self.t_state, self.frames0 = "try", f, now, frames
        self.note = f"checking {f / 1e6:.3f} MHz"
        return [{"tune": f}]

    def _regulate(self, now):
        """Gain: try a step up or down for GAIN_TEST_S, keep it if more frames decode (or as many with less gain)."""
        gt = self.gain_test
        if gt is None:
            if now - self.gain_t < GAIN_EVERY_S:
                return []
            base = self._rate(now, GAIN_TEST_S)
            if base is None:
                return []
            up = self.next_up if base < 0.9 else False                 # a full stream already: only try less gain
            self.next_up = not self.next_up
            to = self.gain + (GAIN_STEP if up else -GAIN_STEP)
            if not GAIN_RANGE[0] <= to <= GAIN_RANGE[1]:
                to = self.gain - GAIN_STEP if up else self.gain + GAIN_STEP
            to = min(GAIN_RANGE[1], max(GAIN_RANGE[0], to))
            if to == self.gain:
                self.gain_t = now
                return []
            self.gain_test = {"from": self.gain, "to": to, "t0": now, "base": base}
            self.gain = to
            return [{"gain": to}]
        if now - gt["t0"] < GAIN_TEST_S:
            return []
        rate = self._rate(now, GAIN_TEST_S * 0.8) or 0.0
        self.gain_test = None
        self.gain_t = now
        better = rate > gt["base"] + 0.05 or (abs(rate - gt["base"]) <= 0.05 and gt["to"] < gt["from"])
        if better:
            return [{"event": f"Balloon gain {gt['to']:.0f} kept ({rate:.2f} frames/s, was {gt['base']:.2f})"}]
        self.gain = gt["from"]
        return [{"gain": gt["from"]}]
