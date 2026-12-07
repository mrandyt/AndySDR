"""Receiver 3 (discone): recovers by itself when the dongle's USB read stalls, refuses frequencies the R820T cannot
tune, and accepts every manual mode.

The bug this covers (7 Dec 2026): in manual / ADS-B / scan mode a stalled read just returned empty blocks for ever -
the level froze, the waterfall stopped, and tuning or mode changes never took - until AndySDR was restarted."""
import os, sys, time, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import numpy as np
from andysdr import rx3, meteorscatter


class Radio:
    def __init__(self):
        self.s = {"rx3_enabled": True, "rx3_device": "rtlsdr:x"}
        self.meteors = meteorscatter.MeteorCounter(tempfile.mkdtemp())
        self.ev = []
    def _emit(self, k, p): self.ev.append((time.time(), k, p))


class StallDev:
    """A dongle that streams, then stalls (empty reads, like a wedged USB transfer) until it is reopened."""
    key, label = "rtlsdr:x", "fake stalling dongle"
    def __init__(self):
        self.center = 0; self.gain = None; self.opens = 0; self.sample_rate = rx3.FS
        self.last_sample_t = 0.0; self.stalled = False
    def set_sample_rate(self, r): self.sample_rate = r
    def set_center(self, f): self.center = f
    def open(self):
        self.opens += 1
        self.stalled = False                       # a reopen resets the transfer buffer, as on the real dongle
        self.last_sample_t = time.time()
    def close(self): pass
    def set_gain(self, g): self.gain = g
    def read(self, n):
        if self.stalled:
            time.sleep(0.02)
            return np.zeros(0, np.complex64)
        time.sleep(0.004)
        self.last_sample_t = time.time()
        return (0.01 * (np.random.randn(n) + 1j * np.random.randn(n))).astype(np.complex64)


def spec_after(ev, t):
    return sum(1 for (ts, k, _p) in ev if k == "spectrum3" and ts > t)


# ---- 1. a healthy stream is never reopened by the watchdog
rx3.STALL_SECS = 1.0                               # speed the test up (the real value is 4 s)
r = Radio(); x = rx3.Rx3(r); dev = StallDev(); x.candidates = lambda force=False: [dev]
x.manual_tune(freq=118_000_000, mode="AM")
x.restart(); time.sleep(3.0)
assert dev.opens == 1 and getattr(x, "reopens", 0) == 0, ("healthy stream was reopened", dev.opens, getattr(x, "reopens", 0))
assert spec_after(r.ev, 0) > 5, "no waterfall rows while streaming"
print("healthy stream: no reopen OK")

# ---- 2. the read stalls mid-stream: the watchdog reopens the dongle and the waterfall comes back
t_stall = time.time(); dev.stalled = True
time.sleep(0.6)
assert spec_after(r.ev, t_stall + 0.3) == 0, "rows still arriving while stalled - the fake is not stalling"
time.sleep(rx3.STALL_SECS + 2.0)                  # watchdog fires, reopens, samples flow again
st = x.status()
assert dev.opens >= 2, ("dongle was not reopened", dev.opens)
assert st["reopens"] >= 1, ("status does not show the reopen", st.get("reopens"))
t_back = time.time(); time.sleep(1.0)
assert spec_after(r.ev, t_back) > 3, "waterfall did not come back after the reopen"
assert x.run and not x.error, ("receiver stopped / errored", x.run, x.error)
assert x.m_mode == "AM" and x.m_freq == 118_000_000, ("manual tuning lost over the reopen", x.m_mode, x.m_freq)
print("stall -> reopen -> waterfall back OK (reopens=%d)" % st["reopens"])

# ---- 3. a mode change made during the stall still lands once it recovers
dev.stalled = True
x.manual_tune(mode="NFM")
time.sleep(rx3.STALL_SECS + 2.5)
assert x.m_mode == "NFM" and x.mrx is not None and x.mrx.mode == "NFM", ("mode change lost", x.m_mode, getattr(x.mrx, "mode", None))
print("mode change through a stall OK")
x.stop()

# ---- 4. tune guard + every manual mode accepted (no thread needed)
y = rx3.Rx3(Radio())
y.m_freq = 98_500_000
y.manual_tune(freq=59_000)                       # 0.059 MHz: the R820T cannot tune it (this wedged the discone)
assert y.m_freq == 98_500_000, ("out-of-range tune accepted", y.m_freq)
y.manual_tune(freq=2_400_000_000)                 # above the tuner's range
assert y.m_freq == 98_500_000, ("out-of-range tune accepted", y.m_freq)
y.manual_tune(mode="CW")                          # CW's default (10.14 MHz) is HF: keep the current frequency
assert y.m_mode == "CW" and y.m_freq == 98_500_000, ("CW jumped to HF", y.m_mode, y.m_freq)
y.manual_tune(mode="LSB")
assert y.m_mode == "LSB" and y.m_freq == 98_500_000, ("LSB jumped to HF", y.m_mode, y.m_freq)
y.manual_tune(mode="DIG")                         # used to be silently ignored
assert y.m_mode == "DIG", y.m_mode
y.manual_tune(mode="DIG25")
assert y.m_mode == "DIG25", y.m_mode
y.manual_tune(mode="FM")                          # FM on this radio means narrow FM
assert y.m_mode == "NFM", y.m_mode
y.manual_tune(freq=118_000_000, mode="am")        # lower case is fine
assert y.m_mode == "AM" and y.m_freq == 118_000_000, (y.m_mode, y.m_freq)
y.manual_tune(mode="WFM")                         # WFM's default (99 MHz) is in range: jump there
assert y.m_freq == 99_000_000, y.m_freq
print("tune guard + modes OK")
print("rx3 stall OK")
