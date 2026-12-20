"""Receiver 4: STD-C on a spare dongle (lbandrx.LbandRx), run against a simulated dongle and decoder."""
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from andysdr import lbandrx as L
from andysdr import receivers as R
from andysdr import decoders as D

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

    def __init__(self, key="rtlsdr:L4"):
        self.key, self.label, self.index = key, "Spare dongle " + key, 7
        self.bias = False
        self.bias_writes = []
        self.center = 0
        self.gain = None
        self.opened = False
        self.last_sample_t = 0.0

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
        t = np.arange(n) / L.FS
        return (0.3 * np.exp(-2j * np.pi * L.SHIFT * t) + 0.01 * (np.random.randn(n) + 1j * np.random.randn(n))).astype(np.complex64)


class FakeRunner:
    made = []

    def __init__(self, exe, out, sub, on_message=None, on_status=None, on_log=None, popen=None, on_stdc=None):
        self.sub, self.on_stdc, self.on_status = sub, on_stdc, on_status
        self.offsets, self.stats, self.meas, self.stopped = [], {}, None, False
        FakeRunner.made.append(self)

    def start(self): pass
    def stop(self): self.stopped = True
    def feed(self, iq, fs, offset=0.0): self.offsets.append(offset)
    def measurement(self): return self.meas


class Decoders:
    images_dir = __import__("tempfile").mkdtemp()

    def __init__(self):
        self.got = []

    def _stdc_msg(self, m, freq=None): self.got.append((m, freq))
    def _acars_msg(self, m): pass
    def log(self, t): pass


class Radio:
    def __init__(self):
        self.s = Settings()
        self.decoders = Decoders()
        self.dev = None
        self.events = []
        self.satrx = None
        self.rx3 = None

    def _emit(self, kind, d): self.events.append((kind, d))


dev = FakeDev()
L.devices.list_rtl_native = lambda: [dev]
L.aero_mod.AeroRunner = FakeRunner
import andysdr.decoders as decmod
decmod.find_exe = lambda base, ov=None: "satdump.exe"

radio = Radio()
rx = L.LbandRx(radio)
radio.rx4 = rx

# 1. off by default; switching on starts it on the chosen dongle
check("off until switched on", not rx.cfg()["enabled"] and not rx.run)
rx.configure(enabled=True, device="rtlsdr:L4", gain=38)
time.sleep(0.4)
check("running on the chosen dongle", rx.run and dev.opened and dev.gain == 38)
check("tuned 150 kHz above 1537.100 MHz", dev.center == L.DEFAULT_FREQ + L.SHIFT)
r1 = FakeRunner.made[-1]
check("STD-C decoder started", r1.sub == "stdc")
check("carrier offset given to the decoder", r1.offsets and abs(r1.offsets[-1] + L.SHIFT) < 1)
check("settings saved", Settings.saved >= 1)
check("bias-T left off unless asked", dev.bias_at_open is False)
time.sleep(0.2)
check("spectrum frames for the screen", any(k == "spectrum4" for k, _ in radio.events))

# 2. a STD-C message goes into the shared list with this receiver's frequency
r1.on_stdc({"text": "NAVAREA I 123/26 gale warning"})
check("message passed on with 1537.100 MHz", radio.decoders.got and radio.decoders.got[-1][1] == L.DEFAULT_FREQ)

# 3. cold-start drift is followed in software, no retune
r1.meas = (420.0, 12.0)
rx._centre_t = 0
rx._keep(time.time())
time.sleep(0.15)
check("auto-centre: trim follows the carrier", rx.trim == 420.0)
check("auto-centre: the dongle is not retuned", dev.center == L.DEFAULT_FREQ + L.SHIFT)
check("auto-centre: new offset reaches the decoder", abs(r1.offsets[-1] - (420.0 - L.SHIFT)) < 1)

# 4. a long way off (beyond 2.5 kHz) could be a neighbouring carrier: seen once it is not followed, seen twice running it is
rx._centre_t = 0
r1.meas = (6000.0, 15.0)
rx._keep(time.time())
check("a single 6 kHz reading is not followed", rx.trim == 420.0)
rx._centre_t = 0
r1.meas = (6900.0, 15.0)                              # a different place a moment later: still not the same carrier
rx._keep(time.time())
check("two different far readings are not followed", rx.trim == 420.0)
rx._centre_t = 0
r1.meas = (-3900.0, 12.0)
rx._keep(time.time())
rx._centre_t = 0
r1.meas = (-3850.0, 12.0)
rx._keep(time.time())
check("the same far carrier seen twice is followed (warm-up drift)", abs(rx.trim - (420.0 - 3850.0)) < 1)
rx._centre_t = 0
r1.meas = (9000.0, 15.0)
rx._keep(time.time())
rx._centre_t = 0
rx._keep(time.time())
check("beyond 7 kHz is never followed", abs(rx.trim - (420.0 - 3850.0)) < 1)
rx.trim = 420.0

