"""CAPTURE keeps an unknown signal: the last 10 s from memory + the next 20 s, raw IQ + sound + notes."""
import json, os, sys, tempfile, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import numpy as np
tmp = tempfile.mkdtemp(); os.environ["APPDATA"] = tmp; os.environ["HOME"] = tmp
from andysdr import unknowns as U, rx3 as R, config

fails = []
def check(name, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + name, "" if ok else extra)
    if not ok: fails.append(name)

U.data_dir = lambda: tmp        # the module imported the function by name
FS = R.FS
# a test signal: a carrier 100 kHz off the centre, keyed on and off (so the waterfall has structure)
t = np.arange(R.BLOCK) / FS
def block(i):
    on = (i // 5) % 2 == 0
    x = (0.5 * np.exp(2j * np.pi * 100e3 * (t + i * R.BLOCK / FS)) if on else 0) + 0.02 * (np.random.randn(R.BLOCK) + 1j * np.random.randn(R.BLOCK))
    return x.astype(np.complex64)
def out_for(x):
    return {"audio": np.sin(2 * np.pi * 1000 * np.arange(4800) / 48000).astype(np.float32) * 0.3}

class Radio:
    def __init__(self): self.ev = []
    def _emit(self, k, p): self.ev.append((k, p))

r = R.Rx3.__new__(R.Rx3)
r.radio = Radio(); r.manual = True; r.mrx = object(); r.center = 165_300_000; r.m_freq = 165_050_000; r.m_mode = "NFM"
r.level = -40.0; r.m_level = -35.0; r.m_gain = 33; r.signal = {"label": "FM voice", "decoder": None, "snr": 12.0, "bw": 11000}
r.decoders = None; r._log = lambda s: None; r._push = lambda: None
r.m_bw = 12500; r._bw_now = lambda: 12500
try:
    r.capture_unknown(); check("nothing to capture before any block", False)
except ValueError as e:
    check("capture before any signal is refused politely", "Tune the discone" in str(e))
for i in range(130):                                    # 13 s of blocks: ring keeps only the last 10 s
    x = block(i); r._cap_feed(x, out_for(x))
ring = r._pre
check("the pre-roll keeps about 10 s", 9.5 <= ring.dur <= 10.5, ring.dur)
r.capture_unknown()
check("capturing is shown in the status", r._cap is not None and r._cap.left > 19.9)
for i in range(130, 130 + 205):
    x = block(i); r._cap_feed(x, out_for(x))
check("the capture ended by itself after 20 s", r._cap is None)
for _ in range(100):
    if any(k == "unknown_added" for k, _p in r.radio.ev): break
    time.sleep(0.1)
check("the finished capture was announced", any(k == "unknown_added" for k, _p in r.radio.ev))
lst = U.listing()
check("it is in the list", len(lst) == 1 and abs(lst[0]["freq_hz"] - 165_050_000) == 0, lst)
d = os.path.join(U.root(), lst[0]["id"])
iqsz = os.path.getsize(os.path.join(d, "iq.cu8"))
want = int((10 + 20) * FS * 2)
check("the IQ file holds ~30 s (cu8)", abs(iqsz - want) < R.BLOCK * 2 * 6, (iqsz, want))
import wave
w = wave.open(os.path.join(d, "audio.wav")); secs = w.getnframes() / w.getframerate()
check("the sound file holds ~30 s", 29 <= secs <= 31.5, secs)
info = json.load(open(os.path.join(d, "info.json")))
check("info has centre, rate, mode, Auto ID guess", info["centre_hz"] == 165_300_000 and info["fs"] == FS and info["mode"] == "NFM" and info["auto"]["label"] == "FM voice", info)
check("the picture is there (spectrum + waterfall)", len(info["spec"]) == 256 and info["wf_rows"] == 64 and info["wf_cols"] == 256)
# the carrier at +100 kHz must show up in the right column: column = 128 + 100e3/FS*256
col = int(128 + 100e3 / FS * 256)
spec = np.array(info["spec"])
check("the keyed carrier sits where it should in the spectrum", abs(int(np.argmax(spec)) - col) <= 2, (int(np.argmax(spec)), col))
# IQ is readable back
raw = np.fromfile(os.path.join(d, "iq.cu8"), np.uint8)[:2 * R.BLOCK]
iq = ((raw[0::2] - 127.4) + 1j * (raw[1::2] - 127.4)) / 128
m = float(np.mean(np.abs(iq)))
check("the IQ reads back as the signal (carrier on ~0.5, off ~0.03)", abs(m - 0.5) < 0.06 or abs(m - 0.03) < 0.03, m)
big = np.fromfile(os.path.join(d, "iq.cu8"), np.uint8)
whole = ((big[0::2].astype(np.float32) - 127.4) + 1j * (big[1::2].astype(np.float32) - 127.4)) / 128
levels = np.abs(whole[: (len(whole) // R.BLOCK) * R.BLOCK]).reshape(-1, R.BLOCK).mean(axis=1)
check("both the on and off periods are in the file", (levels > 0.3).any() and (levels < 0.1).any())
# rename / note / delete
U.edit(lst[0]["id"], name="Mystery A", note="heard at the back of the garden")
check("name and note are saved", U.listing()[0]["name"] == "Mystery A" and "garden" in U.listing()[0]["note"])
# a retune ends a capture early
for i in range(20):
    x = block(i); r._cap_feed(x, out_for(x))
r.capture_unknown(); r.center += 250000
x = block(0); r._cap_feed(x, out_for(x))
check("a retune stops a capture (the file would change centre)", r._cap is None)
time.sleep(1.5)
check("... and says why", any(e.get("truncated") for e in U.listing()), U.listing())
for e in U.listing(): U.delete(e["id"])
check("delete removes the folder", U.listing() == [])
try:
    U.delete("../../etc"); check("a bad id is refused", False)
except ValueError:
    check("a bad id is refused", True)
print("ALL PASS" if not fails else "FAILED: " + "; ".join(fails)); sys.exit(1 if fails else 0)
