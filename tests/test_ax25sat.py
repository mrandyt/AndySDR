"""CANVAS packets (9600 baud G3RUH AX.25): real satellites, weak signals, drift, noise, the kept list, and the pass on the discone.

tests/g3ruh_real.npz: pieces of KOYO's and TIGRISAT's transmissions from Daniel Estevez EA4GPZ's satellite-recordings (public domain)."""
import csv
import os
import sys
import tempfile
import time

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from andysdr import ax25sat as A                           # noqa: E402

bad = 0
rng = np.random.default_rng(4)


def check(name, ok, extra=""):
    global bad
    print("PASS" if ok else "FAIL", name, extra)
    bad += not ok


def call(c, last=0, ssid=0):
    return bytes(ord(x) << 1 for x in c.ljust(6)) + bytes([0x60 | ssid << 1 | last])


def packet(n=200, kind=1, count=5, t=None, text=b""):
    body = (0x0800 | kind).to_bytes(2, "big") + (0xC000 | count).to_bytes(2, "big") + (n - 7).to_bytes(2, "big")
    body += int((t or time.time()) - A.J2000).to_bytes(4, "big") + text
    return call("GND") + call("CANVAS", 1) + b"\x03\xf0" + body + rng.integers(128, 256, n - len(body), dtype=np.uint8).tobytes()


def air(ebn0, *sent, h=0.5, off=0.0, drift=0.0, secs=1.5, start=0.3):
    s = np.concatenate([A.modulate(A.scramble(A.packet_bits(p)), h) for p in sent])
    x = np.zeros(int(secs * A.FS), complex)
    x[int(start * A.FS):int(start * A.FS) + len(s)] = s
    t = np.arange(len(x)) / A.FS
    x *= np.exp(2j * np.pi * (off * t + drift * t * t / 2))
    g = np.sqrt(A.SPS / 10 ** (ebn0 / 10) / 2)
    return (x + g * (rng.normal(size=len(x)) + 1j * rng.normal(size=len(x)))).astype(np.complex64)


# --- real satellites
R = np.load(os.path.join(os.path.dirname(os.path.abspath(__file__)), "g3ruh_real.npz"))
for name, dev, n, who, size in (("koyo", 2400, 1, "KOYO-P", 263), ("tigrisat", 2800, 3, "HNATIG", 168)):
    s = np.exp(2j * np.pi * np.cumsum(R[name].astype(float) / 50 * dev) / A.FS)
    x = np.zeros(len(s) + 30000, complex)
    x[15000:15000 + len(s)] = s
    x *= np.exp(2j * np.pi * 1700 * np.arange(len(x)) / A.FS)
    g = np.sqrt(A.SPS / 10 ** (10 / 10) / 2)
    got = A.frames((x + g * (rng.normal(size=len(x)) + 1j * rng.normal(size=len(x)))).astype(np.complex64))
    heads = {A.header(p)[0] for p, _f, _t in got}
    check(f"real signal: {name} in noise (10 dB)", len({p for p, _f, _t in got}) == n and size in [len(p) for p, _f, _t in got], f"{len(got)} packets from {heads}")

# --- made-up signals
p = packet()
for h, need in ((0.5, 9), (0.75, 8), (1.0, 11)):
    ok = sum(any(q == p for q, _f, _t in A.frames(air(need, p, h=h, off=rng.uniform(-1500, 1500)))) for _ in range(8))
    check(f"swing {h * 4800:.0f} Hz at {need} dB", ok >= 7, f"{ok}/8")
for off in (-9500, 9500):
    check(f"{off} Hz off the frequency", any(q == p for q, _f, _t in A.frames(air(12, p, off=off))))
check("moving 200 Hz a second", any(q == p for q, _f, _t in A.frames(air(11, p, drift=200))))
a, b = packet(230, count=1), packet(900, count=2)
got = A.frames(air(12, a, b, secs=2.0))
check("two in one transmission, one of 900 bytes", [q for q, _f, _t in got] == [a, b], str([round(t, 2) for _q, _f, t in got]))
n = 0
for _ in range(20):
    n += len(A.frames((rng.normal(size=144000) + 1j * rng.normal(size=144000)).astype(np.complex64)))
check("a minute of noise gives nothing", n == 0)
t = time.time()
x = 3 * np.exp(2j * np.pi * 3000 * np.arange(144000) / A.FS) + rng.normal(size=144000) + 1j * rng.normal(size=144000)
check("a steady carrier gives nothing, and quickly", not A.frames(x.astype(np.complex64)) and time.time() - t < 4, f"{time.time() - t:.1f} s")

# --- what it says
now = time.time()
d = A.parse(packet(120, kind=7, count=99, t=now, text=b"HELLO FROM ORBIT"), now)
check("addresses, type, counter, clock, text", (d["from"], d["to"], d["type"], d["count"], d["part"], d["text"][-16:]) == ("CANVAS", "GND", 7, 99, "whole", "HELLO FROM ORBIT") and abs(d["clock"] - now) < 1.5, str({k: v for k, v in d.items() if k != "hex"}))
d = A.parse(call("CQ") + call("KD8CJT", 1) + b"\x03\xf0" + b"\xff\x01plain", now)
check("a packet of another kind is shown as it is", d["type"] is None and d["clock"] is None and d["from"] == "KD8CJT")
check("rubbish is refused", A.parse(bytes(60)) is None and A.parse(b"\x01") is None)

