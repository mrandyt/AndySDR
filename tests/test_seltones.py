"""DTMF, five-tone selcall and DCS from synthetic FM audio / discriminator, with noise."""
import os
import sys
import numpy as np
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from andysdr.seltones import SignallingTones, DTMF_LOW, DTMF_HIGH, DTMF_KEYS, SELCALL  # noqa: E402
from andysdr import tones  # noqa: E402

fails = []
rng = np.random.default_rng(1)


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)


FS = 48000


def tone(fs, secs, amp=0.3):
    t = np.arange(int(secs * FS)) / FS
    return sum(amp * np.sin(2 * np.pi * f * t) for f in fs)


def gap(secs):
    return np.zeros(int(secs * FS))


def run(audio):
    st, hits = SignallingTones(), []
    audio = audio + rng.normal(0, 0.02, len(audio))
    for i in range(0, len(audio), 2400):
        hits += st.feed(audio[i:i + 2400])
    return hits


def dtmf(seq):
    parts = []
    for k in seq:
        r = next(i for i, row in enumerate(DTMF_KEYS) if k in row)
        parts += [tone((DTMF_LOW[r], DTMF_HIGH[DTMF_KEYS[r].index(k)]), 0.08), gap(0.06)]
    return np.concatenate(parts + [gap(2.0)])


h = run(dtmf("1234#"))
check("DTMF 1234#", [x["text"] for x in h if x["type"] == "DTMF"] == ["1234#"])
h = run(dtmf("7*0D"))
check("DTMF 7*0D", [x["text"] for x in h if x["type"] == "DTMF"] == ["7*0D"])
h = run(np.concatenate([dtmf("55"), dtmf("9")]))
check("DTMF repeated key, then a new sequence", [x["text"] for x in h if x["type"] == "DTMF"] == ["55", "9"])
h = run(tone((1000,), 3.0))
check("a plain 1 kHz tone is not DTMF or selcall", h == [])


def selcall(std, digits, dur):
    tab, parts, prev = SELCALL[std], [], None
    for d in digits:
        k = "E" if d == prev else d
        parts.append(tone((tab[k],), dur))
        prev = d
    return np.concatenate([gap(0.3)] + parts + [gap(0.5)])


h = run(selcall("ZVEI-1", "12334", 0.070))
check("ZVEI-1 12334 (repeat tone)", [(x["type"], x["text"]) for x in h] == [("Selcall ZVEI-1", "12334")])
h = run(selcall("CCIR", "50721", 0.100))
check("CCIR 50721", [(x["type"], x["text"]) for x in h] == [("Selcall CCIR", "50721")])

# DCS: low-passed NRZ at 134.4 bit/s on the discriminator, under some voice-band noise
check("DCS codeword 023 has the fixed 100 bits", (tones.dcs_word("023") >> 9) & 7 == 4)
for code in ("023", "411", "754"):
    tf = tones.ToneFinder()
    n = 48000 * 3
    nrz = np.repeat(tones.dcs_wave(code, n // 48, offset=7.3), 48)[:n] * 0.15
    x = nrz + rng.normal(0, 0.05, n) + 0.2 * np.sin(2 * np.pi * 900 * np.arange(n) / 48000)
    got = None
    for i in range(0, n, 4800):
        got = tf.feed(x[i:i + 4800]) or got
    check(f"DCS {code} found as {code}N (got {tf.dcs})", tf.dcs == code + "N" and tf.tone is None)
tf = tones.ToneFinder()
n = 48000 * 3
x = -np.repeat(tones.dcs_wave("023", n // 48), 48)[:n] * 0.15 + rng.normal(0, 0.05, n)
for i in range(0, n, 4800):
    tf.feed(x[i:i + 4800])
check(f"inverted 023 reads as its twin 047N (got {tf.dcs})", tf.dcs == "047N")
tf = tones.ToneFinder()
x = 0.1 * np.sin(2 * np.pi * 94.8 * np.arange(n) / 48000) + rng.normal(0, 0.05, n)
for i in range(0, n, 4800):
    tf.feed(x[i:i + 4800])
check("CTCSS 94.8 still found, no DCS", tf.tone == 94.8 and tf.dcs is None)
tf = tones.ToneFinder()
x = rng.normal(0, 0.1, n)
for i in range(0, n, 4800):
    tf.feed(x[i:i + 4800])
check("noise: neither", tf.tone is None and tf.dcs is None)
print("FAILED: " + ", ".join(fails) if fails else "ALL PASS")
sys.exit(1 if fails else 0)
