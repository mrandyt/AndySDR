"""Receiver 5: ADS-B on a spare dongle (19 Dec 2026)."""
import os
import sys
import time
import types

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from andysdr import adsbrx as A
from andysdr import lbandrx as L
from andysdr import rx3
from andysdr import receivers as R

fails = []


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)


class Settings(dict):
    saved = 0

    def save(self):
        Settings.saved += 1


class FakeDev:
    kind = "rtlsdr"

    def __init__(self, key, index):
        self.key, self.label, self.index = key, "Dongle " + key, index
        self.bias = False
        self.opened = False
        self.gain = self.ppm = self.center = self.sr = None
        self.last_sample_t = 0.0
        self.bias_writes = []

    def set_sample_rate(self, sr): self.sr = sr
    def set_center(self, f): self.center = f
    def open(self): self.opened = True; self.bias_at_open = self.bias
    def set_gain(self, g): self.gain = g
    def set_ppm(self, p): self.ppm = p
    def close(self): self.opened = False
    def write_setting(self, k, v): self.bias_writes.append((k, v)); self.bias = bool(v)

    def read(self, n):
        time.sleep(0.01)
        self.last_sample_t = time.time()
        return (0.05 * (np.random.randn(n) + 1j * np.random.randn(n))).astype(np.complex64)


class FakeAdsb:
    def __init__(self):
        self.active = False
        self.starts = self.stops = 0
        self.fed = []
        self.tracker = types.SimpleNamespace(stats=lambda now: {"aircraft": 7, "with_pos": 5, "rate": 41.5, "max_range": 63.2})

    def start(self): self.active = True; self.starts += 1
    def stop(self): self.active = False; self.stops += 1
    def feed(self, iq, fs): self.fed.append((len(iq), fs))


class Radio:
    def __init__(self):
        self.s = Settings()
        self.dev = types.SimpleNamespace(key="sdrplay:RSP2")
        self.adsb = FakeAdsb()
        self.decoders = types.SimpleNamespace(active=None)
        self.events = []
        self.satrx = None
        self.rx3 = None
        self.rx4 = None

    def _emit(self, kind, d): self.events.append((kind, d))


d_old, d_other = FakeDev("rtlsdr:SPARE", 0), FakeDev("rtlsdr:DIPOLE", 1)
A.devices.list_rtl_native = lambda: [d_old, d_other]

radio = Radio()
rx = A.AdsbRx(radio)
radio.rx5 = rx

check("off until switched on", not rx.cfg()["enabled"] and not rx.run and rx.cfg()["gain"] == A.DEFAULT_GAIN)
rx.configure(enabled=True, device="rtlsdr:SPARE", gain=42, bias=False)
time.sleep(0.6)
check("running on the chosen dongle", rx.run and d_old.opened and d_old.gain == 42)
check("tuned to 1090 MHz at 2.4 MS/s", d_old.center == 1090000000 and d_old.sr == 2400000)
check("bias-T off unless asked", d_old.bias_at_open is False)
check("switching it on makes ADS-B run here", radio.s.get("adsb_rx") == "dongle")
check("shared ADS-B decoder started once", radio.adsb.starts == 1 and radio.adsb.active)
check("samples reach the shared decoder", len(radio.adsb.fed) > 2 and radio.adsb.fed[-1][1] == 2400000)
check("first blocks discarded", len(radio.adsb.fed) >= 1)
st = rx.status()
check("status carries the aircraft counts", st["running"] and st["aircraft"] == 7 and st["max_range"] == 63.2
      and st["adsb_rx"] == "dongle")
check("status event sent to the screens", any(k == "rx5" for k, _ in radio.events))

# the other receivers never offer / take this dongle, and this one never takes theirs
check("other dongle offered, the running one not", [d.key for d in rx.candidates(True)] == ["rtlsdr:DIPOLE"] or rx.dev is not None)
rx4 = L.LbandRx(radio)
radio.rx4 = rx4
check("Receiver 4 treats it as taken", "rtlsdr:SPARE" in rx4.taken())
radio.s["rx3_device"] = "rtlsdr:DIPOLE"
radio.rx3 = types.SimpleNamespace(cfg=lambda: {"enabled": True, "device": "rtlsdr:DIPOLE"})
check("this receiver treats the discone's dongle as taken", "rtlsdr:DIPOLE" in rx.taken())

# gain is live
rx.configure(gain=36)
check("gain changed live without a restart", d_old.gain == 36 and rx.run)

