"""Auto-identify must look at WHERE the signal is (22 Dec 2026, Andy: "incorrect decoder?" - a carrier at 2.705 MHz was
named "NXDN 4800 or dPMR", and "it also uses sstv decoder on lower hf" - 3.250 / 3.385 MHz was named "SSTV picture").
Digital voice, pagers and 1200 Bd packet do not exist below 25 MHz; SSTV on HF sits near its calling frequencies."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import numpy as np  # noqa: E402

import autoid_signals as G  # noqa: E402
from andysdr import autodetect as A  # noqa: E402
from andysdr.autodetect import SignalClassifier  # noqa: E402

ok = True


def check(name, cond, extra=""):
    global ok
    print(("PASS " if cond else "FAIL ") + name + ((" - " + str(extra)) if extra and not cond else ""))
    ok = ok and bool(cond)


def dec(r):
    return (r or {}).get("decoder") or ""


# ---- the real DMR burst (165.050 MHz): digital voice on VHF, never on HF
z = np.load(os.path.join(HERE, "data", "dmr_165050_burst_1s.npz"))
iq = ((z["iq"][0::2].astype(np.float32) + 1j * z["iq"][1::2].astype(np.float32)) * float(z["scale"])).astype(np.complex64)
audio = z["audio"].astype(np.float32)
check("control: the DMR burst on 165.05 MHz still starts the digital voice decoder", dec(SignalClassifier().classify(iq, audio, "DIG", 165.05e6)) == "dsd")
for f in (2.705e6, 4.4212e6, 8.5918e6, 15.0371e6, 24.9e6):
    r = SignalClassifier().classify(iq, audio, "NFM", f)
    check(f"the same signal on {f / 1e6:.4f} MHz (HF) starts no decoder", dec(r) == "", r)
check("...and at 25.1 MHz and above it is looked at again", dec(SignalClassifier().classify(iq, audio, "DIG", 25.1e6)) == "dsd")
check("an unknown frequency (0) rules nothing out", dec(SignalClassifier().classify(iq, audio, "DIG", 0)) == "dsd")

# ---- generated NXDN, dPMR and pager signals
rng = np.random.default_rng(5)
for name, gen, vhf in (("NXDN 4800", lambda: G.nxdn48(rng, 30), 460.2e6), ("dPMR", lambda: G.dpmr446(rng, 30), 446.1e6),
                       ("POCSAG", lambda: G.pocsag(rng, 30), 153.35e6)):
    iq2, aud2, mode2, f2, truth = gen()
    r_v = SignalClassifier().classify(iq2, aud2, "NFM", vhf)
    r_h = SignalClassifier().classify(iq2, aud2, "NFM", 2.705e6)
    check(f"control: {name} is found on {vhf / 1e6:.3f} MHz", dec(r_v) in ("dsd", "pager"), r_v)
    check(f"{name}-like signal on 2.705 MHz starts no decoder", dec(r_h) == "", r_h)


# ---- SSTV-like audio: 1200 Hz sync pulse, then a tone sweeping 1500-2300 Hz, a line every 0.1 s
def sstv_audio(n=48000, fs=48000, seed=2):
    r = np.random.default_rng(seed)
    out = np.zeros(n)
    ph = 0.0
    line = int(0.1 * fs)
    for i0 in range(0, n, line):
        seg = np.empty(min(line, n - i0))
        hz = np.full(len(seg), 1200.0)
        pix = np.interp(np.arange(len(seg) - int(0.005 * fs)), np.linspace(0, len(seg), 40), r.uniform(1500, 2300, 40))
        hz[int(0.005 * fs):] = pix
        ph_arr = ph + 2 * np.pi * np.cumsum(hz) / fs
        ph = ph_arr[-1]
        out[i0:i0 + len(seg)] = np.sin(ph_arr)
    return out.astype(np.float32)


t = np.arange(48000) / 48000
carrier = (np.exp(2j * np.pi * 1000 * t) + (rng.normal(size=48000) + 1j * rng.normal(size=48000)) * 0.02).astype(np.complex64)
sa = sstv_audio()
control = SignalClassifier().classify(carrier, sa, "USB", 145.8e6)
check("control: SSTV-like audio on 145.8 MHz is named SSTV", dec(control) == "sstv", control)
for f, want in ((14.230e6, True), (14.236e6, True), (3.735e6, True), (7.171e6, True), (28.68e6, True), (29.6e6, True), (27.7e6, True),
                (3.385e6, False), (3.25e6, False), (2.705e6, False), (4.6081e6, False), (9.0e6, False), (14.1e6, False)):
    r = SignalClassifier().classify(carrier, sa, "USB", f)
    check(f"SSTV-like audio on {f / 1e6:.4f} MHz is {'named SSTV' if want else 'not named SSTV'}", (dec(r) == "sstv") == want, r)

# ---- the guard itself
check("is_hf: 0 (unknown) is not HF", not A.is_hf(0))
check("is_hf: 2.705 MHz is HF, 144 MHz is not", A.is_hf(2.705e6) and not A.is_hf(144e6))
check("sstv_possible: 3.385 MHz no, 3.735 MHz yes, 145.8 MHz yes", not A.sstv_possible(3.385e6) and A.sstv_possible(3.735e6) and A.sstv_possible(145.8e6))

# ---- gating off (what 2.3.34 did) reads the HF signals as digital again: the test signals are realistic
A.HF_TOP = 0
r_old = SignalClassifier().classify(iq, audio, "NFM", 2.705e6)
check("control: without the frequency guard the DMR burst on 2.705 MHz was digital voice (the old mistake)", dec(r_old) == "dsd", r_old)
r_old2 = SignalClassifier().classify(carrier, sa, "USB", 3.385e6)
check("control: without the guard the SSTV-like audio on 3.385 MHz was named SSTV (the old mistake)", dec(r_old2) == "sstv", r_old2)
A.HF_TOP = 25e6

print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
