"""A second receiver used only for 137 MHz weather-satellite passes (Meteor LRPT).

Typical set-up: the RSP2 Pro stays free for normal listening while a cheap RTL-SDR dongle (a Nooelec NESDR SMArt v5, say)
on its own 137 MHz antenna records the pass.  The dongle is opened when a pass starts and let go of when it ends, so it
never gets in the way of anything else.  The recording goes through the same decoder path (SatDump) as before.

If the dongle is not plugged in, is the same one the main radio uses, or fails to open, the scheduler simply gives the
pass to the main radio as it always did.
"""
import logging
import os
import shutil
import threading
import time

import numpy as np

from . import devices, framesnr, freqcheck, gaincal, passlog, sstvrescue
from .config import data_dir
from .decoders import DecoderManager
from .dsp import DisplaySpectrum, Receiver, Spectrum, display_bytes

log = logging.getLogger("andysdr.satrx")
from .quietlog import swallowed  # noqa: E402

BLOCK_SECONDS = 0.05
SAMPLE_RATE = 1200000            # a whole multiple of 240 kS/s, and easy on a USB hub
ENUM_EVERY = 20.0                # seconds between looks for the dongle
RETRY_AFTER_FAIL = 180.0         # after a failed start, leave the pass to the main radio for a while
SPEC_MIN_DB, SPEC_MAX_DB = -130.0, -10.0       # same scale as the main spectrum
SPEC_EVERY = 3                    # send every 3rd block (about 7 pictures a second) to the screens
PREVIEW_SECONDS = 90              # a "live view" test stops by itself (unless a longer time is chosen)
PREVIEW_MAX_SECONDS = 4 * 3600    # "until I stop it" is still ended after 4 hours so a forgotten view cannot hold the dongle for ever
PREVIEW_FREQ = 137900000
ACTIONS = ("lrpt",)              # what this receiver records (137 MHz Meteor pictures)

# the settings configure() writes, keyed by the name used in a satrx_cfg request
SETTINGS = {"enabled": "satrx_enabled", "device": "satrx_device", "gain": "satrx_gain",
            "gain_mode": "satrx_gain_mode", "both": "satrx_both", "bias": "satrx_bias", "ppm": "satrx_ppm"}


def takes(sid, sat):
    """Does this second receiver record that satellite?  Only the 137 MHz LRPT ones."""
    return sat.get("action") in ACTIONS and sat.get("kind") != "geo"



GAIN_ALIVE_DB = 1.5        # lowest to highest gain must raise the level at least this much (a healthy Nooelec: 7 dB+)


class FrozenTuner(Exception):
    pass

