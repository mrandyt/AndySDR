"""Receiver 5: ADS-B on a spare RTL-SDR dongle of its own.

A dongle with a 1090 MHz (or 1080-1090 MHz) aerial runs the aircraft decoder all the time, so the RSP2 is free for the
YouLoop, shortwave and WEFAX and the discone dongle does VDL2 / AIS / scanning.  It feeds the same shared ADS-B decoder
(engine.adsb) the RSP2 and the discone feed, so the map, table, CSV and the SBS / raw feeds are exactly as before.

Choosing "ADS-B dongle" on the ADS-B tab sets adsb_rx = "dongle": then neither the RSP2 nor the discone start ADS-B
(see rx3.discone_skips_adsb and Radio._begin_adsb), so there is only ever one source feeding the shared decoder.

Settings: rx5_enabled, rx5_device, rx5_gain (dB), rx5_bias (bias-T for an LNA / filter on the aerial), rx5_ppm.
"""
import logging
import math
import threading
import time

import numpy as np

from . import devices
from .dsp import Spectrum

log = logging.getLogger("andysdr.adsbrx")

FS = 2400000                         # ADS-B needs a wide stream; the demodulator resamples to its own rate
ADSB_FREQ = 1090000000               # centred on 1090 MHz direct, the demodulator takes the DC spike out
BLOCK = FS // 10
STALL_SECS = 4.0
DEFAULT_GAIN = 44.0
SPEC_FRAME = FS // 20                # one spectrum frame for the screen per 0.05 s of signal = 20 waterfall rows a second, as
                                     # on the main radio, the discone and L-band (it was 1 per 0.25 s: ~3 a second and chunky)
SPEC_MIN_DB, SPEC_MAX_DB = -40, 60   # waterfall colour range (RTL power scale), as Receivers 3 and 4
DISCARD_BLOCKS = 4                   # after (re)opening: let the tuner settle before the decoder sees samples


def _f(v, d):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


