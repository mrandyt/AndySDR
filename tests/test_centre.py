"""The Centre button (27 Dec 2026): tuned close to a signal, the tuning moves onto the middle of the nearest one, on every band."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np
from scipy import signal
from andysdr import centre
from andysdr.iqbridge import IqBridge

FS = centre.RATE
T = np.arange(FS) / FS
rng = np.random.default_rng(5)
fails = []


def check(name, ok, got=""):
    print(("PASS " if ok else "FAIL ") + name, got)
    if not ok:
        fails.append(name)


def noise(db=-40):                                        # power in 1 Hz ... scaled so that a signal of power 1 is easy to place
    return (rng.normal(size=FS) + 1j * rng.normal(size=FS)) * np.sqrt(0.5)


def at(x, f):
    return x * np.exp(2j * np.pi * f * T)


def voice(lo=300, hi=3000):
    b = signal.butter(4, [lo, hi], "bandpass", fs=FS, output="sos")
    v = signal.sosfilt(b, rng.normal(size=FS))
    v *= 0.6 + 0.4 * np.sin(2 * np.pi * 3 * T)
    return v / np.abs(v).max()


def fm(audio, dev):
    return np.exp(2j * np.pi * dev * np.cumsum(audio) / FS)


def fsk4(rate, dev):
    sym = rng.choice([-3, -1, 1, 3], int(rate) + 2)
    x = np.repeat(sym, int(FS / rate))[:FS] / 3.0
    b = signal.firwin(101, rate * 0.7, fs=FS)
    return np.exp(2j * np.pi * dev * np.cumsum(signal.lfilter(b, 1, x)) / FS)


def got(x, mode, bw, dc=None):
    r = centre.find(x.astype(np.complex64), mode, bw, dc)
    return None if r is None else r[0]


def near(name, x, mode, bw, want, tol, dc=None):
    g = got(x, mode, bw, dc)
    check(name, g is not None and abs(g - want) <= tol, f"wanted {want:+.0f}, got {g if g is None else round(g, 1)}")


am = lambda: 1 + 0.7 * voice()
for off in (-4200, 850, 5600):
    near("AM carrier", 0.3 * at(am(), off) + noise(), "AM", 9000, off, 10)
near("AM: a whistle in the programme does not win", 0.3 * at(1 + 0.8 * np.sin(2 * np.pi * 1000 * T), 2500) + noise(), "AM", 9000, 2500, 10)
near("AM: nearest station, though the next is 20 dB stronger", 0.3 * at(am(), 900) + 3 * at(am(), 5900) + noise(), "AM", 9000, 900, 10)
near("CW: keyed carrier", 0.2 * at((np.sin(2 * np.pi * 8 * T) > 0) * 1.0, -1310) + noise(), "CW", 500, -1310, 10)
near("USB: onto a steady carrier", 0.2 * at(np.ones(FS), 3333) + noise(), "USB", 3000, 3333, 8)
an = signal.hilbert(voice())
check("USB speech has no carrier: nothing moves", got(0.5 * an + noise(), "USB", 3000) is None)
for off in (-9000, 3100, 12000):
    near("NFM voice", 0.25 * at(fm(voice(), 2500), off) + noise(), "NFM", 12000, off, 400)
near("NFM: silent carrier", 0.2 * at(np.ones(FS), 6100) + noise(), "NFM", 12000, 6100, 60)
near("NFM: nearest channel, though the next is 20 dB stronger", 0.3 * at(fm(voice(), 2500), -2000) + 3 * at(fm(voice(), 2500), 10500) + noise(), "NFM", 12000, -2000, 400)
burst = ((T % 0.06) < 0.03) * 1.0
near("DMR handset (half the time off)", 0.4 * at(fsk4(4800, 1944) * burst, 5200) + noise(), "DIG", 12500, 5200, 300)
bp = np.repeat(rng.choice([-1, 1], 1201), FS // 1200)[:FS].astype(float)
near("STD-C, 11 dB up, 25 kHz mode", 0.12 * at(bp, -7300) + noise(), "DIG25", 25000, -7300, 150)
near("the receiver's own centre spike is not a signal", at(np.ones(FS) * 2, -4000) + 0.3 * at(fm(voice(), 2500), 9000) + noise(), "NFM", 12000, 9000, 400, dc=-4000)
quiet = 0
for m, bw in (("AM", 9000), ("CW", 500), ("USB", 3000), ("NFM", 12000), ("DIG", 12500), ("DIG25", 25000)):
    quiet += sum(got(noise(), m, bw) is not None for _ in range(15))
check("plain noise never moves the tuning (90 tries)", quiet == 0, quiet)

n, fs, c = 4096, 6000000, 99.0e6                          # broadcast FM from the wide spectrum
f = c + (np.arange(n) - n / 2) * fs / n
for st in (98.6e6, 99.9e6):
    db = -90 + rng.normal(0, 0.6, n) + 35 * np.exp(-((f - st) / 90000) ** 4)
    r = centre.find_wfm(db, c, fs, st + 70000)
    check("broadcast FM lands on the station", r is not None and st + 70000 + r[0] == st, r)

# a quiet stream (the RSP2 at 6 MS/s) reaches the decoder at the right level and with no false carrier in the middle
b = IqBridge(out_rate=240000, agc_target=20.0)
for _ in range(4):
    x = (rng.normal(size=120000) + 1j * rng.normal(size=120000)).astype(np.complex64) * 2e-3
    u = np.frombuffer(b.convert(x, 2400000), np.uint8).astype(float) - 127.5
check("quiet stream: right level", 12 < u.std() < 17, round(u.std(), 2))
check("quiet stream: no offset", abs(u.mean()) < 0.2, round(u.mean(), 3))

# the whole radio on the simulator: press the button and the tuning moves; press it again and it stays
import tempfile
os.environ["HOME"] = os.environ["APPDATA"] = tempfile.mkdtemp()
from andysdr.config import Settings
from andysdr.engine import Radio
from andysdr import devices
SIM_NFM, SIM_AM, SIM_WFM = 145550000, 118700000, 98500000
devices.SimDevice.SIGNALS = [(SIM_NFM, "nfm_tone", 0.02, 0.0), (SIM_AM, "am_voice", 0.05, 0.0), (SIM_WFM, "wfm", 0.2, 0.0)]
cfg = Settings()
cfg["device"] = "sim"
r = Radio(cfg)
said = []
r.add_listener(lambda k, v: said.append(v.get("text", "")) if k == "event" else None)
r.start()
time.sleep(1.5)
for true, mode, away, tol in ((SIM_NFM, "NFM", 4700, 500), (SIM_AM, "AM", -3300, 20), (SIM_WFM, "WFM", 60000, 1)):
    r.set_frequency(true + away, mode)
    time.sleep(1.0)
    for press in (1, 2):
        k = len(said)
        r.centre_signal()
        t0 = time.time()
        while time.time() - t0 < 6 and not any(x.startswith("Centre") for x in said[k:]):
            time.sleep(0.05)
        time.sleep(0.3)
        check(f"radio: {mode} press {press} lands on {true / 1e6:g} MHz", abs(r.freq - true) <= tol, f"{r.freq - true:+d} Hz | {[x for x in said[k:] if x.startswith('Centre')]}")
r.set_frequency(SIM_NFM + 4700, "NFM")
time.sleep(1.0)
r.centre_signal()
time.sleep(0.4)
r.set_frequency(SIM_NFM + 1000000, "NFM")                 # tuned away by hand while it was listening
time.sleep(2.0)
check("radio: tuning by hand meanwhile wins", r.freq == SIM_NFM + 1000000, r.freq)
r.stop()
print("FAILED:" if fails else "ALL OK", fails or "")
sys.exit(1 if fails else 0)
