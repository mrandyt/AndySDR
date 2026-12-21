"""21 Dec: the discone's dongle shared on the network as an rtl_tcp server, for SDR++ / SDR# on another PC."""
import os, socket, struct, sys, time
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from andysdr import rtlshare as RS
from andysdr import rx3 as R

fails = []
def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok: fails.append(name)

# --- who may connect
for a, want in (("192.168.0.66", True), ("10.1.2.3", True), ("172.16.5.5", True), ("100.88.197.95", True), ("127.0.0.1", True),
                ("::1", True), ("::ffff:192.168.0.9", True), ("8.8.8.8", False), ("81.2.69.160", False), ("100.200.1.1", False), ("junk", False)):
    check(f"allowed({a}) is {want}", RS.allowed(a) is want)

# --- bytes survive the float round trip exactly
raw = np.arange(256, dtype=np.uint8)
f = (raw.astype(np.float32) - 127.4) / 128.0
iq = (f[0::2] + 1j * f[1::2]).astype(np.complex64)
check("8-bit samples come back exactly", RS.to_u8(iq) == raw.tobytes())

class FakeDev:
    key, label, index = "rtlsdr:DISCONE", "Fake discone", 3
    tuner_type, gain_steps, _gains = 5, [0.9, 1.4, 2.7], [9, 14, 27]
    def __init__(self):
        self.opened = self.closed = False
        self.log = []
    def open(self): self.opened = True
    def close(self): self.closed = True
    def set_sample_rate(self, v): self.log.append(("rate", v))
    def set_center(self, v): self.log.append(("freq", v))
    def set_ppm(self, v): self.log.append(("ppm", v))
    def write_setting(self, k, v): self.log.append((k, v))
    def raw_gain_mode(self, m): self.log.append(("gmode", m))
    def raw_gain(self, t): self.log.append(("gain", t))
    def raw_agc(self, on): self.log.append(("agc", on))
    def raw_direct(self, m): self.log.append(("direct", m))
    def raw_offset(self, on): self.log.append(("offset", on))
    def read(self, n):
        time.sleep(0.005)
        return (0.1 * (np.random.randn(n) + 1j * np.random.randn(n))).astype(np.complex64)

def recv_n(c, n):
    b = b""
    while len(b) < n:
        x = c.recv(n - len(b))
        if not x: break
        b += x
    return b

dev = FakeDev()
states = []
sh = RS.RtlShare(dev, 0, "127.0.0.1", on_state=lambda: states.append(1))
sh.start()
check("dongle opened and a free port chosen", dev.opened and sh.port > 0 and sh.run)
c = socket.create_connection(("127.0.0.1", sh.port), timeout=5)
hdr = recv_n(c, 12)
check("rtl_tcp header: RTL0, tuner type, gain count", hdr[:4] == b"RTL0" and struct.unpack(">II", hdr[4:]) == (5, 3))
data = recv_n(c, 40000)
check("then 8-bit I/Q streams", len(data) == 40000 and 100 < np.frombuffer(data, np.uint8).mean() < 155)
check("one client is shown", sh.client == "127.0.0.1" and sh.status()["client"] == "127.0.0.1")
for cmd, val in ((1, 118000000), (2, 2400000), (3, 1), (4, 280), (5, (-12) & 0xFFFFFFFF), (8, 1), (9, 2), (10, 1), (13, 1), (14, 1), (6, 5), (7, 1)):
    c.sendall(struct.pack(">BI", cmd, val))
time.sleep(0.4)
want = [("freq", 118000000), ("rate", 2400000), ("gmode", True), ("gain", 280), ("ppm", -12), ("agc", True), ("direct", 2),
        ("offset", True), ("gain", 14), ("biastee", "true")]
