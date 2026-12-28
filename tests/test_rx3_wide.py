"""Wide view on the discone (28 Dec): 2.4 MHz of the band on screen when tuning by hand, with the sound and the streams
the decoders get unchanged; MeshCore, searches and the other jobs keep the 960 kS/s they were built on."""
import os, struct, sys, tempfile, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import numpy as np
from andysdr import rx3 as R, unknowns as U

fails = []
def check(name, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + name, "" if ok else extra)
    if not ok: fails.append(name)

SIG, FAR = 145_500_000, 146_500_000          # the channel listened to, and a carrier 1 MHz above it
class Dev:
    """A dongle with an FM signal on SIG and a carrier on FAR; anything outside the stream is filtered off."""
    def __init__(self): self.sample_rate = R.FS; self.center = 0; self.n = 0; self.rates = []; self.rng = np.random.default_rng(1)
    def set_sample_rate(self, r): self.sample_rate = r; self.rates.append(r)
    def set_center(self, f): self.center = int(f)
    def set_gain(self, g): pass
    def read(self, n):
        t = (np.arange(n) + self.n) / self.sample_rate; self.n += n
        x = 0.003 * (self.rng.standard_normal(n) + 1j * self.rng.standard_normal(n))
        for f, m in ((SIG, 1.5), (FAR, 0.0)):
            o = f - self.center
            if abs(o) < self.sample_rate * 0.48:
                x = x + 0.2 * np.exp(2j * np.pi * o * t + 1j * m * np.sin(2 * np.pi * 1000 * t))
        return x.astype(np.complex64)

class S(dict):
    def save(self): pass
class Radio:
    def __init__(self): self.s = S(); self.out = []
    def _emit(self, k, p): self.out.append((k, p))
class Decs:
    active = None; dsd_floor = None
    def __init__(self): self.fed = []; self.iq = []
    def feed(self, out): self.fed.append(out)
    def feed_iq(self, x, fs, off): self.iq.append((fs, off))

def make():
    r = R.Rx3(Radio()); r.manual, r.m_freq, r.m_mode, r.want_audio, r.m_sq = True, SIG, "NFM", True, -119
    r.dev = Dev(); r.wspec = R.Spectrum(2048); r.dspec = R.DisplaySpectrum(); r._auto_feed = lambda *a, **k: None
    r._begin("manual"); return r
def run(r, n=30):
    r.radio.out.clear()
    for _ in range(n): r._manual_block(r.dev)
    return [p for k, p in r.radio.out if k == "spectrum3"], b"".join(p for k, p in r.radio.out if k == "audio3")
def tone(pcm):
    a = np.frombuffer(pcm, "<i2").astype(float)[9600:]; f = np.abs(np.fft.rfft(a * np.hanning(len(a))))
    pk = int(np.argmax(f)); w = f[max(0, pk - 20):pk + 21]
    return pk * 48000 / len(a), 10 * np.log10((w ** 2).sum() / max(1e-9, (f ** 2).sum() - (w ** 2).sum())), a.std()
def level_at(sp, f):
    d = np.frombuffer(sp["data"], np.uint8).astype(int); n = len(d)
    i = int(round((f - (sp["center"] - sp["fs"] / 2)) / (sp["fs"] / n)))
    return (d[max(0, i - 4):i + 5].max() if 4 < i < n - 4 else None), float(np.median(d))

r = make(); nsp, npcm = run(r)
check("narrow (the default) is unchanged: 960 kS/s", r.dev.sample_rate == 960000 and nsp[-1]["fs"] == 960000)
check("narrow: the carrier 1 MHz away is not on screen", level_at(nsp[-1], FAR)[0] is None)
r.configure(wide=True)
check("ticking Wide is saved and does not restart the dongle", r.s["rx3_wide"] is True and r.dev is not None and r.status()["wide"] is True)
wsp, wpcm = run(r)
check("wide: 2.4 MS/s", r.dev.sample_rate == 2400000 and wsp[-1]["fs"] == 2400000, (r.dev.sample_rate, wsp[-1]["fs"]))
for f, nm in ((SIG, "the channel"), (FAR, "the carrier 1 MHz away")):
    lv, fl = level_at(wsp[-1], f)
    check(f"wide: {nm} is on screen in the right place", lv is not None and lv > fl + 50, (lv, fl))