# --- kept
with tempfile.TemporaryDirectory() as tmp:
    seen = []
    lg = A.PacketLog(tmp, lambda k, v: seen.append(k))
    for i in range(70):
        lg.add(packet(60 + i, kind=i % 3, count=i, text=b"=cmd|x" if i == 5 else b""), 0, now + i * 10, "rx3", 6.0)
    check("the same packet twice counts once", lg.add(packet(200, count=1, t=now), 0, now) is not None and lg.total == 71)
    q = packet(90)
    lg.add(q, 0, now + 900)
    check("  (within 3 s)", lg.add(q, 0, now + 901) is None and lg.add(q, 0, now + 990) is not None)
    lg.save()
    rows = list(csv.reader(open(os.path.join(tmp, "space", "canvas_packets.csv"), encoding="utf-8-sig")))
    check("spreadsheet: every packet, whole", len(rows) == 74 and len(rows[1][-1]) == 120 and rows[1][1] == "CANVAS", f"{len(rows)} lines")
    lg2 = A.PacketLog(tmp)
    check("comes back after a restart", lg2.total == 73 and len(lg2.recent) == 60 and len(lg2.status()["types"]) == 3 and "packets" in seen)

# --- what a CANVAS status packet says: the first four received (29 Dec 2026, 06:16 UTC), 2 minutes after it came out of the Earth's shadow
import math                                                                    # noqa: E402
from andysdr import canvas                                                     # noqa: E402
real = [bytes.fromhex(x) for x in open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "canvas_real.txt")).read().split()]
R, S, secs_ = [canvas.readings(x) for x in real], [canvas.summary(x) for x in real], [int.from_bytes(x[6:10], "big") for x in real]
check("canvas: supply lines", all(abs(r["v_3v3"] - 3.3) < .05 and abs(r["v_12v"] - 12) < .1 and abs(r["v_att"] - 12) < .1 for r in R))
check("canvas: attitude and Sun direction have length 1", all(abs(math.hypot(r["q1"], r["q2"], r["q3"], r["q4"]) - 1) < 1e-3 and abs(math.hypot(r["s1"], r["s2"], r["s3"]) - 1) < 1e-3 for r in R))
check("canvas: angle off the Sun fits the Sun direction", all(abs(math.degrees(math.acos(r["s2"])) - r["off_sun"]) < .1 for r in R[1:]))
turned = [math.degrees(2 * math.acos(min(1, abs(sum(a[k] * b[k] for k in ("q1", "q2", "q3", "q4")))))) / (tb - ta) for a, b, ta, tb in zip(R, R[1:], secs_, secs_[1:])]
check("canvas: spin fits the change of attitude", abs(turned[0] - S[0]["spin"]) < .05 and abs(turned[2] - S[3]["spin"]) < .05, str([round(x, 2) for x in turned]))
check("canvas: clock counts with its computer's running time", all(abs(round(r["uptime"] * 86400) % 16384 - (int.from_bytes(x[2:4], "big") & 0x3FFF)) <= 9 for r, x in zip(R, real)))
check("canvas: the Sun comes into view", [s["off_sun"] for s in S] == [None, 35.0, 35.0, 20.0] and [s["charging"] for s in S] == [False, True, True, True] and not any(s["shadow"] or s["instrument"] for s in S))
check("canvas: a value for every label", all(len(s["all"]) == len(canvas.LABELS) for s in S), str(len(canvas.LABELS)))
check("canvas: other packets are left alone", canvas.summary(real[0][:-1]) is None and canvas.summary(b"\x08\x21" + real[0][2:]) is None and canvas.readings(b"") is None)
with tempfile.TemporaryDirectory() as td:
    k = A.PacketLog(td)
    for x, tt in zip(real, secs_):
        k.add(call("CANVAS") + call("LASP", 1) + b"\x03\xf0" + x, t=tt + 946684800 - 35, snr=8.0, rx="rx3")
    k.add(call("CANVAS") + call("LASP", 1) + b"\x03\xf0" + b"hello there, not a status packet", t=1798525100)
    k.save()
    st_ = k.status()
    check("canvas: shown with the packets, not stored twice", st_["recent"][0]["read"] is None and st_["recent"][1]["read"]["off_sun"] == 20.0 and st_["labels"] == canvas.LABELS and "read" not in k.recent[1] and '"read"' not in open(os.path.join(td, "space", "canvas.json")).read())
    rows_ = list(csv.DictReader(canvas.readings_csv(os.path.join(td, "space", "canvas_packets.csv")).splitlines()))
    check("canvas: readings spreadsheet", len(rows_) == 4 and rows_[3]["Angle off the Sun (°)"] == "20.0" and rows_[0]["Battery charge (%)"] == "95" and len(rows_[0]) == len(canvas.LABELS) + 3)

# --- live, in blocks as the radio delivers them
got, st = [], []
dec = A.PacketDecoder(lambda p, f, t, s: got.append((p, t)), st.append)
sent = [packet(150, count=i) for i in range(4)]
x = np.concatenate([air(12, q, off=600, secs=2.1) for q in sent])
for i in range(0, len(x), 2400):
    dec.process(x[i:i + 2400])
    if i % 48000 == 0:
        time.sleep(0.12)
dec.finish()
check("live: every packet once", [p for p, _t in got] == sent, f"{len(got)} packets, {dec.looks} looks")
check("live: the thread has ended", dec.thread_done(1) and st and st[-1]["good"] == 4)

# --- in the app: a decoder of the discone, a satellite of its own, ISS first
from andysdr import passlog, rx3, satpass, satrx, scheduler                   # noqa: E402
from andysdr.decoders import DECODERS                                          # noqa: E402
c = satpass.SATELLITES["canvas"]
check("wired in", "satpkt" in DECODERS and "satpkt" in rx3.DISCONE_DECODERS and c["action"] in satrx.DISCONE_ACTIONS and scheduler.on_discone("canvas", c) and "satpkt" in passlog.BAND_HALF_HZ and "satpkt" in scheduler.ACTIONS)
print("ALL PASS" if not bad else f"{bad} FAILED")
sys.exit(1 if bad else 0)