got = [x for x in dev.log if x not in (("rate", RS.DEFAULT_RATE), ("freq", RS.DEFAULT_FREQ))]
check(f"commands reach the dongle ({got})", got == want)
c2 = socket.create_connection(("127.0.0.1", sh.port), timeout=5)
c2.settimeout(3)
check("a second program is refused while one is connected", c2.recv(16) == b"" and sh.rejected == 1)
c.close(); c2.close()
time.sleep(0.8)
check("when the program leaves, nobody is connected and the idle clock restarts", sh.client == "" and time.time() - sh.idle_since < 2 and len(states) >= 2)
c3 = socket.create_connection(("127.0.0.1", sh.port), timeout=5)
check("the next program can connect", recv_n(c3, 12)[:4] == b"RTL0")
c3.close()
time.sleep(0.5)
real = RS.allowed
RS.allowed = lambda ip: False
c4 = socket.create_connection(("127.0.0.1", sh.port), timeout=5); c4.settimeout(3)
check("an address off the home network is refused", c4.recv(16) == b"" and sh.rejected == 2)
RS.allowed = real; c4.close()
sh.stop()
check("stop closes the dongle", dev.closed and not sh.run)

# --- the port is taken: a plain error, dongle closed again
blocker = socket.socket(); blocker.bind(("127.0.0.1", 0)); blocker.listen(1)
d2 = FakeDev(); sh2 = RS.RtlShare(d2, blocker.getsockname()[1], "127.0.0.1")
try:
    sh2.start(); ok = False
except RuntimeError as e:
    ok = "cannot listen" in str(e) and d2.closed
check("port already in use gives a plain error and frees the dongle", ok)
blocker.close()

# --- the Discone receiver: share on / off / hand back
class S(dict):
    saved = 0
    def save(self): S.saved += 1
class Radio:
    def __init__(self, s): self.s = s; self.ev = []
    def _emit(self, k, d): self.ev.append((k, d))
d3 = FakeDev()
R.devices.list_rtl_native = lambda: [d3]
s = S(rx3_enabled=True, rx3_device="rtlsdr:DISCONE", rx3_job="vdl2", rx3_share_port=0)
rx = R.Rx3(Radio(s)); rx._loop = lambda: time.sleep(0.5)
rx.configure(share=True)
st = rx.status()
check("sharing: receiver not running its own job, share reported", st["share"] and st["shared"] and st["shared"]["running"] and not st["running"] and d3.opened and rx.dev is None)
check("config carries the share switch", rx.cfg()["share"] is True and s["rx3_share"] is True)
rx.configure(share=False)
st = rx.status()
check("switching off stops the share and gives the dongle back to the receiver", not st["shared"] and rx.share is None and d3.closed and rx.run and rx.dev is d3)
rx.stop()
# the dongle will not open for sharing: falls back to the normal receiver, switch cleared
class Bad(FakeDev):
    def open(self): raise RuntimeError("rtlsdr_open failed (-1)")
b = Bad(); R.devices.list_rtl_native = lambda: [b]
s2 = S(rx3_enabled=True, rx3_device="rtlsdr:DISCONE")
rx2 = R.Rx3(Radio(s2)); rx2._loop = lambda: time.sleep(0.2)
rx2.configure(share=True)
check("a dongle that will not open: switch goes off, plain message, normal receiver carries on", s2["rx3_share"] is False and "rtlsdr_open" in rx2.status()["share_error"] and rx2.run)
rx2.stop()
# idle hand-back
R.SHARE_IDLE_S, R.SHARE_WATCH_S = 0.5, 0.2
d4 = FakeDev(); R.devices.list_rtl_native = lambda: [d4]
s3 = S(rx3_enabled=True, rx3_device="rtlsdr:DISCONE", rx3_share_port=0)
rx3 = R.Rx3(Radio(s3)); rx3._loop = lambda: time.sleep(0.2)
rx3.configure(share=True)
check("sharing starts", rx3.share is not None)
time.sleep(1.8)
check("nobody connected: the dongle is handed back by itself", s3["rx3_share"] is False and rx3.share is None and rx3.run)
rx3.stop()
print("FAILED: %s" % fails if fails else "rtlshare OK")
sys.exit(1 if fails else 0)
