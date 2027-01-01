"""AO-73 (FUNcube-1) telemetry: a real recording of the satellite, a reference frame, weak and drifting signals, a whole orbit, and
who gets the discone (28 Dec 2026)."""
import csv, datetime as dt, os, sys, tempfile, time
TMP = tempfile.mkdtemp(); os.environ.update(APPDATA=TMP, HOME=TMP, XDG_CONFIG_HOME=TMP)
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.join(HERE, ".."))
import numpy as np
from scipy import signal
from andysdr import funcube as F
from andysdr import config as cfgmod

fails = []
def check(name, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + name, "" if ok else extra)
    if not ok: fails.append(name)

# the first 56 bytes of that recording's frame as gr-satellites (its author's own decoder) prints them in its self-test
REF = bytes([137, 0, 0, 0, 0, 0, 0, 0, 0, 31, 204, 0, 206, 2, 209, 0, 0, 7, 8, 9, 9, 0, 0, 5, 1, 1, 0, 64, 19, 47, 200, 242, 92, 143, 52, 35, 243, 186, 11, 93, 98,
             116, 81, 199, 234, 250, 105, 74, 154, 159, 0, 9, 239, 160, 31, 244])
z = np.load(os.path.join(HERE, "ao73_real.npz")); real = (z["iq"][0] + 1j * z["iq"][1]).astype(np.complex64) / 127
got = F.frames(real)
check("the real satellite: one frame, nothing to put right", len(got) == 1 and got[0][1] == 0, [(g[1:]) for g in got])
check("... byte for byte what the reference decoder reads", got and got[0][0][:56] == REF)
d = F.parse(got[0][0]); n = d["now"]
check("... in readings: battery 8.14 V, 9 degrees, 206 mA, in shadow, panels about -9", (d["kind"], d["seq"], n["battery_v"], n["battery_c"], n["system_ma"], n["solar_ma"], n["eclipse"]) == ("WO10", 2543, 8.14, 9, 206, 0, True) and all(-12 < v < -7 for v in n["panel_c"].values()), n)
o = F.orbit_samples(d["type"], d["orbit_part"])
check("... and seven minutes of its orbit, in sunlight then", [i for i, _ in o] == list(range(79, 86)) and all(250 < r["solar_ma"] < 350 and 15 < r["silver_chassis"] < 22 for _, r in o), o[:1])

# ---- error correction
rng = np.random.default_rng(4); fr = [bytes(rng.integers(0, 256, 256, dtype=np.uint8)) for _ in range(3)]
check("encoder and decoder agree", F.decode_symbols(F.encode_symbols(fr[0]) * 2.0 - 1)[0] == fr[0])
w = bytearray(fr[0][:128] + F.rs_encode(fr[0][:128]))
def hurt(k):
    v = bytearray(w)
    for p in rng.choice(160, k, replace=False): v[p] ^= int(rng.integers(1, 256))
    return F.rs_decode(v)
check("16 wrong bytes in a code word are put right, 17 are refused", all(hurt(16) == (fr[0][:128], 16) for _ in range(10)) and all(hurt(17) is None for _ in range(10)))

