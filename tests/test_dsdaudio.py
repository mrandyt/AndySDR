"""DSD-FME's decoded voice comes back to AndySDR over UDP (so the VOLUME knob and remote listeners work)."""
import os
import socket
import sys
import time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import numpy as np  # noqa: E402
from andysdr.dsdaudio import DsdAudio, decode_packet, PREBUFFER  # noqa: E402

fails = []


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)


t = np.arange(160) / 8000
tone = (np.sin(2 * np.pi * 500 * t) * 12000)
mono16 = tone.astype("<i2").tobytes()                                  # 320 bytes
st16 = np.column_stack([tone, tone * 0]).ravel().astype("<i2").tobytes()  # 640 bytes
monof = tone.astype("<f4").tobytes()                                   # 640 bytes
stf = np.column_stack([tone, tone * 0]).ravel().astype("<f4").tobytes()   # 1280 bytes
for name, pkt in (("16-bit mono", mono16), ("16-bit stereo", st16), ("float mono", monof), ("float stereo", stf)):
    x = decode_packet(pkt)
    check(f"{name}: 160 samples, right level", len(x) == 160 and abs(np.max(np.abs(x)) - 12000 / 32768) < 0.02)
silence16 = np.zeros(320, "<i2").tobytes()
check("16-bit stereo silence decodes as silence", np.max(np.abs(decode_packet(silence16))) == 0)
small16 = (np.random.default_rng(1).normal(0, 40, 320)).astype("<i2").tobytes()     # quiet 16-bit stereo (640 bytes)
check("quiet 16-bit stereo is not mistaken for floats", len(decode_packet(small16)) == 160 and np.max(np.abs(decode_packet(small16))) < 0.02)

d = DsdAudio()
port = d.start()
u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
check("nothing to play yet", d.take(4800) is None)
for _ in range(10):                      # 10 x 20 ms
    u.sendto(mono16, ("127.0.0.1", port))
time.sleep(0.3)
blk = d.take(4800)                       # 100 ms block at 48 kHz
check("voice arrives at 48 kHz in blocks", blk is not None and len(blk) == 4800 and np.max(np.abs(blk)) > 0.2)
d.take(4800)
check("runs dry: silence again", d.take(4800) is None)
d.stop()
print("FAILED: " + ", ".join(fails) if fails else "ALL PASS")
sys.exit(1 if fails else 0)
