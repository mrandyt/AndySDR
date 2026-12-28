"""MeshCore and Meshtastic together on the discone (27 Dec 2026): one 960 kS/s stream, two LoRa networks 93 kHz apart."""
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["HOME"] = os.environ["APPDATA"] = tempfile.mkdtemp()
import numpy as np
from scipy import signal
from andysdr import lora
from andysdr.config import Settings, data_dir
from andysdr.meshsdr import MeshSdr

FS, CENTRE = 960000, 869350000
rng = np.random.default_rng(3)
fails = []


def check(name, ok, got=""):
    print(("PASS " if ok else "FAIL ") + name, got)
    if not ok:
        fails.append(name)


def wave(payload, sf, bw, cr, freq, preamble, level, hz_off):
    """A LoRa packet as it arrives at the dongle: resampled to 960 kS/s and shifted to its channel."""
    x = lora.modulate(lora.encode_frame(payload, sf, cr, ldro=lora.ldro_needed(sf, bw)), sf, preamble=preamble, snr_db=None, rng=rng)
    g = np.gcd(FS, bw)
    y = signal.resample_poly(np.asarray(x, np.complex64), FS // g, bw // g) * level
    return y * np.exp(2j * np.pi * (freq + hz_off - CENTRE) / FS * np.arange(len(y)))


def snr_level(snr, bw):                                # noise power is 1 over the whole 960 kHz
    return np.sqrt(10 ** (snr / 10) * bw / FS)


mc = bytes([0x11, 0x00]) + bytes(range(40))             # a MeshCore-looking packet: header, no path, payload
mt = (0xFFFFFFFF).to_bytes(4, "little") + (0xA1B2C3D4).to_bytes(4, "little") + bytes([1, 2, 3, 4, 0x63, 8, 0, 0]) + bytes(range(30))
total = int(26 * FS)
air = np.zeros(total, np.complex128)
plan = []


def put(at, w):
    i = int(at * FS)
    air[i:i + len(w)] += w


for t, snr, off in ((1.0, 5, 700), (6.0, -4, -900), (17.3, 0, 300)):
    put(t, wave(mc, 8, 62500, 4, 869618000, 16, snr_level(snr, 62500), off))
for t, snr, off in ((2.0, 0, 500), (6.1, -8, -1200), (12.0, -10, 900)):       # the second one overlaps a MeshCore packet in time
    put(t, wave(mt, 11, 250000, 1, 869525000, 16, snr_level(snr, 250000), off))
put(20.0, 30 * np.exp(2j * np.pi * 30000 / FS * np.arange(FS)) * 0.02)         # a steady carrier: must not count as anything
air += (rng.normal(size=total) + 1j * rng.normal(size=total)) * np.sqrt(0.5)

m = MeshSdr(Settings(), lambda k, v: None)
m.watch = True
m.start()
t0 = time.perf_counter()
B = FS // 10
for i in range(0, total - B + 1, B):
    while m.q.qsize() > 50:
        time.sleep(0.01)
    m.feed(air[i:i + B].astype(np.complex64), FS, 869618000 - CENTRE)
while m.q.qsize():
    time.sleep(0.05)
time.sleep(1.0)
took = time.perf_counter() - t0
m.stop()
st = m.stats
print("  ", {k: st[k] for k in ("frames", "meshtastic", "bad_crc", "not_mesh", "weak", "dropped")}, f"{took:.1f} s of work for 26 s of radio")
for p in m.packets:
    print("  ", p["net"], p["snr"], p["cfo"], p["text"][:90])
check("all three MeshCore packets read, once each", sum(p["net"] == "MeshCore" and p["len"] == 42 for p in m.packets) == 3)
check("all three Meshtastic packets read, once each", st["meshtastic"] == 3, st["meshtastic"])
check("the sender is named", all("!a1b2c3d4 to everyone" in p["text"] for p in m.packets if p["type"] == "Meshtastic"))
check("nothing invented from noise or a steady carrier", st["weak"] == 0 and st["bad_crc"] == 0, (st["weak"], st["bad_crc"]))
check("keeps up easily", took < 22, round(took, 1))
f = os.path.join(data_dir(), "lora", time.strftime("lora_%Y-%m-%d.csv"))
rows = open(f, encoding="utf-8-sig").read().splitlines()
check("every packet is in the day's file", len(rows) == 7, len(rows))

# a burst that can be seen but not read is counted, once
m2 = MeshSdr(Settings(), lambda k, v: None)
m2.watch = True
m2.start()
w = wave(mc, 8, 62500, 4, 869618000, 16, snr_level(8, 62500), 0)
w = w[:int(18 * 256 / 62500 * FS)]                       # cut off after the preamble
air2 = (rng.normal(size=12 * FS) + 1j * rng.normal(size=12 * FS)) * np.sqrt(0.5)
air2[2 * FS:2 * FS + len(w)] += w
for i in range(0, len(air2) - B + 1, B):
    m2.feed(air2[i:i + B].astype(np.complex64), FS, 869618000 - CENTRE)
while m2.q.qsize():
    time.sleep(0.05)
time.sleep(1.0)
m2.stop()
check("a cut-off burst is logged once as too weak to read", m2.stats["weak"] == 1, m2.stats["weak"])
# through the discone receiver itself, with a stand-in dongle that plays the same air
import andysdr.rx3 as R
from andysdr.engine import Radio
cfg = Settings()
cfg["device"] = "sim"
cfg["rx3_enabled"] = False
rad = Radio(cfg)
said = []
rad._emit = lambda k, v: said.append((k, v))


class Dongle:
    key, label, gain = "stub", "stub", 30.0

    def __init__(self):
        self.center, self.pos = None, 0

    def set_center(self, f):
        self.center = int(f)

    def set_gain(self, g):
        self.gain = g

    def read(self, n):
        x = air[self.pos:self.pos + n]
        self.pos += n
        return (x * np.exp(2j * np.pi * (CENTRE - self.center) / FS * np.arange(self.pos - n, self.pos - n + len(x)))).astype(np.complex64)


r3 = rad.rx3
r3.m_freq, r3.m_mode, r3.manual = 868000000, "NFM", True
dev = Dongle()
r3.mrx = None
r3._manual_block(dev)
check("before: the usual place for a hand-tuned channel", dev.center - 868000000 == R.MAN_OFFSET, dev.center)
r3.decoder_start("meshsdr")
dev.pos = 0
while dev.pos < total:
    while rad.meshsdr.q.qsize() > 50:
        time.sleep(0.01)
    r3._manual_block(dev)
while rad.meshsdr.q.qsize():
    time.sleep(0.05)
time.sleep(1.0)
check("the discone goes to MeshCore by itself, both networks in view", r3.m_freq == 869618000 and dev.center == CENTRE, (r3.m_freq, dev.center))
st = rad.meshsdr.stats
check("packets of both networks read through the discone", st["frames"] == 3 and st["meshtastic"] == 3, (st["frames"], st["meshtastic"]))
check("the screen is told it is the discone", rad.meshsdr.snapshot()["discone"] is True)
try:
    rad.decoders.active, keep = "meshsdr", rad.decoders.active
    r3.decoder_start("meshsdr")
    check("not on both receivers at once", False)
except ValueError:
    check("not on both receivers at once", True)
rad.decoders.active = keep
# nudging the dial must not drag the listener off its channel (27 Dec: a night spent deaf 37.5 kHz away, saying "Listening")
for nudge in (869580500, 869523500, 869700000):
    before = (rad.meshsdr.stats["frames"], rad.meshsdr.stats["meshtastic"])
    r3.m_freq = nudge
    r3._retune = True
    dev.pos = 0
    while dev.pos < total:
        while rad.meshsdr.q.qsize() > 50:
            time.sleep(0.01)
        r3._manual_block(dev)
    while rad.meshsdr.q.qsize():
        time.sleep(0.05)
    time.sleep(1.0)
    got = (rad.meshsdr.stats["frames"] - before[0], rad.meshsdr.stats["meshtastic"] - before[1])
    check(f"still hears everything with the dial on {nudge / 1e6:.4f}", got == (3, 3) and dev.center == CENTRE, (got, dev.center))
r3.m_freq = 868300000
r3._retune = True
r3._manual_block(dev)
check("tuning away stops it", r3.decoder_active() in (None, "") and not rad.meshsdr.running, r3.decoder_active())
print("FAILED" if fails else "ALL OK", fails or "")
sys.exit(1 if fails else 0)
