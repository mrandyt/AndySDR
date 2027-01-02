"""SSTV from a weak satellite: pictures are followed through fades, and found in the recording without their header (2 Jan 2027)."""
import os, sys, tempfile, time
TMP = tempfile.mkdtemp(); os.environ.update(APPDATA=TMP, HOME=TMP)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import numpy as np
from scipy import signal
from andysdr import sstv, sstvrescue as R
fails = 0
def check(n, ok, extra=""):
    global fails; print(("PASS " if ok else "FAIL ") + n, "" if ok else extra, flush=True); fails += 0 if ok else 1
rng = np.random.default_rng(5); FS = sstv.FS; aud = sstv.encode("Robot 36"); want = sstv.test_pattern(320, 240).astype(float); HEAD = 0.91
def sky(snr, starts=(20.0,), total=75.0, dips=(), cut=0.0):
    n = int(total * FS); a = np.zeros(n); on = np.zeros(n)
    for t0 in starts:
        i, c = int(t0 * FS), int(cut * FS); a[i + c:i + len(aud)] = aud[c:]; on[i + c:i + len(aud)] = 1
    amp = np.full(n, 10 ** (snr / 20))
    for s, e, db in dips: amp[int(s * FS):int(e * FS)] *= 10 ** (db / 20)
    nz = (rng.normal(size=n) + 1j * rng.normal(size=n)) / np.sqrt(2) * np.sqrt(FS / 16000)       # snr in 16 kHz
    return (on * amp * np.exp(2j * np.pi * 3000 * np.cumsum(a) / FS) + nz).astype(np.complex64)
def live(iq):
    c = signal.lfilter(signal.firwin(129, 8000, fs=FS), 1, iq); a = np.angle(c[1:] * np.conj(c[:-1])) * FS / (2 * np.pi * 2500) * .35
    d = sstv.SstvDecoder(TMP); out = []; fin = d._finish
    def f(): out.append(d.rows_done); d.state = "idle"
    d._finish, d.save = f, lambda: None
    for k in range(0, len(a), 4800): d.process(np.clip(a[k:k + 4800], -1, 1))
    return out
err = lambda img: float(np.median(np.abs(img.astype(float) - want).mean((1, 2))))

iq = sky(9, dips=((35, 42, -25),)); check("a fade of 7 s: the live decoder follows the picture to its end", live(iq) == [240], live(iq))
r = R.rescue(iq); check("the second look too, at the right place", len(r) == 1 and abs(r[0][0] - 20 - HEAD) < 0.01 and err(r[0][2]) < 30, [(a, b, err(c)) for a, b, c in r])
check("it knows which lines had a signal", 180 <= r[0][1]["lines"] <= 205, r[0][1])
iq = sky(3); check("3 dB: nothing live", live(iq) == [])
r = R.rescue(iq); check("3 dB: the second look has it", len(r) == 1 and abs(r[0][0] - 20 - HEAD) < 0.01 and r[0][1]["lines"] > 230 and err(r[0][2]) < 70, [(a, b, err(c)) for a, b, c in r])
iq = sky(8, cut=12.0); r = R.rescue(iq); check("the first 12 s missing: the rest is found, in the right colours (it may sit higher up)", live(iq) == [] and len(r) == 1 and 155 <= r[0][1]["lines"] <= 180 and abs((r[0][0] - 20 - HEAD) / 0.3 - round((r[0][0] - 20 - HEAD) / 0.3)) < 0.02, [(a, b) for a, b, c in r])
iq = sky(4, starts=(10.0, 166.0), total=230.0); r = R.rescue(iq); check("two pictures in a pass", [round(a) for a, b, c in r] == [11, 167], [(a, b) for a, b, c in r])
check("eight minutes of noise: no picture", R.rescue(sky(-90, total=480.0)) == [])
n = np.arange(60 * FS); check("a steady 1200 Hz tone: no picture", R.rescue((np.exp(2j * np.pi * 3000 * np.cumsum(np.sin(2 * np.pi * 1200 * n / FS)) / FS) + 0.05 * rng.normal(size=len(n))).astype(np.complex64)) == [])

# a bare carrier after the picture (32-bit running sums made a "perfect tone" of its silence, and strong pictures were missed)
iq = sky(12, total=90.0); k = int((20 + len(aud) / FS) * FS); iq[k:k + 20 * FS] += 10 ** (12 / 20); r = R.rescue(iq)
check("a bare carrier after a strong picture does not hide it", len(r) == 1 and abs(r[0][0] - 20 - HEAD) < 0.01 and err(r[0][2]) < 20, [(a, b, err(c)) for a, b, c in r])
z, inc = R.tones(iq); sc = R.tone_score(z, 1200.0, 9.0); check("the tone score stays between 0 and 1", 0 <= sc.min() and sc.max() <= 1.0, (sc.min(), sc.max()))
check("an hour's worth of noise, in pieces: no picture", sum(len(R.rescue(sky(-90, total=480.0))) for _ in range(7)) == 0)

# through a file
t = R.Tape(os.path.join(TMP, "tapes", "sstv_x.wav")); iq = sky(5) * 1e-3
for k in range(0, len(iq), 5000): t.add(iq[k:k + 5000])
t.close(); pics = os.path.join(TMP, "pics"); os.makedirs(pics); T0 = time.mktime((2027, 1, 2, 3, 10, 0, 0, 0, -1))
f = R.second_look(t.path, T0, pics, rest=0); check("saved under its own time", [x[0] for x in f] == ["sstv_20270102_031020_Robot36_clean.png"] and os.path.getsize(os.path.join(pics, f[0][0])) > 10000, f)
open(os.path.join(pics, "sstv_20270102_031022_Robot36.png"), "w").close(); f = R.second_look(t.path, T0, pics, rest=0); check("next to the live one when there is one", f[0][0] == "sstv_20270102_031022_Robot36_clean.png", f)
for i in range(30): open(os.path.join(TMP, "tapes", f"sstv_20270101_{i:06d}_iss.wav"), "w").close()
R.prune(os.path.join(TMP, "tapes")); check("old recordings are removed", len(os.listdir(os.path.join(TMP, "tapes"))) == R.KEEP_TAPES)
print("ALL PASS" if not fails else f"{fails} FAILED"); sys.exit(1 if fails else 0)
