"""Receiver 4: Inmarsat STD-C on a spare RTL-SDR dongle.

The L-band patch moves off the RSP2 onto a dongle of its own (powered by the dongle's own bias-T, or by an inline
injector for a dongle that has none), so STD-C runs all the time while the RSP2 is free for HF and WEFAX.

It feeds the same SatDump STD-C decoder the main receiver uses (aero.AeroRunner), and its messages go into the same
L-band list every screen shows.  It looks after itself the way the main receiver does on L-band:

  * warm-up auto-centre: a cold dongle drifts by a few hundred Hz at 1.5 GHz; the carrier the decoder measures is
    followed in software (no retune, no gap in the samples)
  * lock keeper: unlocked for LOCK_KEEP_RESTART_S with a carrier clearly there -> restart the decoder once
  * stall watchdog: no samples for STALL_SECS -> close and reopen the dongle

Settings: rx4_hold (keep a locked STD-C tuning), rx4_home (the STD-C channel), rx4_enabled, rx4_device, rx4_gain (dB), rx4_freq (Hz), rx4_bias (bias-T on/off), rx4_ppm, rx4_bw (extra channel filter, Hz, 0 = none).
"""
import logging
import os
import threading
import time

BW_MIN, BW_MAX = 2000, 100000      # Hz: the channel width you can pick (0 = no extra filter)
RX4_MODES = ("stdc", "auto", "p600", "p1200", "p10500")   # STD-C (normal) or an AERO P-channel test
LEVEL_LOG_S = 300             # L-band level log: one line every 5 minutes

import numpy as np

from . import aero as aero_mod
from . import devices
from .dsp import DisplaySpectrum, Spectrum, display_bytes

log = logging.getLogger("andysdr.lbandrx")

FS = 960000
SHIFT = 150000                       # tune 150 kHz above the carrier so the dongle's DC spike is clear of it
BLOCK = FS // 10
STALL_SECS = 4.0
RTL_MIN_HZ, RTL_MAX_HZ = 24e6, 1766e6
DEFAULT_FREQ = 1537100000            # Alphasat STD-C NCS common channel, the one that locks at Andy's
DEFAULT_GAIN = 40.0
AUTO_CENTRE_MIN, AUTO_CENTRE_MAX = 150.0, 7000.0     # Hz: follow a carrier this far from the cursor (a dongle's warm-up drift is a few kHz; 19 Dec: 3 h lost at 3.9 kHz when this was 2.5 kHz)
AUTO_CENTRE_NEAR = 2500.0            # Hz: inside this a single reading is enough; further out the same reading must be seen twice running
AUTO_CENTRE_FAR_AGREE = 400.0        # Hz: "the same reading" for the far case
AUTO_CENTRE_FAR_WITHIN_S = 120.0     # ... seen again within this long
AUTO_CENTRE_FAR_SNR = 8.0            # dB: and the carrier must be clearly there
AUTO_CENTRE_EVERY = 18.0
HOLD_TOL_HZ = 100.0                  # Hold: a screen tune this close to the current frequency is a fine nudge, not a move
HOLD_LEARN_S = 60.0                  # locked this long -> this frequency is the "home" STD-C channel
HOLD_RETURN_S = 180.0                # unlocked this long and away from home -> go back to it
HOLD_OFF_HZ = 500.0                  # "away from home" means further than this
HOLD_PAUSE_S = 600.0                 # a deliberate screen tune pauses the automatic return for this long
LOCK_KEEP_RESTART_S = 150.0          # unlocked this long with a carrier there -> restart the decoder
LOCK_KEEP_GAP_S = 600.0              # ... but not more often than this
SPEC_EVERY = 0.05                    # s between spectrum frames for the screen (~20 waterfall rows a second)
SPEC_MIN_DB, SPEC_MAX_DB = -40, 60   # waterfall colour range (RTL power scale), as Receiver 3


def _f(v, d):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