class AdsbRx:
    LEVEL_TC_S = 4.0

    def _meter(self, iq, now=None):
        """The signal meter: how strong the strongest aircraft are, and how far above the noise between the messages.
        It used to be the power of one short block.  Messages fill only a few per cent of the time, so that was nearly all
        noise: the bar jumped with every burst and looked weak while strong aircraft came in (2 Jan 2027)."""
        now = time.time() if now is None else now
        p = np.abs(iq - np.mean(iq)) ** 2
        noise = 10 * math.log10(float(np.percentile(p, 25)) / 0.28768 + 1e-12)     # the quiet quarter: noise, whatever the traffic
        strong = self.radio.adsb.tracker.strength(now)
        k = 1 - math.exp(-max(0.0, now - self._m_t) / self.LEVEL_TC_S)
        self._m_t = now
        calm = lambda old, new: new if old is None else old + (new - old) * k
        self._noise = calm(self._noise, noise)
        self._strong = calm(self._strong, self._noise if strong is None else strong)
        self.level = round(self._strong, 1)
        self.snr = round(max(0.0, self._strong - self._noise), 1)

    def __init__(self, radio):
        self.radio = radio
        self.s = radio.s
        self.dev = None
        self.run = False
        self.thread = None
        self.error = ""
        self.level = self.snr = self._noise = self._strong = None
        self._m_t = 0.0
        self.reopens = 0
        self.started = False             # True while this receiver is the one feeding the shared ADS-B decoder
        self._found = ([], 0.0)
        self.spec = Spectrum(2048)
        self._spec_t = 0.0
        self._wlo = None

    # ---------------------------------------------------------------- settings
    def cfg(self):
        s = self.s
        return {"enabled": bool(s.get("rx5_enabled", False)), "device": str(s.get("rx5_device", "") or ""),
                "gain": _f(s.get("rx5_gain"), DEFAULT_GAIN), "bias": bool(s.get("rx5_bias", False)),
                "ppm": _f(s.get("rx5_ppm"), 0.0)}

    def configure(self, **kw):
        """Change any of enabled / device / gain / bias / ppm.  Device, bias and enable restart the receiver; gain and
        ppm are changed live."""
        c = self.cfg()
        keep = bool(kw.pop("keep", False))               # the ADS-B tab's Stop: pause, but ADS-B stays set to this dongle
        if "gain" in kw:
            self.s["rx5_gain"] = max(0.0, min(50.0, _f(kw["gain"], c["gain"])))
        if "ppm" in kw:
            self.s["rx5_ppm"] = _f(kw["ppm"], c["ppm"])
        restart = False
        for k in ("enabled", "device", "bias"):
            if k in kw:
                v = str(kw[k] or "") if k == "device" else bool(kw[k])
                if v != c[k]:
                    self.s[f"rx5_{k}"] = v
                    restart = True
        if restart and "enabled" in kw and bool(kw["enabled"]) and not c["enabled"]:
            self.s["adsb_rx"] = "dongle"          # switching the receiver on makes it the one that does ADS-B
        if restart and "enabled" in kw and not bool(kw["enabled"]) and not keep \
                and str(self.s.get("adsb_rx", "") or "") == "dongle":
            self.s["adsb_rx"] = ""                # ... and switching it off hands ADS-B back to the discone
        self._save()
        if restart:
            self.restart()
            return
        if self.dev is not None and self.run:
            if "gain" in kw:
                self.dev.set_gain(self.cfg()["gain"])
            if "ppm" in kw:
                self.dev.set_ppm(self.cfg()["ppm"])
        self._push()

    def _save(self):
        try:
            self.s.save()
        except Exception:                                # noqa: BLE001 - a settings write must not stop the receiver
            log.exception("rx5: saving settings")

    # ---------------------------------------------------------------- devices
    def taken(self):
        """Dongles the other receivers are set to use (and the main receiver's own device)."""
        t = {getattr(getattr(self.radio, "dev", None), "key", None)}
        for name in ("satrx", "rx3", "rx4"):
            rx = getattr(self.radio, name, None)
            if rx is not None:
                try:
                    c = rx.cfg()
                    if name in ("rx3", "rx4") and not c.get("enabled", True):
                        continue                         # a switched-off receiver doesn't hold its dongle
                    t.add(c["device"])
                except Exception:                        # noqa: BLE001
                    pass
        return {x for x in t if x}

    def candidates(self, force=False):
        found, when = self._found
        if self.dev is None and (force or time.time() - when > 30):
            try:
                found = list(devices.list_rtl_native())
            except Exception as e:                       # noqa: BLE001
                log.warning("rx5: looking for dongles: %s", e)
                found = []
            self._found = (found, time.time())
        taken = self.taken()
        tidx = {getattr(d, "index", None) for d in found if d.key in taken} - {None}
        return [d for d in found if d.key not in taken and getattr(d, "index", None) not in tidx]

    # ---------------------------------------------------------------- running
    def restart(self):
        self.stop()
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
            self.error = "the ADS-B dongle was not found (plugged in?)"
            self._push()
            return
        self.dev = d
        self.error = ""
        self.run = True
        self.thread = threading.Thread(target=self._loop, name="rx5", daemon=True)
        self.thread.start()

    def stop(self):
        self.run = False
        t = self.thread
        if t is not None and t is not threading.current_thread():
            t.join(3)
        self.thread = None
        self._release_decoder()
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
        self.level = self.snr = self._noise = self._strong = None
        self._m_t = 0.0

    shutdown = stop

    def _claim_decoder(self):
        try:
            self.radio.adsb.start()
            self.started = True
        except Exception:                                # noqa: BLE001
            self.error = "could not start the ADS-B decoder"
            log.exception("rx5: starting the ADS-B decoder")

    def _release_decoder(self):
        """Hand the shared decoder back, unless the RSP2 or the discone is the one using it now."""
        if not self.started:
            return
        self.started = False
        try:
            busy = getattr(getattr(self.radio, "decoders", None), "active", None) == "adsb" \
                or bool(getattr(getattr(self.radio, "rx3", None), "adsb_on", False))
            if not busy:
                self.radio.adsb.stop()
        except Exception:                                # noqa: BLE001
            log.debug("rx5: stopping the ADS-B decoder", exc_info=True)

    def _loop(self):
        dev, c = self.dev, self.cfg()
        if hasattr(dev, "_stream_start"):
            dev.async_read = True                        # the async reader can be cancelled; the sync one can hang
            dev.sync_fallback = False
        try:
            dev.bias = c["bias"]                         # open() switches the bias-T on before streaming
            dev.set_sample_rate(FS)
            dev.set_center(ADSB_FREQ)
            dev.open()
            dev.set_gain(c["gain"])
            dev.set_ppm(c["ppm"])
        except Exception as e:                           # noqa: BLE001
            self.error = f"could not open the dongle: {e}"
            self.run = False
            self._push()
            return
        self._claim_decoder()
        self._push()
        discard = DISCARD_BLOCKS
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
                discard = DISCARD_BLOCKS
            try:
                iq = dev.read(BLOCK)
            except Exception as e:                       # noqa: BLE001
                log.warning("rx5 read: %s", e)
                time.sleep(0.05)
                continue
            if not len(iq):
                time.sleep(0.02)
                continue
            if discard > 0:
                discard -= 1
                continue
            try:
                self._meter(iq)
            except Exception:                            # noqa: BLE001 - a meter must never stop the decoding
                log.debug("rx5 meter", exc_info=True)
            try:
                self.radio.adsb.feed(iq, FS)
            except Exception:                            # noqa: BLE001
                log.exception("rx5 adsb feed")
            for part in np.array_split(iq, max(1, len(iq) // SPEC_FRAME)):
                self._spectrum(part)
            if now - last_push > 2.0:
                last_push = now
                self._push()

    def _spectrum(self, iq):
        """The ADS-B dongle's own spectrum and waterfall for the screen (RX drop-down > ADS-B)."""
        try:
            db = self.spec.process(iq, alpha=0.5)
        except Exception:                                # noqa: BLE001
            return
        if db is None:
            return
        try:
            self.radio._emit("spectrum5", {"center": ADSB_FREQ, "fs": FS, "freq": ADSB_FREQ,
                                           "data": self._wf_bytes(db).tobytes(), "min": SPEC_MIN_DB, "max": SPEC_MAX_DB})
        except Exception:                                # noqa: BLE001
            log.exception("rx5 spectrum")

    def _wf_bytes(self, db):
        """dB -> 0..255, the colour scale following the noise floor (as Receivers 3 and 4 do)."""
        ok = np.isfinite(db)
        fl = float(np.percentile(db[ok], 20)) if ok.any() else SPEC_MIN_DB
        self._wlo = fl - 6.0 if self._wlo is None else 0.9 * self._wlo + 0.1 * (fl - 6.0)
        lo = min(self._wlo, SPEC_MIN_DB)
        return np.clip((np.nan_to_num(db, nan=lo) - lo) / (SPEC_MAX_DB - lo) * 255, 0, 255).astype(np.uint8)

    def _reopen(self, dev):
        log.warning("rx5: no samples from the ADS-B dongle - reopening it")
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
            self.error = f"the ADS-B dongle stopped and could not be reopened: {e}"

    # ---------------------------------------------------------------- status
    def status(self):
        c = self.cfg()
        st = {}
        if self.run:
            try:
                st = self.radio.adsb.tracker.stats(time.time())
            except Exception:                            # noqa: BLE001
                st = {}
        return dict(c, running=self.run, error=self.error, level=self.level, snr=self.snr, reopens=self.reopens,
                    adsb_rx=str(self.s.get("adsb_rx", "") or ""),
                    aircraft=st.get("aircraft"), with_pos=st.get("with_pos"), rate=st.get("rate"),
                    max_range=st.get("max_range"),
                    devices=[{"key": d.key, "label": d.label} for d in self.candidates()])

    def _push(self):
        try:
            self.radio._emit("rx5", self.status())
        except Exception:                                # noqa: BLE001
            pass