class SatRx:
    def __init__(self, radio, tag="rx2"):
        self.radio = radio
        self.s = radio.s
        self.tag = tag            # "rx2" the dipole; "rx3" the discone dongle when it helps with a pass (PassRx3)
        self.lock = threading.RLock()
        self.passlog = passlog.PassLog(os.path.join(data_dir(), f"passes_{tag}.jsonl"))
        self.decoders = DecoderManager(self.s, self._emit, tag=tag)
        self.decoders.freq_fn = lambda: self.freq
        self.decoders.job_fn = lambda: self.job
        self.decoders.rate_fn = lambda: self.fs
        self.decoders.pass_done = self._pass_images_done
        self.dev = None
        self.rx = None
        self.spec = Spectrum(2048)
        self.dspec = DisplaySpectrum()
        self.gcal = None          # a gain calibration sweep in progress
        self.thread = None
        self.gen = 0
        self.job = None
        self.freq = 0
        self.fs = SAMPLE_RATE
        self.discard = 0
        self.pass_el = None
        self.pass_meter = None
        self.freq_check = None    # whether this receiver is really on the frequency the orbit says
        self.job_gain = None
        self.pass_images = 0
        self.snr = None
        self.snr_hist = []
        self.recent_images = []
        self.cur_el = None
        self.cur_range = None
        self.t_start = 0.0
        self._blk = 0
        self._live_t = 0.0
        self.preview_secs = PREVIEW_SECONDS
        self.preview_open = False
        self._live_snr_t = 0.0
        self.view_bw = 60e3
        self.last_error = ""
        self.fail_until = 0.0
        self._found = ([], 0.0)         # (devices, when)
        self._gain_range = (0.0, 49.6)

    # ------------------------------------------------------------------ settings
    def cfg(self):
        s = self.s
        mode = str(s.get("satrx_gain_mode", "fixed"))
        return {"enabled": bool(s.get("satrx_enabled", False)), "device": str(s.get("satrx_device", "") or ""),
                "gain": float(s.get("satrx_gain", 38.0)), "gain_mode": mode if mode in ("fixed", "auto") else "fixed",
                "both": bool(s.get("satrx_both", False)),
                "bias": bool(s.get("satrx_bias", False)), "ppm": int(s.get("satrx_ppm", 0) or 0)}

    def configure(self, who="", **kw):
        """Change the second receiver's settings.

        Every setting this actually changes is written to the log with its old and new value and who asked, so that a
        setting which turns out later to have moved on its own (the "use both receivers" tickbox has done this twice)
        can be traced back to the request that moved it.
        """
        s = self.s
        before = {name: s.get(name) for name in SETTINGS.values()}
        if "enabled" in kw:
            s["satrx_enabled"] = bool(kw["enabled"])
        if "device" in kw:
            s["satrx_device"] = str(kw["device"] or "")
        if "gain" in kw:
            lo, hi = self._gain_range
            s["satrx_gain"] = max(lo, min(hi, float(kw["gain"])))
        if "gain_mode" in kw:
            s["satrx_gain_mode"] = "auto" if kw["gain_mode"] == "auto" else "fixed"
        if "both" in kw:
            s["satrx_both"] = bool(kw["both"])
        if "bias" in kw:
            s["satrx_bias"] = bool(kw["bias"])
        if "ppm" in kw:
            s["satrx_ppm"] = max(-200, min(200, int(float(kw["ppm"]))))
        s.save()
        for name in SETTINGS.values():
            old, now = before[name], s.get(name)
            if old != now:
                log.info("second receiver: %s %r -> %r  (asked by %s)", name, old, now, who or "?")
        self.fail_until = 0.0
        self._found = ([], 0.0)

    # ------------------------------------------------------------------ finding the dongle
    def _main_key(self):
        d = getattr(self.radio, "dev", None)
        return getattr(d, "key", None)

    def _enumerate(self, force=False):
        found, when = self._found
        if self.job is not None and found:
            # We hold a dongle open (a live view or a pass).  Windows will not read an open dongle's serial number a second
            # time, so a fresh scan would lose our own dongle (it shows up as rtlsdr:0) and a pass that came due during a
            # live view would be silently handed to the main radio.  Keep the list from before we opened it.
            return found
        if force or time.time() - when > ENUM_EVERY:
            try:
                found = list(devices.list_rtl_native())
            except Exception as e:                   # noqa: BLE001
                log.warning("second receiver: looking for dongles: %s", e)
                found = []
            self._found = (found, time.time())
        return found

    def candidates(self, force=False):
        """RTL-SDR dongles the main radio is not using (each dongle appears once by serial and once by USB position)."""
        mine = self._main_key()
        rx3 = getattr(self.radio, "rx3", None)
        third = rx3.key() if rx3 is not None else None
        found = self._enumerate(force)
        rx4 = getattr(self.radio, "rx4", None)
        rx5 = getattr(self.radio, "rx5", None)
        taken = {mine, third, rx4.cfg()["device"] if rx4 is not None and rx4.cfg()["enabled"] else None,
                 rx5.cfg()["device"] if rx5 is not None and rx5.cfg()["enabled"] else None}
        tidx = {getattr(d, "index", None) for d in found if d.key in taken} - {None}      # also hide the other twin of a dongle already in use
        return [d for d in found if d.key not in taken and getattr(d, "index", None) not in tidx]

    def choose(self):
        want = self.cfg()["device"]
        cands = self.candidates()
        if want:
            for d in cands:
                if d.key == want:
                    return d
            return None                              # the chosen one is not there (never silently use another)
        return cands[0] if cands else None

    def usable(self):
        """Switched on, a dongle is there, the last start did not fail just now."""
        if not self.cfg()["enabled"] or time.time() < self.fail_until:
            return False
        return self.choose() is not None

    def busy(self):
        return self.job is not None

    def gain_range(self):
        return self._gain_range

    def pass_gain(self, sid):
        """(gain, mode) for the next pass: the fixed gain, or what 'Learn the best' picks."""
        c = self.cfg()
        if c["gain_mode"] == "auto":
            lo, hi = self._gain_range
            return passlog.suggest_gain(self.passlog.for_sat(sid), c["gain"], lo, hi), "auto"
        return c["gain"], "fixed"

    # ------------------------------------------------------------------ plumbing
    def _emit(self, kind, payload):
        if kind == "image":
            if self.passlog.open_key:
                self.pass_images += 1
            try:
                self.recent_images = ([payload["file"]] + [f for f in self.recent_images if f != payload["file"]])[:8]
            except Exception:                        # noqa: BLE001
                swallowed(log, "satrx:193")
        self.radio._emit(kind, payload)

    @staticmethod
    def _level_db(dev, secs=0.15):
        dev.read(int(SAMPLE_RATE * 0.1))                     # let the new gain settle
        x = dev.read(int(SAMPLE_RATE * secs))
        if x is None or not len(x):
            return None
        return 10.0 * np.log10(float(np.mean(np.abs(x) ** 2)) + 1e-12)

    def _gain_alive(self, dev):
        """A working dongle gets louder (at least its own noise) when the gain goes up; a frozen tuner does not
        (3-4 Dec: the Nooelec sat at the same level from 0 to 49.6 dB and heard nothing for a night of passes).
        Takes about a second at the start of a pass.  True when it responds, or when it cannot be measured."""
        want = dev.gain                                      # set_gain overwrites dev.gain, so remember the pass gain and
        try:                                                 # always put it back - otherwise the probe leaves it at max
            lo, hi = dev.gain_range()
            if not hi > lo:
                return True
            for attempt in range(2):
                dev.set_gain(lo)
                a = self._level_db(dev)
                dev.set_gain(hi)
                b = self._level_db(dev)
                dev.set_gain(want)
                if a is None or b is None:
                    return True
                if b - a >= GAIN_ALIVE_DB:
                    return True
                log.warning("second receiver: level %.1f dB at gain %.0f, %.1f dB at %.0f - trying the dongle again",
                            a, lo, b, hi)
                if attempt == 0:                              # a fresh open re-initialises the tuner: often enough
                    dev.close()
                    time.sleep(0.5)
                    dev.open()
                    dev.set_sample_rate(SAMPLE_RATE)
                    dev.set_center(dev.center)
                    dev.set_gain(want)
            return False
        except Exception:                                    # noqa: BLE001
            log.exception("second receiver gain check")
            try:
                dev.set_gain(want)
            except Exception:                                # noqa: BLE001
                pass
            return True

    def _event(self, level, text):
        self.radio._emit("event", {"level": level, "text": text})

    def _hw_center_for(self, f, fs):
        return int(f + fs * 0.25)                    # keep the signal away from the DC spike at the centre

    # ------------------------------------------------------------------ a pass
    def begin_job(self, job):
        """Open the dongle and start recording.  False = it could not be done (the main radio should take the pass)."""
        if self.job is not None and self.job.get("preview"):
            self.end_job("live view ended for a pass")       # a test view never stands in the way of a real pass
        with self.lock:
            if self.job is not None:
                return False
            dev = self.choose()
            if dev is None:
                self.last_error = "second receiver not found"
                self.fail_until = time.time() + RETRY_AFTER_FAIL
                return False
            c = self.cfg()
            reset_tried = False
            try:
                while True:
                    try:
                        dev.sample_rate = SAMPLE_RATE
                        dev.center = self._hw_center_for(job["freq"], SAMPLE_RATE)
                        dev.gain = float(job.get("gain") if job.get("gain") is not None else c["gain"])
                        dev.agc = False
                        dev.bias = c["bias"]
                        dev.open()
                        if dev.sample_rate != SAMPLE_RATE:
                            dev.set_sample_rate(SAMPLE_RATE)
                        dev.set_ppm(c["ppm"])
                        lo, hi = dev.gain_range()
                        if hi > lo:
                            self._gain_range = (lo, hi)
                        dev.set_gain(dev.gain)
                        if not self._gain_alive(dev):
                            raise FrozenTuner("its gain has no effect - the tuner looks frozen")
                        dev.async_read = True        # an unbroken stream: a picture needs every sample, not most of them
                        break
                    except FrozenTuner:
                        try:
                            dev.close()
                        except Exception:            # noqa: BLE001
                            swallowed(log, "satrx:frozen")
                        log.warning("second receiver: gain makes no difference to the signal level - tuner frozen")
                        if reset_tried or not self.s.get("satrx_autoreset", True):
                            # already tried a reset this attempt, or auto-reset is switched off: tell the user to replug
                            self.last_error = "tuner frozen - unplug the Nooelec's USB for 10 s and plug it back in"
                            self.fail_until = time.time() + RETRY_AFTER_FAIL
                            self._event("error", "Second receiver (Nooelec) is still frozen after a software reset. "
                                                 "Unplug its USB for 10 seconds and plug it back in.")
                            return False
                        # first freeze: try to reset the dongle's USB in software, so it recovers with nobody at home
                        reset_tried = True
                        self._event("warn", "Second receiver (Nooelec) looks frozen - trying a software reset of its USB…")
                        try:
                            from . import usbreset
                            ok, detail = usbreset.reset_dongle(getattr(dev, "serial", "") or "")
                        except Exception:            # noqa: BLE001
                            ok, detail = False, "reset error"
                        if not ok:
                            self.last_error = "tuner frozen - unplug the Nooelec's USB for 10 s and plug it back in"
                            self.fail_until = time.time() + RETRY_AFTER_FAIL
                            log.warning("second receiver: software reset did not clear the freeze (%s)", detail)
                            self._event("error", f"Second receiver (Nooelec) is frozen and a software reset didn't clear it "
                                                 f"({detail}). Unplug its USB for 10 seconds and plug it back in.")
                            return False
                        log.info("second receiver: software USB reset (%s) - re-opening", detail)
                        time.sleep(4.0)              # Windows needs a moment to re-enumerate the dongle
                        dev = self.choose()
                        if dev is None:
                            self.last_error = "second receiver not found after the reset"
                            self.fail_until = time.time() + RETRY_AFTER_FAIL
                            self._event("warn", "Reset the dipole, but it hasn't come back yet - it may need a few seconds, "
                                                "or a physical unplug/replug.")
                            return False
                        self._event("info", "Reset the dipole in software - trying it again.")
            except Exception as e:                   # noqa: BLE001
                log.exception("second receiver open")
                try:
                    dev.close()
                except Exception:                    # noqa: BLE001
                    swallowed(log, "satrx:236")
                self.last_error = f"could not open {dev.label}: {e}"
                self.fail_until = time.time() + RETRY_AFTER_FAIL
                self._event("warn", f"Second receiver {self.last_error} - the main radio will take the pass")
                return False
            self.last_error = ""
            self.dev = dev
            self.fs = SAMPLE_RATE
            self.rx = Receiver(self.fs)
            self.spec = Spectrum(2048)
            self.freq = int(job["freq"])
            self.job = job
            self.discard = 3
            self.snr = None
            self.snr_hist = []
            self.cur_el = self.cur_range = None
            self.t_start = time.time()
            self._blk = 0
            self.pass_images = 0
            self.job_gain = float(dev.gain)
            self.pass_meter = passlog.PassMeter(self.pass_el)
            # the correction already set goes with it: the advice must be "change -46 to +44", not "set +90" (7 Dec)
            self.freq_check = freqcheck.Tracker(self._nominal_freq(job), self.tag, cur_ppm=self.cfg()["ppm"])
            if job.get("action") != "lrpt":
                self.freq_check = None                   # an FM voice-width signal that is off most of the time: nothing to measure
            self._fc_t = 0.0
            self.passlog.open_key = job.get("id")
            self.decoders.pass_key = job.get("id")
            self.decoders.pass_northbound = bool(job.get("northbound"))
            self.decoders.start(job.get("action") or "lrpt", "auto")
            self.gen += 1
            self.thread = threading.Thread(target=self._run, args=(self.gen,), name="satrx", daemon=True)
            self.thread.start()
            log.info("second receiver: %s, gain %.1f (%s), %.4f MHz", dev.label, self.job_gain, job.get("gain_mode"), self.freq / 1e6)
            self._event("info", f"Second receiver recording: {dev.label}, gain {self.job_gain:.1f} dB")
            return True

    def set_gain(self, g):
        """Change the RF gain by hand - also while the dongle is working (a pass or a live view); it is remembered."""
        lo, hi = self._gain_range
        g = max(lo, min(hi, float(g)))
        if self.s.get("satrx_gain") == g:                # the same gain again: nothing to do (no settings write, no retune)
            return
        self.s["satrx_gain"] = g
        try:
            self.s.save()
        except Exception:                            # noqa: BLE001
            log.exception("settings not saved")
        with self.lock:
            dev = self.dev
            if self.job is not None and dev is not None:
                try:
                    dev.set_gain(g)
                    self.job_gain = float(dev.gain)
                except Exception as e:               # noqa: BLE001
                    log.warning("second receiver gain: %s", e)
        self._push_live(force=True)
        return g

    def begin_preview(self, freq=None, bw=None, secs=None):
        """A short live view (no recording) so the antenna and dongle can be seen working any time.
        `freq` (Hz) and `bw` (Hz, the width the signal meter measures) let it be pointed at any steady signal.
        `secs` is how long to watch: None = 90 s, 0 = until stopped (ended after 4 h at the latest)."""
        try:
            freq = int(float(freq)) if freq else PREVIEW_FREQ
            bw = float(bw) if bw else 60e3
            secs = PREVIEW_SECONDS if secs is None else int(float(secs))
        except (TypeError, ValueError):
            return False, "That frequency was not understood"
        if not 30e6 <= freq <= 1.7e9:
            return False, "Choose a frequency between 30 and 1700 MHz"
        bw = max(4e3, min(100e3, bw))
        secs = PREVIEW_MAX_SECONDS if secs <= 0 else max(10, min(PREVIEW_MAX_SECONDS, secs))
        if self.job is not None:
            return False, ("A pass is being recorded right now - the live view below is already showing it"
                           if not self.job.get("preview") else "The live view is already running")
        with self.lock:
            dev = self.choose()
            if dev is None:
                return False, "The second receiver is not ready - press Check it"
            c = self.cfg()
            try:
                dev.sample_rate = SAMPLE_RATE
                dev.center = self._hw_center_for(freq, SAMPLE_RATE)
                dev.gain = float(c["gain"])
                dev.agc = False
                dev.bias = c["bias"]
                dev.open()
                if dev.sample_rate != SAMPLE_RATE:
                    dev.set_sample_rate(SAMPLE_RATE)
                dev.set_ppm(c["ppm"])
                dev.set_gain(dev.gain)
                dev.async_read = True
            except Exception as e:                   # noqa: BLE001
                try:
                    dev.close()
                except Exception:                    # noqa: BLE001
                    swallowed(log, "satrx:328")
                self.last_error = f"could not open {dev.label}: {e}"
                return False, self.last_error
            self.last_error = ""
            self.dev = dev
            self.fs = SAMPLE_RATE
            self.rx = None
            self.spec = Spectrum(2048)
            self.freq = freq
            self.view_bw = bw
            self.preview_secs = secs
            self.preview_open = secs >= PREVIEW_MAX_SECONDS
            self.job = {"id": "preview", "name": "Live view", "preview": True, "freq": freq}
            self.pass_meter = None
            self.discard = 3
            self.snr = None
            self.snr_hist = []
            self.cur_el = self.cur_range = None
            self.t_start = time.time()
            self._blk = 0
            self.job_gain = float(dev.gain)
            self.gen += 1
            self.thread = threading.Thread(target=self._run, args=(self.gen,), name="satrx-view", daemon=True)
            self.thread.start()
        self._push_live(force=True)
        return True, (f"Live view on {freq / 1e6:.3f} MHz until you stop it" if self.preview_open
                      else f"Live view on {freq / 1e6:.3f} MHz for {self.preview_secs} s")

    # ------------------------------------------------------------------ finding the best gain for this dongle
    FREQ_CHECK_EVERY_S = 6.0   # how often to check where the carrier really is during a pass
    GCAL_STUCK = 8.0           # no readings for this long means the dongle has stopped: give up on the sweep
    GCAL_SETTLE = 0.45
    GCAL_READ = 0.35

    def gaincal_start(self, freq=None):
        """Sweep this dongle's gain at the Meteor frequency and find where the aerial, not the dongle, is the limit."""
        if self.busy():
            return False, "The second receiver is busy - try again when the pass or live view has finished."
        ok, msg = self.begin_preview(freq or PREVIEW_FREQ, 100e3, 90)
        if not ok:
            return False, msg
        lo, hi = self._gain_range
        dev = self.dev
        gains = gaincal.plan(lo, hi, getattr(dev, "gain_steps", None))
        self.gcal = {"gains": gains, "i": -1, "t": 0.0, "pts": [], "buf": [],
                     "was": float(self.s.get("satrx_gain", 38.0)), "freq": int(self.freq),
                     "dev": getattr(dev, "key", "") or ""}
        log.info("second receiver gain test: %d steps from %.1f to %.1f dB at %.4f MHz",
                 len(gains), gains[0], gains[-1], self.freq / 1e6)
        self._gcal_next(time.time())
        return True, ""

    def gaincal_stop(self, why="stopped"):
        g, self.gcal = self.gcal, None
        if g:
            try:
                self.set_gain(g["was"])
            except Exception:                        # noqa: BLE001
                swallowed(log, "satrx:386")
            self.radio._emit("satgaincal", {"running": False, "why": why})
            self.stop_preview()

    def _gcal_next(self, now):
        g = self.gcal
        if g is None:
            return
        g["i"] += 1
        if g["i"] >= len(g["gains"]):
            self._gcal_finish()
            return
        g["t"] = now
        g["buf"] = []
        try:
            self.set_gain(float(g["gains"][g["i"]]))
        except Exception:                            # noqa: BLE001
            log.exception("second receiver gain test")
            self.gaincal_stop("the dongle would not change gain")
            return
        self.radio._emit("satgaincal", {"running": True, "step": g["i"] + 1, "steps": len(g["gains"]),
                                        "gain": g["gains"][g["i"]]})

    def _gcal_watch(self, now):
        """Abandon a sweep that has stopped getting readings - see the same method in `engine`."""
        g = self.gcal
        if g is None or g["t"] <= 0.0 or now - g["t"] < self.GCAL_STUCK:
            return
        log.warning("second receiver gain test: no spectrum for %.1f s at step %d of %d - abandoning",
                    now - g["t"], g["i"] + 1, len(g["gains"]))
        self.gaincal_stop("the dongle stopped sending samples part-way through, so the test was abandoned and the gain "
                          "put back. Worth checking no other program has it open, then trying again.")

    def _gcal_tick(self, spec_db, now):
        g = self.gcal
        if g is None:
            return
        if now - g["t"] < self.GCAL_SETTLE:
            return
        g["buf"].append(float(np.median(spec_db)))
        if now - g["t"] < self.GCAL_SETTLE + self.GCAL_READ:
            return
        g["pts"].append((g["gains"][g["i"]], float(np.median(g["buf"])) if g["buf"] else None))
        self._gcal_next(now)

    def _gcal_finish(self):
        g, self.gcal = self.gcal, None
        res = gaincal.choose(g["pts"], keep=g["was"])
        if not res:
            self.set_gain(g["was"])
            self.radio._emit("satgaincal", {"running": False, "why": "not enough readings to decide"})
            self.stop_preview()
            return
        res.update(freq=g["freq"], dev=g["dev"], when=int(time.time()), was=g["was"], band="Meteor 137 MHz")
        self.set_gain(float(res["gain"]))
        log.info("second receiver gain test: %.1f dB chosen at %.4f MHz - %s", res["gain"], g["freq"] / 1e6, res["why"])
        log.info("gain test readings (gain dB -> noise floor dBFS): %s",
                 ", ".join(f"{a:.1f}->{b:.1f}" for a, b in res["points"]))
        self.radio._emit("satgaincal", dict(res, running=False, done=True))
        self.radio._emit("event", {"level": "info",
                                   "text": f"Second receiver RF gain set to {res['gain']:.0f} dB. {res['why']}"})
        self.stop_preview()

    def stop_preview(self):
        if self.job is not None and self.job.get("preview"):
            self.end_job("live view stopped")
            self._push_live(force=True)

    def retune_job(self, f):
        """Follow the Doppler shift without restarting anything."""
        with self.lock:
            dev = self.dev
            if not self.job or not dev:
                return
            f2 = int(f)
            if f2 == self.freq:
                return
            self.freq = f2
            if abs(f2 - dev.center) > self.fs * 0.42:
                dev.set_center(self._hw_center_for(f2, self.fs))
                self.discard = 2

    def end_job(self, why=None):
        if self.gcal is not None:                    # the sweep lives inside a preview job: it cannot outlive it
            self.gaincal_stop("the gain test ended early because the second receiver stopped - the gain was put back")
        with self.lock:
            job, self.job = self.job, None
            self.gen += 1
            th, self.thread = self.thread, None
        if th and th is not threading.current_thread():
            th.join(timeout=4)
        with self.lock:
            meter, self.pass_meter = self.pass_meter, None
            fc, self.freq_check = self.freq_check, None
            self.passlog.open_key = None
            had_gain, self.job_gain = self.job_gain, None
            info = None
            if self.dev and not (job and job.get("preview")):
                try:
                    info = self.dev.stream_info() if hasattr(self.dev, "stream_info") else None
                except Exception:                    # noqa: BLE001
                    info = None
                if info and info["wall_s"] > 5:
                    pct = 100.0 * info["got_s"] / info["wall_s"]
                    self.decoders.log(f"Second receiver stream: {info['got_s']:.0f} s of samples in {info['wall_s']:.0f} s ({pct:.1f}%), {info['dropped_s']:.1f} s dropped")
                    log.info("second receiver stream: %s", info)
            if not (job and job.get("preview")):
                try:
                    self.decoders.stop()             # closes the recording and hands it to SatDump
                except Exception:                    # noqa: BLE001
                    log.exception("second receiver decoder stop")
            self.decoders.pass_key = None
            self.decoders.pass_northbound = False
            if self.dev:
                try:
                    self.dev.async_read = False      # the next user of this dongle object starts from the plain reader
                    self.dev.close()
                except Exception:                    # noqa: BLE001
                    swallowed(log, "satrx:504")
                self.dev = None
            self.rx = None
            self.snr = None
            if not job or meter is None:
                self._push_live(force=True)
                return
            sm = meter.summary()
            rec = {"key": job["id"], "sat": job["sat"], "name": str(job["name"]).split(" pass")[0], "action": job.get("action"),
                   "start": int(meter.t0), "end": int(time.time()), "max_el": job.get("max_el"), "gain_mode": job.get("gain_mode"),
                   "stopped": why, "images": self.pass_images, "rx": self.tag, **sm}
            fres = fc.result() if fc is not None else None
            if fres:
                rec["freq_check"] = {k: fres[k] for k in ("median", "ppm", "spread", "n", "verdict")}
                log.info("%s", freqcheck.sentence(fres))
                if fres["verdict"] in ("oscillator", "orbit"):
                    self._event("warn", freqcheck.sentence(fres))
            elif fc is not None:
                log.info("frequency check (rx2): no reading – %d usable readings, need %d", len(fc.rows), freqcheck.MIN_READINGS)
            rec.update(passlog.pass_tags((job or {}).get("max_el"), self._nominal_freq(job or {}), self.s.get("lrpt_filter", True)))
            if rec.get("gain") is None and had_gain is not None:
                rec["gain"] = round(had_gain, 1)
            if info and info["wall_s"] > 5:
                rec["iq_pct"] = round(100.0 * info["got_s"] / info["wall_s"], 1)
            self.pass_images = 0
            if job.get("action") in ("funcube", "satpkt"):
                rec["frames"] = self.decoders.fc_frames
            self.passlog.add(rec)
            if job.get("action") == "lrpt":              # its "usual noise" is for the 137 MHz passes
                try:
                    self.radio._health_pass(self.tag, rec)
                except Exception:                        # noqa: BLE001
                    log.exception("station health (rx2)")
            self._push_live(force=True)
            log.info("second receiver pass report: %s peak %s deg, gain %s, SNR peak %s / typical %s dB (score %s, %d samples), %s",
                     rec["name"], rec.get("max_el"), rec.get("gain"), rec.get("snr_peak"), rec.get("snr_med"), rec.get("score"),
                     rec.get("samples", 0), self.passlog.result(rec))

    def _nominal_freq(self, job):
        """The satellite's own frequency, before Doppler - what the error is measured against."""
        try:
            return float(self.radio.scheduler.sats.cfg()[job["sat"]]["freq"])
        except Exception:                                # noqa: BLE001
            return float(job.get("freq") or 0.0)

    def _pass_images_done(self, key, shown, total, note="", out_dir=None, fill=None):
        self.passlog.set_images(key, shown, total, note, fill)
        try:                                                # what level was actually producing frames, from the .cadu
            framesnr.for_pass(self.passlog, key, out_dir)
        except Exception:                                   # noqa: BLE001
            log.exception("second receiver frame measurement")
        merger = getattr(self.radio, "merger", None)        # if the main radio took this pass too, merge them
        if merger is not None:
            try:
                merger.report(key, out_dir, self.tag)
            except Exception:                               # noqa: BLE001
                log.exception("second receiver merge report")
        rec = self.passlog.find(key)
        if rec:
            log.info("second receiver pass report: %s - %s", rec.get("name"), self.passlog.result(rec))
            try:
                self.radio._emit("pass_done", {"name": rec.get("name"), "rx": self.tag, "images": rec.get("images", 0), "fill": rec.get("fill"),
                                               "max_el": rec.get("max_el"), "poor": bool(rec.get("poor"))})
            except Exception:                        # noqa: BLE001
                log.exception("pass alert")
        try:
            self.radio.scheduler._emit()
        except Exception:                            # noqa: BLE001
            swallowed(log, "satrx:565")

    # ------------------------------------------------------------------ what is done with the samples
    def _show(self, spec_db, iq, dev, fs):
        """A waterfall row for the screen."""
        if self._blk % SPEC_EVERY:
            return
        q = np.clip((spec_db - SPEC_MIN_DB) / (SPEC_MAX_DB - SPEC_MIN_DB) * 255, 0, 255).astype(np.uint8)
        out = {"center": dev.center, "fs": fs, "freq": self.freq, "data": q.tobytes()}
        if "meteor" in getattr(self.radio, "fine_views", ()):
            fine = self.dspec.process(iq)
            if fine is not None:
                out["fine"] = display_bytes(fine, SPEC_MIN_DB, SPEC_MAX_DB)
        self.radio._emit("satspec", out)

    def _feed(self, rx, iq, dev, fs):
        x240 = rx.stage1.process(rx.mixer.process(iq, self.freq - dev.center, fs))
        self.decoders.feed({"iq240": x240, "freq": self.freq})

    # ------------------------------------------------------------------ the sample loop
    def _run(self, gen):
        pending = np.zeros(0, np.complex64)
        last_data = time.time()
        reopened = 0
        dev = self.dev
        while self.gen == gen and self.job is not None and dev is not None:
            fs = self.fs
            block = int(fs * BLOCK_SECONDS)
            try:
                x = dev.read(block - len(pending))
            except Exception:                        # noqa: BLE001
                log.exception("second receiver read")
                x = np.zeros(0, np.complex64)
                time.sleep(0.2)
            self._gcal_watch(time.time())         # runs even when no samples arrive, which is the case it is for
            if len(x):
                last_data = time.time()
            elif time.time() - last_data > 4.0:      # the dongle stopped delivering: try once more, then give up
                if reopened >= 2:
                    self.last_error = "the second receiver stopped delivering samples"
                    self._event("error", "Second receiver stopped delivering samples - pass recording ended")
                    break
                reopened += 1
                try:
                    dev.close()
                    time.sleep(0.5)
                    dev.open()
                    dev.set_sample_rate(self.fs)
                    dev.set_center(self._hw_center_for(self.freq, self.fs))
                    dev.set_gain(dev.gain)
                    self.discard = 2
                except Exception as e:               # noqa: BLE001
                    log.warning("second receiver reopen: %s", e)
                last_data = time.time()
                continue
            pending = np.concatenate((pending, x)) if len(pending) else x
            if len(pending) < block:
                continue
            iq, pending = pending[:block], pending[block:]
            if self.discard > 0:
                self.discard -= 1
                continue
            now = time.time()
            job = self.job
            if job is None or self.gen != gen:       # the pass or live view was ended while this block was being read
                break
            preview = bool(job.get("preview"))
            try:
                spec_db = self.spec.process(iq, alpha=0.6)
                if spec_db is not None:
                    self._blk += 1
                    self._show(spec_db, iq, dev, fs)
                if spec_db is not None and self.gcal is not None:
                    self._gcal_tick(spec_db, now)
                m = self.pass_meter
                if spec_db is not None and (m is not None or preview) and now - self._live_snr_t >= (0.25 if preview else 1.0):
                    self._live_snr_t = now
                    half = self.view_bw if preview else passlog.BAND_HALF_HZ.get(job.get("action") or "lrpt", 60e3)
                    snr = passlog.band_snr(spec_db, dev.center, fs, self.freq, half)
                    fc = self.freq_check
                    if fc is not None and not preview and now - getattr(self, "_fc_t", 0.0) >= self.FREQ_CHECK_EVERY_S:
                        self._fc_t = now
                        try:
                            off = freqcheck.carrier_offset(spec_db, dev.center, fs, self.freq, half)
                            el_now = getattr(self, "cur_el", None)        # pass_el is the look-angle function, not a number
                            fc.add(now - self.t_start, off, el=el_now if isinstance(el_now, (int, float)) else None,
                                   doppler=(self.freq - fc.freq) if fc.freq else None)
                        except Exception:                # noqa: BLE001
                            log.exception("second receiver frequency check")
                    self.snr = None if snr is None else round(snr, 1)
                    if snr is not None:
                        self.snr_hist = (self.snr_hist + [self.snr])[-240:]
                    if m is not None:
                        m.add_noise(float(np.median(spec_db)))
                        m.add(now, snr, self.job_gain)
                    if self.pass_el and not preview:
                        try:
                            la = self.pass_el(now)
                        except Exception:            # noqa: BLE001
                            la = None
                        if la:
                            self.cur_el, self.cur_range = la[0], la[1]
                rx = self.rx
                if not preview and rx is not None:
                    self._feed(rx, iq, dev, fs)
            except Exception:                        # noqa: BLE001
                log.exception("second receiver block")
            self._push_live()
            if preview and now - self.t_start > self.preview_secs:
                break
        if self.job is not None and self.gen == gen:    # ended by itself (not asked to): the scheduler notices job is None
            threading.Thread(target=self.end_job, args=("receiver stopped",), name="satrx-end", daemon=True).start()

    # ------------------------------------------------------------------ for the screen
    def live(self):
        """What the 2nd-receiver screen shows while the dongle is working (sent about once a second)."""
        job = self.job
        if not job:
            return {"on": False, "snr": None, "hist": [], "images": self.pass_images, "recent": self.recent_images[:6]}
        return {"on": True, "preview": bool(job.get("preview")), "name": job.get("name"), "freq": self.freq,
                "gain": self.job_gain, "snr": self.snr, "el": None if self.cur_el is None else round(self.cur_el, 1),
                "range": None if self.cur_range is None else int(self.cur_range), "images": self.pass_images,
                "elapsed": int(time.time() - self.t_start) if self.t_start else 0,
                "left": (max(0, int(self.preview_secs - (time.time() - self.t_start))) if not self.preview_open else None) if job.get("preview") else None,
                "open": bool(job.get("preview") and self.preview_open),
                "bw": self.view_bw if job.get("preview") else None, "hist": self.snr_hist[-120:], "recent": self.recent_images[:6], "max_el": job.get("max_el")}

    def _push_live(self, force=False):
        now = time.time()
        if not force and now - self._live_t < (0.25 if (self.job and self.job.get("preview")) else 1.0):
            return
        self._live_t = now
        try:
            self.radio._emit("satrx_live", self.live())
        except Exception:                            # noqa: BLE001
            swallowed(log, "satrx:684")
    def status(self):
        c = self.cfg()
        cands = self.candidates()
        chosen = self.choose() if c["enabled"] else None
        lo, hi = self._gain_range
        return {"enabled": c["enabled"], "device": c["device"], "gain": c["gain"], "gain_mode": c["gain_mode"],
                "both": c["both"], "bias": c["bias"], "ppm": c["ppm"], "gain_min": lo, "gain_max": hi,
                "devices": [{"key": d.key, "label": d.label} for d in cands],
                "using": chosen.label if chosen else "", "ready": bool(chosen) and time.time() >= self.fail_until,
                "busy": self.busy(), "snr": self.snr, "error": self.last_error,
                "main_is_rtl": getattr(getattr(self.radio, "dev", None), "kind", "") == "rtlsdr",
                "driver": bool(devices.rtl_lib()), "live": self.live(),
                "last": (self.passlog.view(1) or [None])[0], "fail_in": max(0, int(self.fail_until - time.time()))}

    def check(self):
        """Open the dongle for a moment and say what it is.  (Not while it is recording a pass.)"""
        if self.job is not None and self.job.get("preview"):
            self.end_job("live view stopped")
        if self.busy():
            return "warn", "The second receiver is recording a pass - try again afterwards"
        dev = self.choose()
        if dev is None:
            cands = self._enumerate(force=True)
            if not devices.rtl_lib():
                return "error", "The RTL-SDR driver (rtlsdr.dll) was not found"
            if not cands:
                return "warn", "No RTL-SDR dongle found. Plug in the Nooelec and check it uses the WinUSB driver (Zadig)"
            return "warn", "The only RTL-SDR dongle found is the one the main radio is using - the second receiver needs its own"
        try:
            dev.sample_rate = SAMPLE_RATE
            dev.center = 137900000
            dev.open()
            try:
                got = dev.read(int(SAMPLE_RATE * 0.2))
                lo, hi = dev.gain_range()
                if hi > lo:
                    self._gain_range = (lo, hi)
                ok = len(got) > 0
            finally:
                dev.close()
        except Exception as e:                       # noqa: BLE001
            return "error", f"Could not open {dev.label}: {e}"
        if not ok:
            return "error", f"{dev.label} opened but gave no samples"
        self.fail_until = 0.0
        return "info", f"Second receiver OK: {dev.label} (gain {lo:.0f}-{hi:.0f} dB)"

    def shutdown(self):
        if self.job is not None:
            self.end_job("program closed")


