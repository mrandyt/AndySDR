"""Receiver 3: picks the right job by time, and counts a GRAVES ping fed through its own tuning chain."""
import calendar, os, sys, time, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import numpy as np
from andysdr import rx3, meteorscatter

ts = lambda s: calendar.timegm(time.strptime(s, "%Y-%m-%d %H:%M"))
S = {"rx3_sondes": True, "rx3_job": "showers"}
assert rx3.wanted_mode({}, ts("2026-12-05 15:00")) == "adsb"            # the default job: ADS-B (the 406 watch was removed)
assert rx3.wanted_mode({"rx3_job": "auto"}, ts("2026-12-13 22:00")) == "adsb"   # the old "auto" (406) job becomes ADS-B
assert rx3.wanted_mode({"rx3_job": "adsb", "rx3_sondes": True}, ts("2026-12-13 22:00")) == "adsb"   # ADS-B job: only ADS-B
assert rx3.wanted_mode(S, ts("2026-12-05 15:00")) == "adsb"             # showers job, no shower or balloon now: aircraft
assert rx3.wanted_mode({"rx3_job": "showers"}, ts("2026-12-05 23:30")) == "adsb"   # balloons off unless ticked
assert rx3.wanted_mode(S, ts("2026-12-05 23:30")) == "sonde"
assert rx3.wanted_mode(S, ts("2026-12-13 22:00")) == "meteor"          # Geminids peak night
assert rx3.wanted_mode(S, ts("2026-12-14 03:00")) == "meteor"          # still running after midnight
assert rx3.wanted_mode({"rx3_job": "showers", "rx3_showers": False, "rx3_sondes": True}, ts("2026-12-13 23:00")) == "sonde"
assert rx3.wanted_mode({"rx3_job": "scan"}, ts("2026-12-13 22:00")) == "scan"
assert rx3.job_of({"rx3_job": "nonsense"}) == "adsb" and rx3.job_of({"rx3_job": "vdl2"}) == "vdl2"

class Dev:
    key, label = "rtlsdr:x", "fake"
    def __init__(self): self.center = 0; self.n = 0
    def set_sample_rate(self, r): pass
    def set_center(self, f): self.center = f
    def open(self): pass
    def close(self): pass
    def set_gain(self, g): pass
    def read(self, n):
        t = (np.arange(n) + self.n) / rx3.FS; self.n += n
        x = 0.01 * (np.random.randn(n) + 1j * np.random.randn(n))
        sec = self.n / rx3.FS
        if 3.0 < sec < 3.6:                                       # a 0.6 s ping 1 kHz above the dial
            x += 0.5 * np.exp(2j * np.pi * (rx3.GRAVES + 1000 - self.center) * t)
        if sec > 6: time.sleep(0.01)
        return x.astype(np.complex64)

class Radio:
    def __init__(self):
        self.s = {"rx3_enabled": True, "rx3_device": "rtlsdr:x"}
        self.meteors = meteorscatter.MeteorCounter(tempfile.mkdtemp())
        self.ev = []
    def _emit(self, k, p): self.ev.append((k, p))

rx3.wanted_mode = lambda s, now=None: "meteor"
r = Radio(); x = rx3.Rx3(r); x.candidates = lambda force=False: [Dev()]
x.restart(); time.sleep(8); x.stop()
pings = [p for k, p in r.ev if k == "meteor"]
print("pings", pings)
assert pings, "the ping was not counted"
print("rx3 OK")

# ---- aircraft jobs: ADS-B feed and VDL2 decoder wiring
import types as _t
class _Adsb:
    def __init__(self): self.started=False; self.frames=0
    def start(self): self.started=True
    def stop(self): self.started=False
    def feed(self, iq, fs): self.frames+=1
class _Decoders:
    def __init__(self): self.acars=[]
    def _acars_msg(self, m): self.acars.append(m)
class Radio2(Radio):
    def __init__(self):
        super().__init__(); self.adsb=_Adsb(); self.decoders=_Decoders()

rx3.wanted_mode = lambda s, now=None: "adsb"
r2=Radio2(); r2.s["rx3_job"]="adsb"
x=rx3.Rx3(r2); x.candidates=lambda force=False:[Dev()]
x.restart(); time.sleep(3)
assert r2.adsb.started and r2.adsb.frames>0, ("adsb", r2.adsb.started, r2.adsb.frames)
x.stop()
assert not r2.adsb.started, "adsb not stopped on shutdown"
print("rx3 ADS-B OK")

# ---- scan job: steps a band, parks on a signal
rx3.wanted_mode = lambda s, now=None: "scan"
r3 = Radio2(); r3.s.update({"rx3_job": "scan", "rx3_scan_lo": 145.4e6, "rx3_scan_hi": 145.6e6, "rx3_scan_step": 12500, "rx3_scan_sq": -50})
class ScanDev(Dev):
    def read(self, n):
        t = (np.arange(n) + self.n) / rx3.FS; self.n += n
        x = 0.003 * (np.random.randn(n) + 1j * np.random.randn(n))
        if abs(self.center - 145500000) < 400000:      # the signal is seen wherever 145.5 MHz is inside the window
            f = 145500000 - self.center
            x += 0.5 * np.exp(2j * np.pi * f * t) * np.exp(1j * 2 * np.sin(2 * np.pi * 1200 * t))
        if self.n / rx3.FS > 8: time.sleep(0.01)
        return x.astype(np.complex64)
xs = rx3.Rx3(r3); xs.candidates = lambda force=False: [ScanDev()]
xs.restart(); time.sleep(7); st = xs.status(); xs.stop()
assert st["mode"] == "scan" and st["scan_hits"], ("scan", st.get("scan_hits"))
print("rx3 scan OK")