# 4b. an AERO channel has neighbours: the automatic follower stays out of it (the Centre on carrier button is for that)
rx.s["rx4_mode"] = "p1200"
rx._centre_t = 0
r1.meas = (300.0, 15.0)
t_before = rx.trim
rx._keep(time.time())
check("AERO mode: no automatic following", rx.trim == t_before)
rx.s["rx4_mode"] = "stdc"
rx._centre_t = 0
rx._keep(time.time())
check("STD-C mode: still follows", rx.trim == t_before + 300.0)
rx.trim = 420.0

# 5. lock keeper: unlocked for a long time with a carrier there -> restart the decoder once
r1.meas = (50.0, 9.0)
rx._unlocked_since = time.time() - L.LOCK_KEEP_RESTART_S - 5
rx._restarted_t = 0
rx._keep(time.time())
check("lock keeper restarts the decoder", r1.stopped and FakeRunner.made[-1] is not r1 and rx.restarts == 1)
r2 = FakeRunner.made[-1]
r2.meas = (50.0, 9.0)
rx._unlocked_since = time.time() - L.LOCK_KEEP_RESTART_S - 5
rx._keep(time.time())
check("... but not again straight away", rx.restarts == 1)
r2.stats = {"lock": 1}
rx._keep(time.time())
check("a lock is remembered", rx.last_lock > 0 and rx._unlocked_since is None)

# 6. status for the screen
st = rx.status()
check("status has what the screen shows", all(k in st for k in ("running", "doing", "snr", "trim", "devices", "messages")))

# 7. a dongle another receiver uses is refused
class Rx3:
    def cfg(self): return {"device": "rtlsdr:L4"}
rx.stop()
radio.rx3 = Rx3()
rx.restart()
check("refuses a dongle Receiver 3 uses", not rx.run and "already used" in rx.error)
radio.rx3 = None

# 8. stopping switches the bias-T off
rx.configure(bias=True)
time.sleep(0.3)
check("bias-T on when asked", dev.bias_at_open is True)
rx.stop()
check("bias-T switched off when it stops", ("biastee", False) in dev.bias_writes and not dev.bias)

# 9. the receiver list shows it only when switched on; its spectrum is stream index 3
hub = R.ReceiverHub(radio)
radio.s["rx4_enabled"] = False
ids_off = [x["id"] for x in [{"id": i} for i in R.ORDER if i != "stdc" or radio.rx4.cfg()["enabled"]]]
check("hidden when off", "stdc" not in ids_off)
check("its spectrum is stream index 3", R.tagged("spectrum4", {"center": 1.0, "fs": 2.0, "freq": 3.0, "data": b"x"})[2][1] == 3)
st = hub.get("stdc").status()
check("hub status for Receiver 4", st["id"] == "stdc" and st["mode"] == "DIG25")

# 10. the same message heard on both receivers is shown once
dm = D.DecoderManager.__new__(D.DecoderManager)
out = []
dm.emit = lambda k, v: out.append((k, v))
dm.log = lambda *a, **k: None
dm.freq_fn = lambda: 8040000
dm._stdc_msg({"text": "SECURITE same message"})
dm._stdc_msg({"text": "SECURITE same message"}, freq=1537100000)
check("same message from two receivers shown once", sum(1 for k, _ in out if k == "stdc") == 1)
dm._stdc_msg({"text": "a different message"}, freq=1537100000)
check("Receiver 4's frequency is kept on its messages", out[-1][1]["freq"] == 1537100000)

# 11. centre on the carrier by hand (19 Dec): moves the number, no retune, no decoder restart, works while locked
rx.configure(enabled=True, device="rtlsdr:L4", gain=38)
time.sleep(0.4)
r2 = FakeRunner.made[-1]
f0, ctr0, n_made = rx.cfg()["freq"], dev.center, len(FakeRunner.made)
r2.meas = None
ok, msg = rx.centre()
check("centre: nothing measured -> a clear message, nothing moves", not ok and "No carrier" in msg and rx.cfg()["freq"] == f0)
r2.meas = (800.0, 1.0)
check("centre: a weak reading is not trusted", not rx.centre()[0])
rx.trim = 120.0
r2.meas = (-310.0, 12.0)
r2.stats = {"lock": True}
check("status shows how far the carrier is off the cursor", rx.status()["off_hz"] == -310)
ok, msg = rx.centre()
check("centre: moved onto the carrier while locked", ok and rx.cfg()["freq"] == f0 + 120 - 310 and rx.trim == 0.0)
check("centre: the dongle is not retuned", dev.center == ctr0)
check("centre: the decoder is not restarted", len(FakeRunner.made) == n_made and not r2.stopped)
check("centre: the decoder's offset is unchanged", abs((rx.cfg()["freq"] + rx.trim - dev.center) - (f0 + 120 - 310 - dev.center)) < 1)
r2.meas = (3.0, 12.0)
ok, msg = rx.centre()
check("centre: already centred says so and changes nothing", ok and "Already" in msg and rx.cfg()["freq"] == f0 - 190)

# 12. channel width: stored, bounded, handed to the running decoder's feed
class Bridge:
    lp = None
    def set_lowpass(self, w): Bridge.lp = w