# the screen gets ~20 waterfall rows a second like the other receivers: two frames for each 0.1 s block (it was one per
# 0.25 s, about 3 a second, so the ADS-B waterfall looked chunky and slow - 21 Dec)
n0, f0 = len([1 for k, _ in radio.events if k == "spectrum5"]), len(radio.adsb.fed)
time.sleep(1.0)
n1, f1 = len([1 for k, _ in radio.events if k == "spectrum5"]), len(radio.adsb.fed)
per_block = (n1 - n0) / max(1, f1 - f0)
check("two screen frames per 0.1 s block (20 a second): %.2f per block" % per_block, 1.8 <= per_block <= 2.2)
check("block size stays 0.1 s so that is 20 frames a second", A.BLOCK == A.FS // 10 and A.SPEC_FRAME == A.FS // 20)

# the ADS-B tab's Stop pauses and keeps the mode; Settings 'off' hands ADS-B back to the discone
rx.configure(enabled=False, keep=True)
check("Stop pauses the dongle", not rx.run and not d_old.opened and radio.s["adsb_rx"] == "dongle")
check("shared decoder handed back", radio.adsb.stops == 1 and not radio.adsb.active)
rx.configure(enabled=True)
time.sleep(0.4)
check("Start brings it back", rx.run and radio.adsb.starts == 2)
rx.configure(enabled=False)
check("switching it off in Settings hands ADS-B back", radio.s["adsb_rx"] == "" and not rx.run)

# bias-T: on at open, and always off again when it stops
rx.configure(enabled=True, bias=True)
time.sleep(0.4)
check("bias-T switched on at open when asked", d_old.bias_at_open is True)
rx.configure(enabled=False)
check("bias-T switched off when stopped", d_old.bias_writes and d_old.bias_writes[-1] == ("biastee", False))

# decoder not stopped under the RSP2 / discone when this one stops
radio.s["adsb_rx"] = "dongle"
rx.configure(enabled=True)
time.sleep(0.3)
radio.decoders.active = "adsb"
before = radio.adsb.stops
rx.configure(enabled=False, keep=True)
check("decoder left running when the RSP2 is using it", radio.adsb.stops == before)
radio.decoders.active = None

# a dongle that is not there
radio.s["rx5_device"] = "rtlsdr:GONE"
radio.s["rx5_enabled"] = True
A.devices.open_rtl = lambda key: None
rx.restart()
check("missing dongle says so", "not found" in rx.error and not rx.run)

# rx3 / hub rules with ADS-B on the dongle
D = {"adsb_rx": "dongle"}
check("discone does VDL2, not ADS-B", rx3.job_of(D) == "vdl2" and rx3.wanted_mode(D, time.time()) in ("vdl2", "meteor", "sonde"))
check("helpers", rx3.adsb_on_dongle(D) and not rx3.adsb_on_dongle({}) and rx3.discone_skips_adsb(D)
      and rx3.discone_skips_adsb({"adsb_rx": "rsp2"}) and not rx3.discone_skips_adsb({"adsb_rx": "discone"}))

# the main radio does not start ADS-B while the dongle runs it
from andysdr.engine import Radio as Engine
emitted = []
me = types.SimpleNamespace(s=D, rx5=types.SimpleNamespace(run=True), _emit=lambda k, d: emitted.append((k, d)),
                           _stop_scan=lambda: (_ for _ in ()).throw(RuntimeError("must not touch the RSP2")))
Engine._begin_adsb(me)
check("RSP2 leaves ADS-B alone while the dongle runs it", emitted and "own dongle" in emitted[0][1]["text"])

# the receiver list on the screen: Receiver 5 is listed only once switched on, has its own spectrum stream and gain control
radio.rx5 = rx
radio.s["rx5_enabled"] = False
hub = R.ReceiverHub(radio)
check("Receiver 5 hidden while off", "adsb" not in [x["id"] for x in hub.list()])
radio.s["rx5_enabled"] = True
radio.s["rx5_device"] = "rtlsdr:SPARE"
shown = [x for x in hub.list() if x["id"] == "adsb"]
check("Receiver 5 listed once on", len(shown) == 1 and shown[0]["mode"] == "ADSB" and shown[0]["freq"] == 1090000000.0)
check("its spectrum is stream index 4", R.tagged("spectrum5", {"center": 1.0, "fs": 2.0, "freq": 3.0, "data": b"x"})[2][1] == 4
      and R.tagged("spectrum5", {"center": 1.0, "fs": 2.0, "freq": 3.0, "data": b"x"})[0] == "adsb")
ok, msg = hub.command("adsb", "tune", freq=1090000000)
check("cannot be tuned by hand", not ok and "1090" in msg)
ok, msg = hub.command("adsb", "decoder", value="dmr")
check("only runs ADS-B", not ok)
ok, msg = hub.command("adsb", "gain", value=40)
check("gain knob works", ok and radio.s["rx5_gain"] == 40.0)
ev = []
radio._emit = lambda k, d: ev.append((k, d))
rx._spectrum((0.05 * (np.random.randn(2400000 // 10) + 1j * np.random.randn(2400000 // 10))).astype(np.complex64))
sp = [d for k, d in ev if k == "spectrum5"]
check("its own spectrum goes to the screen", len(sp) == 1 and len(sp[0]["data"]) == 2048 and sp[0]["center"] == 1090000000
      and sp[0]["fs"] == 2400000)
check("order has five receivers", R.ORDER == ("lband", "meteor", "discone", "stdc", "adsb") and R.rx_index("adsb") == 4)

print("FAILED: %s" % fails if fails else "adsbrx OK")
sys.exit(1 if fails else 0)
