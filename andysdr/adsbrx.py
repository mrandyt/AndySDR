"""Receiver 5: ADS-B on a spare RTL-SDR dongle of its own.

A dongle with a 1090 MHz (or 1080-1090 MHz) aerial runs the aircraft decoder all the time, so the RSP2 is free for the
YouLoop, shortwave and WEFAX and the discone dongle does VDL2 / AIS / scanning.  It feeds the same shared ADS-B decoder
(engine.adsb) the RSP2 and the discone feed, so the map, table, CSV and the SBS / raw feeds are exactly as before.

Choosing "ADS-B dongle" on the ADS-B tab sets adsb_rx = "dongle": then neither the RSP2 nor the discone start ADS-B
(see rx3.discone_skips_adsb and Radio._begin_adsb), so there is only ever one source feeding the shared decoder.

Settings: rx5_enabled, rx5_device, rx5_gain (dB), rx5_bias (bias-T for an LNA / filter on the aerial), rx5_ppm.
"""
import logging
import threading
import time

import numpy as np

from . import devices

log = logging.getLogger("andysdr.adsbrx")

FS = 2400000                         # ADS-B needs a wide stream; the demodulator resamples to its own rate
ADSB_FREQ = 1090000000               # centred on 1090 MHz direct, the demodulator takes the DC spike out
BLOCK = FS // 10
STALL_SECS = 4.0
DEFAULT_GAIN = 44.0
DISCARD_BLOCKS = 4                   # after (re)opening: let the tuner settle before the decoder sees samples


def _f(v, d):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


class AdsbRx:
    def __init__(self, radio):
        self.radio = radio
        self.s = radio.s
        self.dev = None
        self.run = False
        self.thread = None
        self.error = ""
        self.level = None
        self.reopens = 0
        self.started = False             # True while this receiver is the one feeding the shared ADS-B decoder
        self._found = ([], 0.0)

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
        self.level = None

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
            self.level = round(float(10 * np.log10(np.mean(np.abs(iq) ** 2) + 1e-12)), 1)
            try:
                self.radio.adsb.feed(iq, FS)
            except Exception:                            # noqa: BLE001
                log.exception("rx5 adsb feed")
            if now - last_push > 2.0:
                last_push = now
                self._push()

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
        return dict(c, running=self.run, error=self.error, level=self.level, reopens=self.reopens,
                    adsb_rx=str(self.s.get("adsb_rx", "") or ""),
                    aircraft=st.get("aircraft"), with_pos=st.get("with_pos"), rate=st.get("rate"),
                    max_range=st.get("max_range"),
                    devices=[{"key": d.key, "label": d.label} for d in self.candidates()])

    def _push(self):
        try:
            self.radio._emit("rx5", self.status())
        except Exception:                                # noqa: BLE001
            pass