check("wide: still about 20 waterfall rows a second", 0.9 < len(wsp) / len(nsp) < 1.1, (len(nsp), len(wsp)))
(nf, ns, nl), (wf, ws, wl) = tone(npcm), tone(wpcm)
check("the sound is the same at both widths", abs(nf - 1000) < 5 and abs(wf - 1000) < 5 and ws > ns - 1.5 and abs(20 * np.log10(wl / nl)) < 0.5, ((nf, ns, nl), (wf, ws, wl)))
check("the same amount of sound per second (no gaps, no speed change)", abs(len(wpcm) / len(npcm) - 1) < 0.02, (len(npcm), len(wpcm)))

d = r.decoders = Decs(); d.active = "dsd"; run(r, 5)
check("a decoder on the channel gets the usual 48 k / 240 k streams", len(d.fed[-1]["iq48"]) == 4800 and len(d.fed[-1]["iq240"]) == 24000, (len(d.fed[-1]["iq48"]), len(d.fed[-1]["iq240"])))

offs, r2 = [], make(); r2.s["rx3_wide"] = True; run(r2, 4); last, ret = None, 0
for i in range(400):
    r2.m_freq += 12500; r2._man_apply_tune(r2.dev); offs.append(r2.m_freq - r2.dev.center)
    ret += r2.dev.center != last; last = r2.dev.center
check("scrolling uses the whole wide picture and stays off the DC spike", max(offs) >= 850000 and min(offs) <= -850000 and all(R.MAN_KEEP_MIN <= abs(o) <= 1.0e6 for o in offs), (min(offs), max(offs), min(map(abs, offs))))
check("... with few retunes", ret <= 8, ret)

# MeshCore: its decoder keeps the narrow stream, and Wide comes back when it stops
class Mesh:
    def cfg(self): return {"freq": 869618000}
r.radio.meshsdr = Mesh(); d.active = "meshsdr"; d.stop = lambda: setattr(d, "active", None); r.m_freq = 869618000; r._retune = True; run(r, 5)
check("MeshCore gets 960 kS/s with its usual offset, Wide or not", d.active == "meshsdr" and d.iq and all(x == (960000, R.LORA_OFFSET) for x in d.iq[-2:]), d.iq[-2:])
d.active = None; r.m_freq = SIG; r._retune = True; run(r, 5)
check("... and Wide is back afterwards", r.dev.sample_rate == 2400000)
r._auto_hold = time.time(); r.s["rx3_job"] = "scan"; r._scan_hold_check = lambda out: None; run(r, 3)
check("a search's short stop stays narrow", r.dev.sample_rate == 960000)
r._auto_hold = 0.0; r.s["rx3_job"] = "adsb"; r._begin("vdl2")
check("another job goes back to 960 kS/s", r.dev.sample_rate == 960000 and r.fs == 960000)

# Capture: the file says which rate it is, and the picture has both signals in it
U.root = lambda _d=tempfile.mkdtemp(): _d
r = make(); r.s["rx3_wide"] = True; run(r, 20); r.capture_unknown(); cap = r._cap; run(r, 20); r._cap = None; cap.close()
n = os.path.getsize(os.path.join(cap.dir, "iq.cu8")) / 2
check("a wide capture is labelled 2.4 MS/s and is the right length", cap.meta["fs"] == 2400000 and abs(n / 2.4e6 - cap.meta["pre_s"] - cap.meta["post_s"]) < 0.11, (cap.meta["fs"], n / 2.4e6, cap.meta["pre_s"], cap.meta["post_s"]))
sp = np.array(U.picture(os.path.join(cap.dir, "iq.cu8"))["spec"]); at = lambda f: int((f - (cap.centre - 1.2e6)) / 2.4e6 * len(sp))
check("its picture shows both signals", all(sp[max(0, at(f) - 1):at(f) + 2].max() > np.median(sp) + 15 for f in (SIG, FAR)))
r.configure(wide=False); run(r, 5)
check("unticking goes back to the narrow view", r.dev.sample_rate == 960000)

print("ALL PASS" if not fails else "FAILED: " + "; ".join(fails))
sys.exit(1 if fails else 0)
