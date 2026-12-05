"""Third receiver: a spare RTL-SDR dongle (Andy's second Nooelec, on the discone) that sits on 406 MHz all the time
and decodes COSPAS-SARSAT distress beacons, while the RSP2 and the 137 MHz Nooelec do their own jobs.

Settings: rx3_enabled, rx3_device (the dongle's key, e.g. rtlsdr:00000002), rx3_gain (dB).
The dongle must have a serial of its own (Settings > Receivers > change serial), or it cannot be told apart from the
137 MHz Nooelec.
"""
import logging
import threading
import time

import numpy as np
from scipy import signal as sps

from . import beacon406, devices

log = logging.getLogger("andysdr.rx3")

FS = 960000
DECIM = 20                            # 960k -> 48k
SHIFT = 150000                        # tune 150 kHz away so the dongle's DC spike is out of the beacon band
BLOCK = FS // 10


class Rx3:
    def __init__(self, radio):
        self.radio = radio
        self.s = radio.s
        self.dev = None
        self.thread = None
        self.run = False
        self.error = ""
        self.level = None
        self.beacons = []                    # newest first
        self._found = ([], 0.0)
        self.dec = beacon406.Beacon406Decoder(on_beacon=self._beacon, on_log=self._log)

    # ---------------------------------------------------------------- settings / devices
    def cfg(self):
        s = self.s
        return {"enabled": bool(s.get("rx3_enabled", False)), "device": str(s.get("rx3_device", "") or ""),
                "gain": float(s.get("rx3_gain", 40.0))}

    def configure(self, **kw):
        if "enabled" in kw:
            self.s["rx3_enabled"] = bool(kw["enabled"])
        if "device" in kw:
            self.s["rx3_device"] = str(kw["device"] or "")
        if "gain" in kw:
            self.s["rx3_gain"] = max(0.0, min(50.0, float(kw["gain"])))
        self.s.save()
        self.restart()

    def key(self):
        return self.cfg()["device"] if self.run else None

    def candidates(self, force=False):
        found, when = self._found
        if self.dev is None and (force or time.time() - when > 30):
            try:
                found = list(devices.list_rtl_native())
            except Exception as e:                       # noqa: BLE001
                log.warning("rx3: looking for dongles: %s", e)
                found = []
            self._found = (found, time.time())
        rx2 = getattr(self.radio, "satrx", None)
        taken = {getattr(getattr(self.radio, "dev", None), "key", None)}
        if rx2 is not None:
            taken.add(rx2.cfg()["device"])
        return [d for d in found if d.key not in taken]

    # ---------------------------------------------------------------- running
    def restart(self):
        self.stop()
        c = self.cfg()
        if not c["enabled"] or not c["device"]:
            self._push()
            return
        d = next((x for x in self.candidates(True) if x.key == c["device"]), None)
        if d is None:
            self.error = "the discone dongle was not found (plugged in? its own serial?)"
            self._push()
            return
        self.dev = d
        self.run = True
        self.thread = threading.Thread(target=self._loop, name="rx3", daemon=True)
        self.thread.start()

    def stop(self):
        self.run = False
        t = self.thread
        if t is not None and t is not threading.current_thread():
            t.join(3)
        self.thread = None
        if self.dev is not None:
            try:
                self.dev.close()
            except Exception:                            # noqa: BLE001
                pass
        self.dev = None

    shutdown = stop

    def _loop(self):
        dev = self.dev
        try:
            dev.set_sample_rate(FS)
            dev.set_center(beacon406.CENTRE + SHIFT)
            dev.open()
            dev.set_gain(self.cfg()["gain"])
            self.error = ""
            self._log(f"406 MHz beacon watch on {dev.label}")
        except Exception as e:                           # noqa: BLE001
            self.error = f"could not open the dongle: {e}"
            self.run = False
            self._push()
            return
        taps = sps.firwin(161, 18000, fs=FS).astype(np.float32)
        zi = np.zeros(len(taps) - 1, np.complex64)
        n0 = 0
        last_push = 0.0
        quiet = time.time()
        while self.run:
            try:
                x = dev.read(BLOCK)
            except Exception as e:                       # noqa: BLE001
                log.warning("rx3 read: %s", e)
                x = np.zeros(0, np.complex64)
            if not len(x):
                if time.time() - quiet > 5:
                    self.error = "the discone dongle stopped delivering samples"
                    break
                time.sleep(0.05)
                continue
            quiet = time.time()
            t = (np.arange(len(x)) + n0 % FS) / FS          # 150 kHz is whole cycles per second
            n0 += len(x)
            y = x * np.exp(2j * np.pi * SHIFT * t).astype(np.complex64)
            y, zi = sps.lfilter(taps, 1.0, y, zi=zi)
            y = y[(DECIM - (n0 - len(x)) % DECIM) % DECIM::DECIM]
            self.level = round(float(10 * np.log10(np.mean(np.abs(x) ** 2) + 1e-12)), 1)
            try:
                self.dec.process(y.astype(np.complex64))
            except Exception:                            # noqa: BLE001
                log.exception("rx3 decode")
            if time.time() - last_push > 5:
                last_push = time.time()
                self._push()
        try:
            dev.close()
        except Exception:                                # noqa: BLE001
            pass
        self.run = False
        self._push()

    # ---------------------------------------------------------------- output
    def _log(self, text):
        try:
            self.radio.decoders.log(text)
        except Exception:                                # noqa: BLE001
            log.info(text)

    def _beacon(self, d):
        self.beacons = ([d] + self.beacons)[:50]
        where = f" at {d['lat']:.2f}, {d['lon']:.2f}" if "lat" in d else ""
        kind = "SELF-TEST" if d["selftest"] else "DISTRESS"
        ok = "checks OK" if d.get("ok1") else "check bits wrong"
        self._log(f"406 MHz {kind}: {d['type']}, {d['country']}, ID {d['hex']}{where} ({ok})")
        if not d["selftest"] and d.get("ok1") and not d.get("repeat"):
            self.radio._emit("event", {"level": "error", "text":
                f"406 MHz distress beacon heard: {d['type']}, {d['country']}{where}. Do not pass this on; if you believe "
                "a life is at risk, call 999 and ask for the Coastguard."})
        self._push()

    def status(self):
        c = self.cfg()
        return dict(c, running=self.run, error=self.error, level=self.level,
                    devices=[{"key": d.key, "label": d.label} for d in self.candidates()],
                    beacons=self.beacons[:20])

    def _push(self):
        try:
            self.radio._emit("rx3", self.status())
        except Exception:                                # noqa: BLE001
            pass