def air(frames, esn0, f0=0.0, drift=0.0, seed=0, fs=9600, clock=1.0):
    """What a receiver hears: frames as BPSK, off frequency, drifting, in noise."""
    r = np.random.default_rng(seed)
    s = np.concatenate([np.concatenate((np.ones(800, np.uint8), F.encode_symbols(f))) for f in frames] + [np.ones(800, np.uint8)])
    up = np.zeros(len(s) * 8); up[::8] = 1 - 2.0 * (np.cumsum(s) % 2)
    y = np.convolve(up, F._rrc(), "same"); y = np.interp(np.arange(0, len(y) - 1, clock), np.arange(len(y)), y)
    t = np.arange(len(y)) / 9600; y = y * np.exp(2j * np.pi * (f0 * t + drift * t * t / 2) + 1j)
    y = y + np.sqrt(10 ** (-esn0 / 10) / 2) * (r.standard_normal(len(y)) + 1j * r.standard_normal(len(y)))
    return signal.resample_poly(y, fs // 9600, 1) if fs != 9600 else y
ok = sum(sum(b in fr for b, _, _ in F.frames(air(fr[:2], 1.5, rng.uniform(-900, 900), rng.uniform(-45, 45), k))) for k in range(6))
check("weak (1.5 dB), up to 900 Hz off and drifting like a pass overhead: every frame", ok == 12, ok)
check("a sound card clock 0.2 % out", len(F.frames(air(fr[:1], 6, clock=1.002))) == 1)
check("3 kHz off (no Doppler correction)", len(F.frames(air(fr[:1], 6, 3000, 40))) == 1)
bad = [F.frames((rng.standard_normal(96000) + 1j * rng.standard_normal(96000)).astype(np.complex64)) for _ in range(8)]
check("noise never gives a frame", not any(bad))
check("a steady carrier never gives a frame", not F.frames(np.exp(2j * np.pi * 700 * np.arange(96000) / 9600) + 0.1 * rng.standard_normal(96000)))

# ---- a made-up orbit: 104 minutes, packed the way the satellite packs them
def pack(vals):
    v = 0
    for x, b in vals: v = (v << b) | (int(x) & ((1 << b) - 1))
    nb = sum(b for _, b in vals); assert nb % 8 == 0, nb
    return v.to_bytes(nb // 8, "big")
sun = lambda i: 30 <= i < 95
def rec(i):
    t = [20 + 15 * np.sin(i / 16), 18 + 8 * np.sin(i / 16), 22 + 18 * np.sin(i / 16), 20 + 9 * np.sin(i / 16)]
    return pack([((c - a) / 0.024, 12) for a, (_k, c) in zip(t, F.METAL)] + [((10 - c) / m, 10) for m, c in F.PANEL.values()] +
                [(4000 if sun(i) else 0, 16)] * 3 + [(300 if sun(i) else 0, 16), (8200 - (0 if sun(i) else 150), 16), (210, 16)])
orbit = b"".join(rec(i) for i in range(104)) + b"AO73TEST"
def frame(kind, seq, dark=False):
    now = pack([(0 if dark else 4100, 16)] * 3 + [(0 if dark else 310, 16), (8150, 16), (205, 16), (900, 16), (0, 16)] + [(255, 8), (8, 8), (9, 8), (254, 8), (0, 8), (0, 8), (5, 8), (1, 8)] +
               [(4, 10)] * 3 + [((-5.0 - c) / m, 10) for m, c in F.PANEL.values()] + [(820, 10), (143, 10), (826, 10)] + [(160, 8), (181, 8), (214, 8), (39, 8), (69, 8), (28, 8)] +
               [(126, 8), (175, 8), (166, 8), (148, 8), (169, 8), (169, 8), (15, 4)] + [(seq, 24), (0, 12), (127, 7), (int(dark), 1), (0, 4)])
    assert len(now) == 55, len(now)
    k = F.KINDS.index(kind)
    if k < 12: body = orbit[k * 200:k * 200 + 200]
    elif kind.startswith("HR"): body = b"".join(pack([(500 + 10 * s, 10)] * 5 + [(300, 15), (8200, 15)]) for s in range(20))
    else: body = f"Hello from slot {kind[2]} <b>&".encode().ljust(200, b"\0")
    return bytes([0x80 | k]) + now + body
out = []; lg = F.SpaceLog(TMP, lambda k, p: out.append((k, p))); T = 1798700000.0
for i, k in enumerate(F.KINDS):
    if k != "WO5": lg.add(frame(k, 77), 0, T + 5 * i, "rx3", 6.0)          # one frame lost in a fade
st = lg.status()
check("a whole orbit from one sequence, minus the frame that was lost", 92 <= len(st["orbit"]) <= 95, len(st["orbit"]))
check("a record cut in two between frames is put together", all(b - a == 60 for a, b in zip([r[0] for r in st["orbit"]][:33], [r[0] for r in st["orbit"]][1:34])))
want = {i: 20 + 15 * np.sin(i / 16) for i in range(104)}; last = st["orbit"][-1][0]
check("each minute has its own readings, the newest last", all(abs(r[1] - want[103 - (last - r[0]) // 60]) < 0.1 for r in st["orbit"]) and abs(T - last) < 120, (last - T))
check("day and night are told apart", {r[6] for r in st["orbit"]} == {0, 300})
check("below zero reads as below zero", st["last"]["now"]["battery_c"] == -2 and st["last"]["now"]["converter_c"][0] == -1 and abs(st["last"]["now"]["panel_c"]["X+"] + 5) < 0.3, st["last"]["now"])
check("its messages, once each", len(st["messages"]) == 9 and st["messages"][0]["text"].startswith("Hello from slot"))
check("one minute second by second", len(st["detail"]["rows"]) == 60)
tot = lg.total; check("the same frame seen in two looks counts once", lg.add(frame("WO1", 77), 0, T) is None and lg.total == tot)
lg.add(frame("WO5", 78), 0, T + 120 + 20, "rx3"); check("the next sequence fills the hole", len(lg.status()["orbit"]) >= 100, len(lg.status()["orbit"]))
n0 = len(lg.status()["orbit"]); old = {r[0]: r for r in lg.status()["orbit"]}
for k in ("WO3", "WO4"): lg.add(frame(k, 79), 0, T + 35 + 10, "rx3")       # the same readings again, our clock half a minute on
new = lg.status()["orbit"]; check("the same readings sent again land on the same minutes", len(new) == n0 and all(old[r[0]] == r for r in new), (n0, len(new)))
lg.save(); again = F.SpaceLog(TMP); check("all kept over a restart", again.total == lg.total and again.status()["orbit"] == lg.status()["orbit"] and len(again.status()["messages"]) == 9)
rows = list(csv.reader(open(os.path.join(TMP, "space", "ao73_orbit.csv"), encoding="utf-8-sig"))); fr_ = list(csv.reader(open(os.path.join(TMP, "space", "ao73_frames.csv"), encoding="utf-8-sig")))
check("two spreadsheets: a line a minute, no minute twice, and a line a frame", len({r[0] for r in rows}) == len(rows) >= 95 and len(fr_) == lg.total + 1 and len(set(map(len, rows))) == 1 == len(set(map(len, fr_))), (len(rows), len(fr_)))
check("a frame of another satellite is not shown as this one", lg.add(bytes([0xC8]) + bytes(255)) is None)
check("each frame goes to the screen", sum(k == "space" for k, _ in out) == lg.total)

# ---- the live decoder, the way the receivers feed it: 50 ms at a time
dec_got = []; dec = F.FuncubeDecoder(lambda b, fx, t, s: dec_got.append(b)); x = air(fr, 6, 250, -30, 9, fs=48000)
for i in range(0, len(x), 2400): dec.process(x[i:i + 2400]); time.sleep(0.004)
dec.finish(); check("live: every frame, once, the last one too", dec_got == fr, [fr.index(b) if b in fr else "?" for b in dec_got])
check("... and it stops", dec.thread_done(3))

# ---- who gets the discone
from andysdr import satpass, satrx, scheduler
from andysdr.scheduler import Scheduler
class S(dict):
    def save(self): pass
class Disc:
    manual, m_freq, _auto_hold, touched, rec, m_sq, want_audio, dspec, run = True, 144453000, 0.0, 0.0, None, -60.0, False, None, True
    def __init__(self, r): self.radio, self.on = r, {"enabled": True, "device": "D", "gain": 30.0, "job": "adsb", "share": False}
    def cfg(self): return self.on
    def key(self): return "D"
    def stop(self): self.radio.log.append("stop")
    def restart(self): self.radio.log.append("back")
    def _push(self): pass
    def _wf_bytes(self, db): return np.zeros(len(db), np.uint8)
    def _fine(self, x): return {}
class Radio:
    def __init__(self): self.s, self.log, self.events = S(rx3_m_gain=30.0), [], []; self.space = F.SpaceLog(tempfile.mkdtemp()); self.rx3 = Disc(self); self.satrx = None; self.passlog = None; self.issrx = satrx.IssRx3(self)
    def _emit(self, k, v): self.events.append((k, v))
    def begin_job(self, j): self.log.append("main " + j["action"])
    def end_job(self, why=None): pass
    def retune_job(self, f): pass
class Sats:
    def __init__(self): self.up, self.done = [], set()
    def due(self, now, only=None):
        c = [(satpass.SATELLITES[s]["action"] == "sstv", s) for s in self.up if (only is None or only(s, satpass.SATELLITES[s])) and "sat:" + s not in self.done]
        if not c: return None
        s = max(c)[1]; d = satpass.SATELLITES[s]
        return s, {"aos": now, "max_el": 40.0}, "sat:" + s, {"id": "sat:" + s, "name": d["name"] + " pass", "sat": s, "freq": d["freqs"][0], "mode": d["mode"], "action": d["action"], "max_el": 40.0}, now + 600
    def tuned_freq(self, s, t=None): return satpass.SATELLITES[s]["freqs"][0]
    def look(self, s, t): return (30.0, 900.0, 100.0)
    def cfg(self): return {}
    def refresh_tles(self): pass
    def observer(self): return None
    def status(self): return {"sats": []}
    def iss_event_seen(self, now=None, sid="iss"): pass
FSR = satrx.SAMPLE_RATE
class Dongle:
    key, label, index, serial = "D", "Discone dongle", 0, "D"
    def __init__(self, bb): self.bb, self.i, self.gain = bb, 0, 30.0
    def open(self): pass
    def close(self): pass
    def set_sample_rate(self, x): self.sample_rate = x
    def set_center(self, x): self.center = x
    def set_gain(self, g): self.gain = g
    def set_ppm(self, p): pass
    def gain_range(self): return (0.0, 49.6)
    def read(self, k):
        if self.i + k // 25 >= len(self.bb): time.sleep(k / FSR / 4); return 0.01 * (rng.standard_normal(k) + 1j * rng.standard_normal(k)).astype(np.complex64)
        y = np.repeat(self.bb[self.i:self.i + k // 25 + 1], 25)[:k]; m = np.arange(k) + self.i * 25; self.i += k // 25
        return (0.05 * y * np.exp(2j * np.pi * (F.FREQ - self.center) * m / FSR)).astype(np.complex64)
two = [frame("WO1", 500), frame("FM1", 500)]
r = Radio(); sc = Scheduler(r, r.s); r.scheduler = sc; sc.sats = Sats(); sc._emit = lambda: None; sc._rx3_back_after_pass = lambda x, **k: x.restart()
dg = Dongle(air(two, 12, 80, 0, 3, fs=48000)); r.issrx.candidates = lambda force=False: [dg]; r.issrx._gain_alive = lambda d: True
now = dt.datetime.now(); sc.sats.up = ["ao73"]
r.rx3.touched = time.time() - 60; sc.tick(now); check("AO-73 waits while you are tuning the discone", r.log == [], r.log)
r.rx3.touched = time.time() - 3600; r.rx3.on["share"] = True; sc.tick(now); check("... and while it is lent to SDR++", r.log == [])
r.rx3.on["share"] = False; sc.tick(now); check("otherwise it takes it, although a channel was left on", r.log == ["stop"] and sc.running3["action"] == "funcube", r.log)
t0 = time.time()
while r.issrx.decoders.fc_frames < 2 and time.time() - t0 < 40: time.sleep(0.2)
check("the pass through the whole receiver: both frames", r.issrx.decoders.fc_frames == 2 and r.space.total == 2, (r.issrx.decoders.fc_frames, r.space.total))
sh = r.issrx.on_screen(); check("the discone's screen says so", sh["doing"] == "Satellite telemetry" and sh["m_freq"] == F.FREQ and "2 frames" in sh["detail"], sh)
sc.sats.up = ["ao73", "iss"]; sc.tick(now)
check("the ISS comes over: AO-73 makes way at once", sc.running3 and sc.running3["action"] == "sstv" and r.issrx.job["action"] == "sstv" and "back" not in r.log, (r.log, sc.running3))
row = r.issrx.passlog.view(1)[0]; check("the pass report counts the frames", "2 frames of readings" in row["result"], row)
sc.sats.up = ["ao73"]; sc.running3["until"] = now; sc.tick(now + dt.timedelta(seconds=1)); r.rx3.touched = 0; sc.tick(now + dt.timedelta(seconds=2))
check("afterwards AO-73 may carry on, if it is still up", sc.running3 and sc.running3["action"] == "funcube", r.log); r.issrx.end_job()
check("the main radio leaves it alone", not any(x.startswith("main") for x in r.log))
# ---- a pass that gives nothing is kept as it came (29 Dec)
import glob, json, wave
recs = lambda: sorted(glob.glob(os.path.join(cfgmod.data_dir(), "recordings", "ao73_*")))
check("a pass with frames, and one given up after a moment, leave no recording", recs() == [], recs())
noise = lambda n, k: (np.random.default_rng(k).standard_normal(n) + 1j * np.random.default_rng(k + 99).standard_normal(n)).astype(np.complex64) * 3e-4
fd = os.path.join(TMP, "keep"); os.makedirs(fd)
sig = np.tile(air([fr[0]], 6, 200, 0, 7, fs=48000), 7).astype(np.complex64) * 1e-3
w = F.PassRecording(fd)
for i in range(0, len(sig), 2400): w.process(sig[i:i + 2400])
name = w.close(True, looks=[[1.0, 0.1, 5, 0.3]], freq=145938200)
with wave.open(os.path.join(fd, name)) as h: raw = np.frombuffer(h.readframes(h.getnframes()), "<i2").astype(float); rate = h.getframerate()
back = signal.resample_poly((raw[::2] + 1j * raw[1::2])[:48000 * 12], 1, 5)
j = json.load(open(os.path.join(fd, name[:-4] + ".json")))
check("the recording holds the signal: a frame can still be read from it", rate == 48000 and len(raw) == 2 * len(sig) and any(b == fr[0] for b, _, _ in F.frames(back)), (rate, len(raw), len(sig)))
check("... with what is needed to make sense of it", j["rate"] == 48000 and j["looks"] and j["freq"] == 145938200 and abs(j["seconds"] - len(sig) / 48000) < .1, j)
w = F.PassRecording(fd); w.process(sig[:4800]); check("a few seconds are not worth keeping", w.close(True) is None)
for k in range(4):
    for ext in (".wav", ".json"): open(os.path.join(fd, f"ao73_2026010{k + 1}_000000_48k{ext}"), "w").close(); os.utime(os.path.join(fd, f"ao73_2026010{k + 1}_000000_48k{ext}"), (1e9 + k, 1e9 + k))
time.sleep(1.1); w = F.PassRecording(fd); w.process(noise(48000 * 31, 1)); name = w.close(True)
left = sorted(os.listdir(fd)); check("the newest three stay, each with its notes", len(left) == 6 and name in left and "ao73_20260101_000000_48k.wav" not in left, left)
F.PassRecording.FREE, was_free = 10 ** 18, F.PassRecording.FREE
w = F.PassRecording(fd); w.process(noise(4800, 2)); check("no room on the disk: no recording, and the pass goes on", w.close(True) is None and w.path is None); F.PassRecording.FREE = was_free
from andysdr.decoders import DecoderManager
def one_pass(x, key="sat:ao73:1"):
    m = DecoderManager({}, lambda *a: None, tag="rx3"); m.pass_key = key; m.space = None; m.start("funcube", "auto")
    m._fc_frame = m._fc_frame
    for i in range(0, len(x), 9600):
        m.feed({"iq48": x[i:i + 9600], "freq": 0})
        while m.funcube.q.qsize() > 1: time.sleep(.02)
    d = m.funcube; m.stop(); return d
d = one_pass(noise(48000 * 34, 5)); kept = recs()
check("a pass of nothing but noise is kept, with every look of the decoder", len(kept) == 2 and d.good == 0 and len(json.load(open([k for k in kept if k.endswith("json")][0]))["looks"]) >= 6, kept)
check("the log line says how near it came", "looks, strongest 0." in d.summary() and "3.3 dB" in d.summary(), d.summary())
for k in kept: os.remove(k)
d = one_pass(sig); check("a pass with a frame leaves nothing behind", d.good >= 1 and recs() == [], (d.good, recs()))
d = one_pass(noise(48000 * 34, 5), key=None); check("nor does the decoder when it is run by hand", recs() == [], recs())

check("switched off until you tick it", not satpass.SatPlanner(S(), path=os.path.join(TMP, "x.json")).cfg()["ao73"]["enabled"])
from andysdr import rx3 as R
check("SSTV started by hand above 30 MHz uses FM", "self.m_mode = \"NFM\"" in open(R.__file__, encoding="utf-8").read().split('elif dec_id == "sstv" and self.m_freq > 30e6')[1][:80])

print("ALL PASS" if not fails else "FAILED: " + "; ".join(fails)); sys.exit(1 if fails else 0)