class PassRx3(SatRx):
    """The discone dongle helping the dipole with a Meteor pass.

    Meteor is circularly polarised and each straight aerial fades at different moments, so two of them heard together
    fill each other's gaps: both recordings are merged frame by frame afterwards (satmerge).  The discone dongle normally
    runs ADS-B (Receiver 3); for a pass it is handed over here and given back at the end.  Andy, 11 Dec 2026.
    Settings: rx3_passes (on/off), rx3_pass_gain, rx3_pass_max_el (only passes peaking below this; 0 = every pass)."""

    def __init__(self, radio):
        super().__init__(radio, tag="rx3")
        self._gain_range = (0.0, 49.6)

    def cfg(self):
        s = self.s
        rx3 = getattr(self.radio, "rx3", None)
        dev = rx3.cfg()["device"] if rx3 is not None else ""
        return {"enabled": bool(s.get("rx3_passes", False)) and bool(dev), "device": dev,
                "gain": float(s.get("rx3_pass_gain", 40.0)), "gain_mode": "fixed", "both": False,
                "bias": False, "ppm": int(s.get("rx3_pass_ppm", 0) or 0)}

    def wants(self, job):
        """Help with this pass?  Only weaker ones when a ceiling is set: on a high pass the dipole alone is enough."""
        if not self.cfg()["enabled"]:
            return False
        top = float(self.s.get("rx3_pass_max_el", 45) or 0)
        el = job.get("max_el")
        return not top or el is None or float(el) < top

    def candidates(self, force=False):
        found = self._enumerate(True)                    # the dongle was only just let go of by Receiver 3
        want = self.cfg()["device"]
        return [d for d in found if d.key == want]

    def configure(self, who="", **kw):                   # its settings belong to Receiver 3's screen
        return None

    def _push_live(self, force=False):                   # the Receiver 2 screen shows the dipole, not this
        return None