class LbandRx:
    def __init__(self, radio):
        self.radio = radio
        self.s = radio.s
        self.dev = None
        self.run = False
        self.thread = None
        self.runner = None
        self.error = ""
        self.status_aero = {}
        self.trim = 0.0              # Hz: software correction that keeps the carrier centred (cold-start drift)
        self.level = None
        self.reopens = 0
        self.restarts = 0
        self.last_lock = 0.0
        self._found = ([], 0.0)
        self._unlocked_since = None
        self._restarted_t = 0.0
        self._centre_t = 0.0
        self._locked_since = None
        self._manual_t = 0.0
        self._home_t = 0.0
        self._spec_t = 0.0
        self.spec = Spectrum(2048)
        self.dspec = DisplaySpectrum()

    # ---------------------------------------------------------------- settings
    def cfg(self):
        s = self.s
        return {"enabled": bool(s.get("rx4_enabled", False)), "device": str(s.get("rx4_device", "") or ""),
                "gain": _f(s.get("rx4_gain"), DEFAULT_GAIN), "freq": int(_f(s.get("rx4_freq"), DEFAULT_FREQ)),
                "bias": bool(s.get("rx4_bias", False)), "ppm": _f(s.get("rx4_ppm"), 0.0),
                "bw": BW_MIN <= _f(s.get("rx4_bw"), 0) <= BW_MAX and int(_f(s.get("rx4_bw"), 0)) or 0,
                "mode": s.get("rx4_mode") if s.get("rx4_mode") in RX4_MODES else "stdc",
                "hold": bool(s.get("rx4_hold", True)),           # keep a locked STD-C signal locked (19 Dec)
                "home": int(_f(s.get("rx4_home"), 0))}           # the STD-C frequency that was locked last (0 = not learned yet)

    def configure(self, **kw):
        """Change any of enabled / device / gain / freq / bias / ppm.  Device, bias and enable restart the receiver;
        gain and frequency are changed live."""
        c = self.cfg()
        screen = bool(kw.pop("_screen", False))          # a click / scroll / VFO entry on the spectrum, as against Settings
        mode_after = str(kw["mode"]) if kw.get("mode") in RX4_MODES else c["mode"]
        if "freq" in kw:
            f = int(_f(kw["freq"], c["freq"]))
            if not RTL_MIN_HZ <= f <= RTL_MAX_HZ:
                raise ValueError(f"{f / 1e6:.4f} MHz is outside what the dongle can tune (24-1766 MHz)")
            self.s["rx4_freq"] = f
            if not screen and mode_after == "stdc":      # typed in Settings for STD-C: that is the channel to hold
                self.s["rx4_home"] = f
        elif "mode" in kw and mode_after == "stdc" and c["mode"] != "stdc" and c["hold"] and c["home"]:
            self.s["rx4_freq"] = c["home"]               # back from AERO: the STD-C channel, not the AERO one
        if "hold" in kw:
            self.s["rx4_hold"] = bool(kw["hold"])
            if self.s["rx4_hold"] and not self.cfg()["home"] and mode_after == "stdc":
                self.s["rx4_home"] = self.cfg()["freq"]
        if "gain" in kw:
            self.s["rx4_gain"] = max(0.0, min(50.0, _f(kw["gain"], c["gain"])))
        if "ppm" in kw:
            self.s["rx4_ppm"] = _f(kw["ppm"], c["ppm"])
        if "bw" in kw:
            b = int(_f(kw["bw"], 0))
            if b and not BW_MIN <= b <= BW_MAX:
                raise ValueError(f"the channel width must be 0 (default) or {BW_MIN / 1000:.0f}-{BW_MAX / 1000:.0f} kHz")
            self.s["rx4_bw"] = b
            self._apply_bw()
        new_mode = False
        if "mode" in kw:
            m = str(kw["mode"] or "stdc")
            if m not in RX4_MODES:
                raise ValueError("mode must be one of " + ", ".join(RX4_MODES))
            new_mode = m != c["mode"]
            self.s["rx4_mode"] = m
        restart = False
        for k in ("enabled", "device", "bias"):
            if k in kw:
                v = str(kw[k] or "") if k == "device" else bool(kw[k])
                if v != c[k]:
                    self.s[f"rx4_{k}"] = v
                    restart = True
        self._save()
        if restart:
            self.restart()
            return
        if self.dev is not None and self.run:
            if "gain" in kw:
                self.dev.set_gain(self.cfg()["gain"])
            if new_mode or ("freq" in kw and int(self.cfg()["freq"]) != int(c["freq"])):
                self.trim = 0.0
                self._retune()
                # a new channel needs a fresh decoder: the old one stays tuned to the previous carrier's offset and
                # can sit "searching" for ever (seen 10 Dec 2026 after several frequency changes in a row)
                self._stop_decoder()
                self._start_decoder()
                self._unlocked_since = None
            if "ppm" in kw:
                self.dev.set_ppm(self.cfg()["ppm"])
        self._push()

    def screen_tune(self, freq):
        """A tune from the spectrum or VFO.  While STD-C is locked and Hold is on, a move of more than a nudge is refused:
        a stray scroll or click took the lock away for 3 h on 19 Dec."""
        c = self.cfg()
        f = int(freq)
        locked = bool((getattr(self.runner, "stats", None) or {}).get("lock")) if (self.run and self.runner is not None) else False
        if c["hold"] and c["mode"] == "stdc" and locked and abs(f - c["freq"]) > HOLD_TOL_HZ:
            self._push()                                 # put the cursor back where it is
            raise ValueError("STD-C is locked, so the tuning is held. Untick Hold in the spectrum toolbar to move it.")
        self._manual_t = time.time()
        self.configure(freq=f, _screen=True)

    def _apply_bw(self):
        """Give the running decoder's IQ feed the chosen channel width (no restart, no gap in the samples)."""
        r = self.runner
        b = getattr(r, "bridge", None) if r is not None else None
        if b is not None and hasattr(b, "set_lowpass"):
            b.set_lowpass(self.cfg()["bw"])

    def centre(self):
        """Move the frequency onto the carrier the decoder measured.  Returns (ok, message).

        Only the number changes: the dongle is not retuned and the decoder is not restarted, so a STD-C lock carries on."""
        r = self.runner
        m = r.measurement() if (self.run and r is not None) else None
        if not m or len(m) < 2 or m[1] is None or m[1] < 3:
            return False, "No carrier found yet - wait for the SNR to show, then try again"
        off = float(m[0])
        if abs(off) < 5:
            return True, "Already centred on the carrier"
        c = self.cfg()
        new = int(round(c["freq"] + self.trim + off))
        self.s["rx4_freq"] = new
        self.trim = 0.0
        self._save()
        try:
            r._reset_measure()                           # the old reading is for the old place
        except Exception:                                # noqa: BLE001
            pass
        self._push()
        return True, f"Moved {off:+.0f} Hz onto the carrier ({new / 1e6:.6f} MHz)"

    def _save(self):
        try:
            self.s.save()
        except Exception:                                # noqa: BLE001 - a settings write must not stop the receiver
            log.exception("rx4: saving settings")

    # ---------------------------------------------------------------- devices
    def taken(self):
        """Dongles the other receivers are set to use (and the main receiver's own device)."""
        t = {getattr(getattr(self.radio, "dev", None), "key", None)}
        for name, attr in (("satrx", "device"), ("rx3", "device"), ("rx5", "device")):
            rx = getattr(self.radio, name, None)
            if rx is not None:
                try:
                    c = rx.cfg()
                    if name in ("rx3", "rx5") and not c.get("enabled", True):
                        continue                             # a switched-off discone receiver doesn't hold its dongle
                    t.add(c[attr])
                except Exception:                        # noqa: BLE001
                    pass
        return {x for x in t if x}

    def candidates(self, force=False):
        found, when = self._found
        if self.dev is None and (force or time.time() - when > 30):
            try:
                found = list(devices.list_rtl_native())
            except Exception as e:                       # noqa: BLE001
                log.warning("rx4: looking for dongles: %s", e)
                found = []
            self._found = (found, time.time())
        taken = self.taken()
        tidx = {getattr(d, "index", None) for d in found if d.key in taken} - {None}
        return [d for d in found if d.key not in taken and getattr(d, "index", None) not in tidx]

    # ---------------------------------------------------------------- running
    def restart(self):
        self.stop()
        self.trim = 0.0              # the tuning correction was learned on the previous dongle - a new one starts from zero
        c = self.cfg()
        if not c["enabled"] or not c["device"]:
            self._push()
            return
        if c["device"] in self.taken():
            self.error = "that dongle is already used by another receiver - pick the spare one"
            self._push()
            return
        if c["bias"] and devices.shared_serial(c["device"]):
            self.error = (f"two dongles have the serial {devices.shared_serial(c['device'])}, so AndySDR cannot tell which one the patch is on - "
                          "the bias-T stays off. Give one of them its own serial first (Settings > Receivers > RTL-SDR dongle serial numbers).")
            self._push()
            return
        d = next((x for x in self.candidates(True) if x.key == c["device"]), None) or devices.open_rtl(c["device"])
        if d is None:
            self.error = "the L-band dongle was not found (plugged in?)"
            self._push()
            return
        self.dev = d
        self.error = ""
        self.run = True
        self.thread = threading.Thread(target=self._loop, name="rx4", daemon=True)
        self.thread.start()

    def stop(self):
        self.run = False
        t = self.thread
        if t is not None and t is not threading.current_thread():
            t.join(3)
        self.thread = None
        self._stop_decoder()
        if self.dev is not None:
            try:
                if self.dev.bias:
                    self.dev.write_setting("biastee", False)      # never leave the dongle feeding DC into the coax
            except Exception:                            # noqa: BLE001
                pass
            try:
                self.dev.close()
            except Exception:                            # noqa: BLE001
                pass
        self.dev = None
        self.level = None

    shutdown = stop

    def _retune(self):
        self.center = int(self.cfg()["freq"] + SHIFT)
        self.dev.set_center(self.center)

    def _start_decoder(self):
        from .decoders import _popen, find_exe
        dm = self.radio.decoders
        exe = find_exe("satdump", self.s.get("decoder_paths", {}))
        if not exe:
            self.error = "satdump.exe not found - see Help > Decoders"
            return
        # earlier sessions' working folders: only the RSP2's AERO start used to clear them, so since L-band moved to
        # Receiver 4 they piled up in Images (50 by 14 Dec, most empty). The messages are in the daily CSV already.
        try:
            aero_mod.purge_old(dm.images_dir)
        except Exception:                                # noqa: BLE001
            log.debug("aero purge", exc_info=True)
        out = os.path.join(dm.images_dir, "aero_rx4_" + time.strftime("%Y%m%d_%H%M%S"))
        self.runner = aero_mod.AeroRunner(exe, out, self.cfg()["mode"], on_message=dm._acars_msg, on_status=self._status,
                                          on_log=self._log, popen=_popen, on_stdc=self._stdc)
        self._apply_bw()
        self.runner.start()
        self._unlocked_since = time.time()

    def _stop_decoder(self):
        r, self.runner = self.runner, None
        if r is not None:
            try:
                r.stop()
            except Exception:                            # noqa: BLE001
                log.exception("rx4: stopping the decoder")
        self.status_aero = {}

    def _loop(self):
        dev, c = self.dev, self.cfg()
        if hasattr(dev, "_stream_start"):
            dev.async_read = True                        # the async reader can be cancelled; the sync one can hang
            dev.sync_fallback = False
        try:
            dev.bias = c["bias"]                         # open() switches the bias-T on before streaming
            dev.set_sample_rate(FS)
            self.center = int(c["freq"] + SHIFT)
            dev.set_center(self.center)
            dev.open()
            dev.set_gain(c["gain"])
            dev.set_ppm(c["ppm"])
        except Exception as e:                           # noqa: BLE001
            self.error = f"could not open the dongle: {e}"
            self.run = False
            self._push()
            return
        self._start_decoder()
        self._push()
        last_push = 0.0
        reopen_fails, reopen_t = 0, 0.0
        while self.run:
            now = time.time()
            ls = getattr(dev, "last_sample_t", 0.0) or 0.0
            if ls > reopen_t:
                reopen_fails = 0
            if ls and now - ls > STALL_SECS * (1 + min(reopen_fails, 8)):
                reopen_fails += 1
                self._reopen(dev)
                reopen_t = time.time()
            iq = dev.read(BLOCK)
            if not len(iq):
                continue
            offset = (self.cfg()["freq"] + self.trim) - self.center      # where the carrier sits, from DC
            r = self.runner
            if r is not None:
                try:
                    r.feed(iq, FS, offset)
                except Exception:                        # noqa: BLE001
                    log.exception("rx4: feeding the decoder")
            if now - self._spec_t >= SPEC_EVERY:
                self._spec_t = now
                self._spectrum(iq)
            self._keep(now)
            if now - last_push > 1.0:
                last_push = now
                self._push()

    def _reopen(self, dev):
        log.warning("rx4: no samples from the L-band dongle - reopening it")
        try:
            dev.close()
        except Exception:                                # noqa: BLE001
            pass
        time.sleep(0.5)
        try:
            dev.open()
            dev.set_gain(self.cfg()["gain"])
            self.error = ""
            self.reopens += 1
        except Exception as e:                           # noqa: BLE001
            self.error = f"the L-band dongle stopped and could not be reopened: {e}"

    def _spectrum(self, iq):
        try:
            db = self.spec.process(iq, alpha=0.5)
        except Exception:                                # noqa: BLE001
            return
        if db is None:
            return
        ok = np.isfinite(db)
        if ok.any():
            self.level = round(float(np.max(db[ok])), 1)
        out = {"center": int(self.center), "fs": FS, "freq": int(self.cfg()["freq"] + self.trim),
               "data": self._wf_bytes(db).tobytes(), "min": SPEC_MIN_DB, "max": SPEC_MAX_DB}
        if "stdc" in getattr(self.radio, "fine_views", ()):
            fine = self.dspec.process(iq)
            if fine is not None:
                out["fine"] = display_bytes(fine, min(self._wlo, SPEC_MIN_DB), SPEC_MAX_DB)
        self.radio._emit("spectrum4", out)

    def _wf_bytes(self, db):
        """dB -> 0..255, the colour scale following the noise floor (as Receiver 3 does)."""
        ok = np.isfinite(db)
        fl = float(np.percentile(db[ok], 20)) if ok.any() else SPEC_MIN_DB
        w = getattr(self, "_wlo", None)
        self._wlo = fl - 6.0 if w is None else 0.9 * w + 0.1 * (fl - 6.0)
        lo = min(self._wlo, SPEC_MIN_DB)
        return np.clip((np.nan_to_num(db, nan=lo) - lo) / (SPEC_MAX_DB - lo) * 255, 0, 255).astype(np.uint8)

    # ---------------------------------------------------------------- keeping it locked
    def _keep(self, now):
        r = self.runner
        if r is None:
            return
        if now - getattr(self, "_level_t", 0) >= LEVEL_LOG_S:
            self._level_t = now
            self._log_level(r)
        locked = bool((r.stats or {}).get("lock"))
        m = r.measurement()
        snr = m[1] if m and len(m) > 1 else None
        if locked:
            self.last_lock = now
            self._unlocked_since = None
            if self._locked_since is None:
                self._locked_since = now
            c = self.cfg()
            if c["mode"] == "stdc" and now - self._locked_since >= HOLD_LEARN_S and c["home"] != c["freq"]:
                self.s["rx4_home"] = c["freq"]           # a channel that stays locked is the one to come back to
                self._save()
            return
        self._locked_since = None
        if self._unlocked_since is None:
            self._unlocked_since = now
        c = self.cfg()
        if (c["hold"] and c["mode"] == "stdc" and c["home"] and now - self._unlocked_since > HOLD_RETURN_S
                and abs(c["freq"] - c["home"]) > HOLD_OFF_HZ and now - self._manual_t > HOLD_PAUSE_S
                and now - self._home_t > HOLD_RETURN_S):
            self._home_t = now
            log.info("rx4: unlocked %.0f s away from the STD-C channel - back to %.6f MHz", now - self._unlocked_since, c["home"] / 1e6)
            self._log("unlocked and away from the STD-C channel - back to %.4f MHz" % (c["home"] / 1e6))
            self.s["rx4_freq"] = c["home"]
            self.trim = 0.0
            self._save()
            try:
                self._retune()
                self._stop_decoder()
                self._start_decoder()
            except Exception:                            # noqa: BLE001
                log.exception("rx4: going back to the STD-C channel")
            self._unlocked_since = now
            self._push()
            return
        # warm-up auto-centre: follow a small drift in software
        # STD-C only: it is one lone carrier.  An AERO channel has neighbours a few kHz either side, so the reading hops between
        # them (19 Dec: +413, -2030, +306, -171 Hz every 18 s) and drags the tuning off - there use the Centre on carrier button.
        if m and snr is not None and snr > 6 and AUTO_CENTRE_MIN < abs(m[0]) <= AUTO_CENTRE_MAX \
                and self.cfg()["mode"] == "stdc" and now - self._centre_t > AUTO_CENTRE_EVERY:
            go = True
            if abs(m[0]) > AUTO_CENTRE_NEAR:             # a long way off: could be a neighbour, so see it twice before following
                prev = getattr(self, "_far", None)
                go = (snr >= AUTO_CENTRE_FAR_SNR and prev is not None and now - prev[1] <= AUTO_CENTRE_FAR_WITHIN_S
                      and abs(prev[0] - m[0]) <= AUTO_CENTRE_FAR_AGREE)
                self._far = (m[0], now)
            if go:
                self._centre_t = now
                self._far = None
                self.trim += m[0]
                log.info("rx4: auto-centre %+.0f Hz (snr %.0f), trim now %+.0f Hz", m[0], snr, self.trim)
        # lock keeper: a carrier is plainly there but the decoder has not locked for a long time
        if (now - self._unlocked_since > LOCK_KEEP_RESTART_S and now - self._restarted_t > LOCK_KEEP_GAP_S
                and snr is not None and snr >= 6):
            self._restarted_t = now
            self.restarts += 1
            log.info("rx4: unlocked %.0f s with a carrier %.0f dB up - restarting the STD-C decoder",
                     now - self._unlocked_since, snr)
            self._stop_decoder()
            self._start_decoder()

    def _log_level(self, r):
        """One line every LEVEL_LOG_S to logs/lband_levels_YYYY-MM.csv, so the L-band signal can be followed over days
        and weather (Andy asked to keep track of the L-band dB, 10 Dec 2026)."""
        try:
            from .config import data_dir
            st = r.stats or {}
            m = r.measurement()
            path = os.path.join(data_dir(), "logs", time.strftime("lband_levels_%Y-%m.csv"))
            new = not os.path.exists(path)
            with open(path, "a", encoding="utf-8") as fh:
                if new:
                    fh.write("time,freq_mhz,locked,snr_db,carrier_db,trim_hz,messages\n")
                snr = st.get("snr")
                car = m[1] if m and len(m) > 1 else None
                fh.write("%s,%.4f,%d,%s,%s,%d,%d\n" % (
                    time.strftime("%Y-%m-%d %H:%M"), (self.cfg()["freq"] + self.trim) / 1e6, 1 if st.get("lock") else 0,
                    "" if snr is None else "%.1f" % snr, "" if car is None else "%.1f" % car,
                    round(self.trim), int((self.status_aero or {}).get("messages", st.get("messages", 0)) or 0)))
        except Exception:                                # noqa: BLE001 - logging must never stop the receiver
            log.exception("rx4: writing the level log")

    # ---------------------------------------------------------------- decoder callbacks
    def _status(self, st):
        self.status_aero = st

    def _stdc(self, m):
        f = int(self.cfg()["freq"] + self.trim)
        try:
            self.radio.decoders._stdc_msg(m, freq=f)
        except Exception:                                # noqa: BLE001
            log.exception("rx4: passing on a STD-C message")

    def _log(self, text, kind="decoder"):
        try:
            self.radio.decoders.log("Receiver 4: " + str(text))
        except Exception:                                # noqa: BLE001
            log.info(text)

    # ---------------------------------------------------------------- status
    def status(self):
        c = self.cfg()
        a = self.status_aero or {}
        st = a.get("state") or ""
        doing = ""
        if self.run:
            doing = {"locked": ("STD-C" if c["mode"] == "stdc" else "AERO") + " locked", "carrier": "locking on", "searching": "searching",
                     "starting": "starting"}.get(st, "starting")   # short: they fit the LCD without sliding (14 Dec)
        return dict(c, running=self.run, error=self.error, doing=doing, locked=bool(a.get("lock")) if self.run else None,
                    off_hz=self._off_hz(), snr=a.get("snr"), off_snr=a.get("off_snr"), messages=a.get("messages", 0), trim=round(self.trim),
                    level=self.level, reopens=self.reopens, restarts=self.restarts, last_lock=self.last_lock,
                    devices=[{"key": d.key, "label": d.label} for d in self.candidates()])

    def _off_hz(self):
        """How far the carrier sits from the cursor right now (Hz), or None."""
        r = self.runner
        try:
            m = r.measurement() if (self.run and r is not None) else None
        except Exception:                                # noqa: BLE001
            return None
        return round(float(m[0])) if m and len(m) > 1 and m[1] is not None and m[1] >= 3 else None

    def _push(self):
        try:
            self.radio._emit("rx4", self.status())
        except Exception:                                # noqa: BLE001
            pass