r2.bridge = Bridge()
rx.configure(bw=10000)
check("width: 10 kHz stored and applied live", rx.cfg()["bw"] == 10000 and Bridge.lp == 10000)
rx.configure(bw=0)
check("width: 0 = default, no extra filter", rx.cfg()["bw"] == 0 and Bridge.lp == 0)
try:
    rx.configure(bw=500)
    check("width: 500 Hz refused", False)
except ValueError:
    check("width: 500 Hz refused", rx.cfg()["bw"] == 0)
hub2 = R.ReceiverHub(radio)
ok, err = hub2.command("stdc", "bandwidth", value=25000)
check("width: the receiver list command reaches Receiver 4", ok and rx.cfg()["bw"] == 25000)
ok, err = hub2.command("meteor", "bandwidth", value=25000)
check("width: other receivers still refuse it", not ok)
rx.configure(bw=0)

# 13. Hold: keep a locked STD-C signal locked (19 Dec: a stray scroll cost 3 h)
rx.configure(mode="stdc", freq=1537096100)
r3 = FakeRunner.made[-1]
check("hold: on by default", rx.cfg()["hold"] is True)
check("hold: a frequency typed in Settings for STD-C becomes the home channel", rx.cfg()["home"] == 1537096100)
r3.stats = {"lock": True}
try:
    rx.screen_tune(1537645800)
    check("hold: a spectrum tune while locked is refused", False)
except ValueError as e:
    check("hold: a spectrum tune while locked is refused", "held" in str(e) and rx.cfg()["freq"] == 1537096100)
rx.screen_tune(1537096150)
check("hold: a nudge under 100 Hz is allowed", rx.cfg()["freq"] == 1537096150)
rx.configure(freq=1537096100)
rx.runner.stats = {"lock": True}                          # a retune starts a new decoder: lock it again
ok, err = R.ReceiverHub(radio).command("stdc", "tune", freq=1537645800)
check("hold: the receiver list tune command reports the refusal", not ok and "Hold" in err)
rx.configure(hold=False)
rx.screen_tune(1537645800)
check("hold: with Hold off the spectrum tunes freely", rx.cfg()["freq"] == 1537645800)
rx.configure(hold=True, freq=1537096100)
rx.runner.stats = {"lock": True}
# locked long enough -> the channel is learned
rx._locked_since = None
t = 5000.0
rx._keep(t)
rx.s["rx4_home"] = 0
rx._keep(t + 61)
check("hold: a channel locked for a minute is learned as home", rx.cfg()["home"] == 1537096100)
# lost the lock off the channel: back after 3 minutes
rx.runner.stats = {"lock": False}
rx.runner.meas = None
rx.s["rx4_freq"] = 1537645800
rx._manual_t = 0.0
n = len(FakeRunner.made)
rx._unlocked_since = None
rx._keep(t + 100)
check("hold: not yet - unlocked for no time", rx.cfg()["freq"] == 1537645800)
rx._keep(t + 100 + 181)
check("hold: unlocked 3 min away from home -> back to the STD-C channel", rx.cfg()["freq"] == 1537096100)
check("hold: the decoder was restarted on the right channel", len(FakeRunner.made) == n + 1)
# a deliberate tune while unlocked pauses the return
rx.runner.stats = {"lock": False}
rx._unlocked_since = None; rx._home_t = 0.0
rx.screen_tune(1537645800)
rx._manual_t = time.time()
rx._keep(time.time())
rx._keep(time.time() + 400)
check("hold: a deliberate tune pauses the automatic return", rx.cfg()["freq"] == 1537645800)
# AERO -> STD-C goes back to the home channel
rx.configure(hold=True)
rx.s["rx4_home"] = 1537096100
rx.configure(mode="auto", freq=1545820000)
check("hold: AERO frequency in Settings does not replace the STD-C home", rx.cfg()["home"] == 1537096100 and rx.cfg()["freq"] == 1545820000)
rx.configure(mode="stdc")
check("hold: back to STD-C from AERO returns to the home channel", rx.cfg()["freq"] == 1537096100)
rx.configure(mode="auto", freq=1545820000)
rx._keep(time.time() + 1000); rx._keep(time.time() + 1500)
check("hold: nothing is forced in AERO mode", rx.cfg()["freq"] == 1545820000)
rx.configure(mode="stdc")

# two dongles with the same serial: the bias-T must not go on (it could power the wrong cable)
rx.stop()
class Twin:
    def __init__(self, serial): self.serial = serial
twins = [Twin("00000001"), Twin("00000001"), Twin("DIPOLE")]
real_list = devices_list = L.devices.list_rtl_native
L.devices.list_rtl_native = lambda with_positions=True: twins
check("shared serial is spotted", L.devices.shared_serial("rtlsdr:00000001") == "00000001")
check("a unique serial is fine", L.devices.shared_serial("rtlsdr:DIPOLE") == "")
check("position keys are not affected", L.devices.shared_serial("rtlpos:1") == "")
rx.configure(enabled=True, device="rtlsdr:00000001", bias=True)
time.sleep(0.3)
check("bias-T refused on a shared serial: nothing started", not rx.run and "two dongles" in (rx.error or ""))
L.devices.list_rtl_native = real_list

print("ALL OK" if not fails else "FAILED")
sys.exit(1 if fails else 0)