DISCONE_ACTIONS = ("sstv", "funcube", "satpkt")     # satellites the discone receives by itself: ISS pictures, AO-73 telemetry, CANVAS packets


class IssRx3(PassRx3):
    """The discone on a satellite pass of its own: pictures (SSTV) from the ISS (Andy, 28 Dec 2026: "SSTV & ISS takes priority over anything").

    The ISS sends them on 437.550 MHz now, which only the discone can hear.  For a pass its dongle is taken from whatever
    Receiver 3 is doing - listening by hand, a search, aircraft, MeshCore, helping with a Meteor pass - and given back
    afterwards, on the same channel.  The discone's own screen shows the pass meanwhile: waterfall, sound and level.
    The same receiver takes AO-73's telemetry (145.935 MHz, funcube.py) and CANVAS's packets (437.250 MHz, ax25sat.py),
    which wait for you and for the ISS."""
    WIDTH_HZ = 16000            # an FM picture with 5 kHz deviation
    DOPPLER_S = 0.25            # at 437 MHz the frequency moves up to 200 Hz a second: small steps, so no clicks in the picture

    def __init__(self, radio):
        super().__init__(radio)
        self.passlog = passlog.PassLog(os.path.join(data_dir(), "passes_iss.jsonl"))
        self.claimed = False    # the dongle is being handed over right now
        self.doppler = None     # unix time -> the frequency to listen on
        self._dop_t = self._push_t = self._lvl_t = 0.0
        self._set_up = None
        self._pics = set()
        self._tape = None
        self.decoders.space = getattr(radio, "space", None)
        self.decoders.packets = getattr(radio, "packets", None)
        self.decoders.aprs = getattr(radio, "aprs", None)

    def cfg(self):
        s, rx3 = self.s, getattr(self.radio, "rx3", None)
        c = rx3.cfg() if rx3 is not None else {}
        g = s.get("rx3_m_gain", 29.0)                    # the gain you listen with by hand
        try:
            g = float(c.get("gain", 30.0)) if g in (None, "", "auto") else float(g)
        except (TypeError, ValueError):
            g = 30.0
        return {"enabled": bool(c.get("enabled")) and bool(c.get("device")), "device": c.get("device") or "", "gain": g,
                "gain_mode": "fixed", "both": False, "bias": False, "ppm": int(s.get("rx3_pass_ppm", 0) or 0)}

    def busy(self):
        return self.job is not None or self.claimed

    def begin_job(self, job):
        self._pics = set()
        self._tape = None
        return super().begin_job(job)

    # the pass on disk, and a second look at it afterwards (Andy, 2 Jan 2027: "sstv is my goal")
    TAPE_FREE = 5e9                                      # never fill the disk: no recording with less than 5 GB free

    def _tape_add(self, iq):
        if (self.job or {}).get("action") != "sstv" or iq is None:
            return
        try:
            if self._tape is None:
                folder = os.path.join(data_dir(), "sstv_tapes")
                os.makedirs(folder, exist_ok=True)
                if shutil.disk_usage(folder).free < self.TAPE_FREE:
                    self._tape = False
                    return
                now = time.time()
                name = time.strftime("sstv_%Y%m%d_%H%M%S_", time.localtime(now)) + str(self.job.get("sat") or "sat") + ".wav"
                self._tape = (sstvrescue.Tape(os.path.join(folder, name)), now - len(iq) / 48000.0)
            if self._tape:
                self._tape[0].add(iq)
        except Exception:                                # noqa: BLE001 - the live picture goes on without it
            log.exception("recording the SSTV pass")
            self._tape = False

    def _second_look(self, tape, t0, who):
        try:
            found = sstvrescue.second_look(tape.path, t0, self.decoders.images_dir)
            sstvrescue.prune(os.path.dirname(tape.path))
        except Exception:                                # noqa: BLE001
            log.exception("second look at the SSTV pass")
            return
        for name, _n in found:
            self.radio._emit("image", {"file": name})
        if found:
            self._event("info", f"{who} pictures: a second look at the recording found " + ", ".join(f"{n} of 240 lines" for _f, n in found) + " - see Weather images (\"clean\").")
            try:
                self.radio.scheduler.sats.iss_event_seen(sid="iss" if who == "ISS" else "umka")
            except Exception:                            # noqa: BLE001
                log.exception("ISS event")
        else:
            log.info("second look at the %s pass: no picture in it", who)

    def _emit(self, kind, payload):
        super()._emit(kind, payload)
        if kind == "image" and self.passlog.open_key:    # a picture is saved again and again while it comes in: one picture
            self._pics.add(str((payload or {}).get("file")))
            self.pass_images = len(self._pics)

    def _event(self, level, text):
        for a, b in (("Second receiver (Nooelec)", "Discone"), ("Second receiver", "Discone"), ("the Nooelec's USB", "its USB"),
                     ("Reset the dipole", "Reset the discone's dongle"), (" - the main radio will take the pass", " - trying again in a moment")):
            text = text.replace(a, b)
        super()._event(level, text)

    def _show(self, spec_db, iq, dev, fs):
        """On the discone's own waterfall, in its own scale."""
        if self._blk % 2:                                # 10 rows a second
            return
        from . import rx3 as r3
        rx3 = self.radio.rx3
        if getattr(rx3, "dspec", None) is None:          # Receiver 3 has not run yet since AndySDR started
            rx3.dspec = DisplaySpectrum()
        q = rx3._wf_bytes(spec_db)
        self.radio._emit("spectrum3", {"center": int(dev.center), "fs": int(fs), "freq": int(self.freq), "data": q.tobytes(),
                                       "min": r3.SPEC_MIN_DB, "max": r3.SPEC_MAX_DB, **rx3._fine(iq)})

    def _feed(self, rx, iq, dev, fs):
        now = time.time()
        if self._set_up is not rx:                       # a new pass: FM, wide enough for the picture
            self._set_up = rx
            mode, width = {"sstv": ("NFM", self.WIDTH_HZ), "satpkt": ("DIG25", 20000)}.get((self.job or {}).get("action"), ("DIG", 3000))
            rx.set_mode(mode)
            rx.set_bandwidth(width)
        rx3 = self.radio.rx3
        rx.squelch_db = getattr(rx3, "m_sq", -60.0)      # for the sound only: the picture decoder always hears everything
        if self.doppler is not None and now - self._dop_t >= self.DOPPLER_S:
            self._dop_t = now
            self.freq = int(self.doppler(now))
        out = rx.process(iq, self.freq - dev.center)
        self.decoders.feed(dict(out, freq=self.freq))
        self._tape_add(out.get("iq48"))
        if now - self._lvl_t >= 0.2:
            self._lvl_t = now
            self.radio._emit("rx3_level", {"level": round(float(out["level_db"]), 1)})
        if getattr(rx3, "want_audio", False):
            self.radio._emit("audio3", np.clip(out["audio"] * 32767, -32767, 32767).astype("<i2").tobytes())
        if now - self._push_t >= 2.0:
            self._push_t = now
            rx3._push()

    def on_screen(self):
        """What the discone's status says while it is on a pass (Rx3.status puts this over its own)."""
        job = self.job
        if not job:
            return {}
        sstv = job.get("action") == "sstv"
        n = self.pass_images if sstv else self.decoders.fc_frames
        el = "" if self.cur_el is None else f", now {self.cur_el:.0f}\u00b0 up"
        pk = job.get("action") == "satpkt"
        what = "picture" if sstv else "packet" if pk else "frame"
        text = f"{job.get('name')}{el}" + (f" \u00b7 {n} {what}{'s' if n != 1 else ''}" if n else f" \u00b7 waiting for a {what}")
        return {"running": True, "error": "", "mode": job.get("action"), "doing": ("ISS pictures" if job.get("sat", "iss") == "iss" else "UmKA-1 pictures") if sstv else "Satellite packets" if pk else "Satellite telemetry", "detail": text, "manual": True, "m_freq": int(self.freq),
                "m_mode": "NFM" if sstv else "DIG25" if pk else "DIG", "decoder": job.get("action"), "decoder_sub": "", "m_gain": self.job_gain, "gain": self.job_gain, "on_pass": job.get("name")}

    def end_job(self, why=None):
        """The picture being received when the pass ends is saved and counted too."""
        with self.lock:
            job = self.job
            if job is not None:
                self.gen += 1                            # the sample loop stops before its decoder does
            th = self.thread
        if job is not None:
            if th and th is not threading.current_thread():
                th.join(timeout=4)
            try:
                self.decoders.stop()
            except Exception:                            # noqa: BLE001
                log.exception("ISS picture decoder stop")
        n = self.pass_images
        super().end_job(why)
        self._set_up = None
        sid = (job or {}).get("sat")
        tape, self._tape = self._tape, None
        if tape:
            tape[0].close()
            threading.Thread(target=self._second_look, args=(*tape, "ISS" if sid == "iss" else "UmKA-1"), name="sstv-second-look", daemon=True).start()
        if not n or sid not in ("iss", "umka") or job.get("action") != "sstv":
            return
        who = "ISS" if sid == "iss" else "UmKA-1"
        try:
            self.radio.scheduler.sats.iss_event_seen(sid=sid)   # an event is on: every pass for the next days
        except Exception:                                # noqa: BLE001
            log.exception("ISS event")
        self._event("info", f"{who} pictures: {n} came down on this pass - see Weather images. AndySDR takes every {who} pass for the next 3 days.")
