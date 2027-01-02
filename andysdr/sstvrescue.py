"""A second look at a satellite pass for SSTV pictures (Robot 36), when the whole pass is on disk.

The live decoder needs the header in front of a picture (0.9 s of tones).  On a weak pass the header is lost in the noise and the
whole picture with it, although most of its 36 seconds can be read.  Afterwards nothing is in a hurry: a Robot 36 picture is 240
lines of exactly 150 ms, each with a 9 ms sync tone of 1200 Hz, and 40 lines laid on top of each other show that tone far below
the noise one line needs.  That gives the timing of every line, also where the signal faded, and with it the picture.
"""
import logging
import os
import time
import wave

import numpy as np
from scipy import ndimage, signal

from . import sstv

log = logging.getLogger("andysdr.sstvrescue")

FS, FSD, DEC = sstv.FS, sstv.FSD, sstv.DEC
LINE_MS, LINES = 150, 240
MS = FSD // 1000                       # samples per ms at the 12 kHz rate
WIN, STEP = 40, 10                     # lines laid on top of each other, and how far the window moves on
Z_MIN = 6.0                            # a window counts from here (pure noise: the best of 150 places reaches about 3-4)
WHOLE_MIN = 9.0                        # and the whole picture from here
CLICK_HZ = 7000.0
CHAN_HZ = 6500.0                       # half the width of the second look's own filter (the live one is 8 kHz)


class Tape:
    """Keeps the pass: the 48 kHz channel signal as 16-bit I/Q in a WAV file."""
    PEAK = 8.0

    def __init__(self, path):
        self.path, self.n, self.scale = path, 0, None
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.w = wave.open(path, "wb")
        self.w.setnchannels(2); self.w.setsampwidth(2); self.w.setframerate(FS)

    def add(self, iq):
        if self.w is None or iq is None or not len(iq):
            return
        if self.scale is None:                                     # FM: only the phase matters, so one scale for the whole pass
            self.scale = 32767.0 / (self.PEAK * 4 * float(np.sqrt(np.mean(np.abs(iq) ** 2)) + 1e-12))
        x = np.empty(2 * len(iq), np.float32)
        x[0::2], x[1::2] = iq.real, iq.imag
        self.w.writeframes(np.clip(x * self.scale, -32767, 32767).astype("<i2").tobytes())
        self.n += len(iq)

    def close(self):
        w, self.w = self.w, None
        if w is not None:
            w.close()


def read_tape(path):
    with wave.open(path, "rb") as w:
        x = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32)
    return x[0::2] + 1j * x[1::2]


def tones(iq, rest=0.0):
    """I/Q -> (z: the sound's 550-2850 Hz as a complex signal round 1700 Hz, inc: its turn from sample to sample), both at 12 kHz.
    In pieces of 20 s, so a whole pass needs little memory, with a short rest in between: receivers are running meanwhile."""
    h, lp = signal.firwin(129, CHAN_HZ, fs=FS), signal.firwin(161, 1150, fs=FS)
    lim, size, pad = 2 * np.pi * CLICK_HZ / FS, 20 * FS, 1000 * DEC * 2
    zs, incs = [], []
    for at in range(0, len(iq) - FS // 10, size):
        a0, a1 = max(0, at - pad), min(len(iq), at + size + pad)
        c = signal.oaconvolve(iq[a0:a1], h, mode="same")
        a = np.angle(c[1:] * np.conj(c[:-1]))
        a = a - signal.oaconvolve(a, np.ones(4801) / 4801, mode="same")         # the tuning error
        a = np.clip(a, -lim, lim)                                                # the clicks of weak FM are limited (cutting them out cost more than it gave)
        z = signal.oaconvolve(a * np.exp(-2j * np.pi * 1700.0 / FS * np.arange(a0, a0 + len(a))), lp, mode="same")
        inc = z[1:] * np.conj(z[:-1])
        k0, k1 = at - a0, min(len(inc), at - a0 + size)
        n = (k1 - k0) // DEC * DEC
        zs.append(z[k0:k0 + n:DEC].astype(np.complex64)); incs.append(inc[k0:k0 + n].reshape(-1, DEC).sum(1).astype(np.complex64))
        if rest:
            time.sleep(rest)
    if not zs:
        return np.zeros(0, np.complex64), np.zeros(0, np.complex64)
    return np.concatenate(zs), np.concatenate(incs)


def tone_score(z, hz, ms):
    """How much of the sound in [i, i + ms) is a tone of `hz`: 0 (none of it) to 1 (all of it)."""
    L = int(round(ms * MS))
    t = np.arange(len(z))
    z = np.asarray(z, np.complex128)                               # running sums over a whole pass: 32 bits are not enough (they gave a
    m = np.concatenate(([0], np.cumsum(z * np.exp(-2j * np.pi * (hz - 1700.0) / FSD * t))))          # score of 1e11 on a silent carrier)
    pw = np.abs(z) ** 2
    p = np.concatenate(([0], np.cumsum(pw)))
    quiet = 1e-3 * float(np.percentile(pw, 90)) * L                # silence is not a tone, however pure its last trace is
    return np.clip(np.abs(m[L:] - m[:-L]) ** 2 / (L * (p[L:] - p[:-L] + quiet) + 1e-30), 0.0, 1.0)


def _windows(s1):
    """[(first line of the window, place of the sync in ms, z-score)] of the 1 ms sync score."""
    n = len(s1) // LINE_MS
    g = s1[: n * LINE_MS].reshape(n, LINE_MS)
    out = []
    for a in range(0, n - WIN + 1, STEP):
        v = g[a:a + WIN].mean(0)
        k = int(np.argmax(v))
        rest = np.delete(v, [(k + d) % LINE_MS for d in range(-9, 10)])
        out.append((a, k, float((v[k] - np.median(rest)) / (1.4826 * np.median(np.abs(rest - np.median(rest))) + 1e-9))))
    return out


def find_pictures(z):
    """Where Robot 36 pictures are: [dict(start, period, first, lines, z)], start and period in 12 kHz samples."""
    s = tone_score(z, 1200.0, 9.0)
    s1 = s[: len(s) // MS * MS].reshape(-1, MS).mean(1)
    wins = _windows(s1)
    found, used = [], set()
    for a, k, zs in sorted(wins, key=lambda w: -w[2]):
        if zs < Z_MIN or a in used:
            continue
        near = [w for w in wins if abs(w[0] - a) < LINES and w[0] not in used and w[2] >= 4.5
                and min(abs(w[1] - k), LINE_MS - abs(w[1] - k)) <= 3]
        if len({w[0] // (WIN // 2) for w in near}) < 2:            # one window alone is not a picture
            continue
        # exact timing: the sync of each window to a fraction of a ms, then a straight line through them
        ks, ps, ws = [], [], []
        ref = a * LINE_MS + k
        for wa, wk, wz in near:
            d = (wk - k + LINE_MS // 2) % LINE_MS - LINE_MS // 2
            i0 = (ref + (wa - a) * LINE_MS + d) * MS
            off = np.arange(-4 * MS, 4 * MS + 1)
            rows = [s[i0 + j * LINE_MS * MS + off] for j in range(WIN) if 0 <= i0 + j * LINE_MS * MS - 4 * MS and i0 + j * LINE_MS * MS + 4 * MS < len(s)]
            if rows:
                v = np.mean(rows, 0)
                ks.append(wa + WIN / 2); ps.append(i0 + off[int(np.argmax(v))] + WIN / 2 * LINE_MS * MS); ws.append(wz)
        per = LINE_MS * MS
        if len(ks) >= 4 and max(ks) - min(ks) >= 40:
            b, c = np.polyfit(ks, ps, 1, w=ws)
            if abs(b - per) > per * 3e-4:                          # a crystal is never that far out: bad readings
                b, c = per, float(np.average(np.array(ps) - per * np.array(ks), weights=ws))
        else:
            b, c = per, float(np.average(np.array(ps) - per * np.array(ks), weights=ws))
        # which line is the first?  240 lines with sync, a header in front of them, and the colour order of the lines
        lines = np.arange(-LINES, len(s) // per + LINES)
        pos = np.round(c + b * lines).astype(int)
        at = lambda arr, p: np.where((p >= 0) & (p < len(arr)), arr[np.clip(p, 0, len(arr) - 1)], np.nan)
        loc = lambda p: np.nanmax([at(s, p + d) for d in (-6, 0, 6)], axis=0)
        with np.errstate(all="ignore"):
            import warnings
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                line_s = np.nan_to_num(loc(pos) - np.nanmedian(s1) - 0.08)
        s15, s23 = tone_score(z, 1500.0, 4.5), tone_score(z, 2300.0, 4.5)
        par = np.nan_to_num(at(s15, pos + 100 * MS) - at(s23, pos + 100 * MS)) * np.where(lines % 2 == 0, 1, -1)
        lead = tone_score(z, 1900.0, 280.0)
        cum = np.concatenate(([0], np.cumsum(line_s)))
        cpar = np.concatenate(([0], np.cumsum(par)))
        best = None
        lo, hi = min(w[0] for w in near), max(w[0] for w in near) + WIN
        for i in range(len(lines) - LINES):
            f0 = lines[i]
            if f0 < lo - LINES or f0 > hi:
                continue
            sgn = 1 if f0 % 2 == 0 else -1
            head = [float(np.nan_to_num(at(lead, np.array([pos[i] - int(x * MS)]))[0])) for x in (910, 600)]
            sc = (cum[i + LINES] - cum[i]) + 1.0 * sgn * (cpar[i + LINES] - cpar[i]) + 12.0 * max(0.0, sum(head) - 0.5)
            if best is None or sc > best[0]:
                best = (sc, f0, i)
        if best is None:
            continue
        _, f0, i = best
        # the last word: these 240 lines at this place against the same 240 at every other place in the line.  Noise never gets
        # there, however long one looks; a real picture does, even a poor one
        base = np.round(c + b * np.arange(f0, f0 + LINES)).astype(int)
        others = np.array([np.nanmean(at(s, base + d * MS)) for d in range(12, LINE_MS - 12, 3)])
        whole = (np.nanmean(at(s, base)) - np.median(others)) / (1.4826 * np.median(np.abs(others - np.median(others))) + 1e-9)
        if whole < WHOLE_MIN:
            continue
        seen = [w for w in near if f0 - WIN // 2 <= w[0] <= f0 + LINES]
        used.update(w[0] for w in wins if f0 - WIN < w[0] < f0 + LINES)
        found.append({"start": float(c + b * f0), "period": float(b), "lines": int(min(LINES, 10 * len(seen) + WIN - STEP)),
                      "z": round(float(whole), 1)})
    return sorted(found, key=lambda p: p["start"])


def _angle_hz(turn):
    return 1700.0 + np.angle(turn) * FS / (2 * np.pi)


def _noise(plane):
    """How noisy each row is (standard deviation): from neighbouring pixels, which differ little in a picture."""
    d = np.abs(np.diff(plane, axis=1)) / np.sqrt(2)
    v = np.median(d, axis=1) * 1.4826
    return np.sqrt(ndimage.uniform_filter1d(v ** 2, 9, mode="nearest"))


def _wiener(y, sd, size=(5, 5)):
    """Smooth where there is only noise, keep what stands out from it."""
    m = ndimage.uniform_filter(y, size)
    v = ndimage.uniform_filter(y * y, size) - m * m
    n2 = (sd ** 2)[:, None]
    return m + np.clip(1.0 - n2 / np.maximum(v, 1e-3), 0.0, 1.0) * (y - m)


def draw(inc, start, period, clear=None):
    """The picture (240 x 320 x 3) at that timing.  Brightness and colour are cleaned separately, each by as much as its own noise
    asks for: the eye hardly sees a soft colour, and the colour lines are the noisiest part (they last half as long)."""
    Y, C = np.zeros((LINES, 320)), np.full((LINES, 320), 128.0)
    e = np.arange(321) / 320.0
    for ln in range(LINES):
        a = start + ln * period
        i = int(a) - 4 * MS
        if i < 0 or a + period + MS > len(inc):
            continue
        part = np.concatenate(([0], np.cumsum(inc[i:i + int(period) + 10 * MS].astype(np.complex128))))
        for out, off, dur in ((Y, 12.0, 88.0), (C, 106.0, 44.0)):   # the turns of a pixel's time added up, strong ones counting most
            at = np.round(a - i + (off + dur * e) * MS).astype(int)
            lo, hi = at[:-1], np.maximum(at[1:], at[:-1] + 1)
            out[ln] = np.clip((_angle_hz(part[hi] - part[lo]) - 1500.0) / 800.0 * 255.0, 0, 255)
    sd = _noise(Y)
    if float(np.median(sd)) > 25:                                  # weak: single wild pixels first
        Y = np.where((sd > 25)[:, None], ndimage.median_filter(Y, (3, 3)), Y)
        sd = _noise(Y)
    Y = _wiener(Y, sd)
    cr, cb = C[0::2], C[1::2]
    sc = float(np.median(_noise(C)))
    soft = np.clip(sc / 8.0, 0.4, 5.0)
    planes = []
    for c in (cr, cb):
        if sc > 25:
            c = ndimage.median_filter(c, (3, 5))
        planes.append(np.repeat(ndimage.gaussian_filter(c, (soft * 0.5, soft * 1.3)), 2, axis=0))
    if clear is not None:                                          # no signal at all: grey, not coloured snow
        gone = ndimage.uniform_filter1d((np.asarray(clear) < 0.15).astype(float), 5, mode="nearest") > 0.5
        Y[gone] = 0.35 * Y[gone] + 20
        for q in planes:
            q[gone] = 128.0
    return np.stack([sstv.ycc_to_rgb(Y[k], planes[0][k], planes[1][k]) for k in range(LINES)])


def rescue(iq, rest=0.0):
    """[(seconds from the start of the recording, info, picture)]"""
    z, inc = tones(iq, rest)
    if len(z) < 2 * WIN * LINE_MS * MS:
        return []
    s = tone_score(z, 1200.0, 9.0)
    out = []
    for p in find_pictures(z):
        at = np.clip(np.round(p["start"] + p["period"] * np.arange(LINES)).astype(int), 0, len(s) - 1)
        clear = signal.convolve(np.pad(s[at], 3, mode="edge"), np.ones(7) / 7, mode="valid")
        p["lines"] = int(np.sum(clear > 0.35))                     # lines with a signal in them
        out.append((p["start"] / FSD, p, draw(inc, p["start"], p["period"], clear)))
    return out


LINES_MIN = 50                         # fewer lines than this with a signal in them is not worth showing
KEEP_TAPES = 24                        # about 95 MB for an ISS pass


def second_look(tape, t0, images_dir, rest=0.05):
    """Look through a recorded pass and save what is in it.  t0: unix time of its start.  Returns [(file name, lines with a signal)].
    A picture the live decoder also caught is saved next to it with "_clean" added; one that it missed gets its own name."""
    out = []
    for sec, info, img in rescue(read_tape(tape), rest):
        if info["lines"] < LINES_MIN:
            log.info("second look: a picture at %s, but only %d of 240 lines can be read", time.strftime("%H:%M:%S", time.localtime(t0 + sec)), info["lines"])
            continue
        stem = None
        for f in os.listdir(images_dir):
            if f.startswith("sstv_") and f.endswith("_Robot36.png"):
                try:
                    if abs(time.mktime(time.strptime(f[5:20], "%Y%m%d_%H%M%S")) - (t0 + sec)) <= 6:
                        stem = f[:-4]
                except ValueError:
                    pass
        stem = stem or time.strftime("sstv_%Y%m%d_%H%M%S_Robot36", time.localtime(t0 + sec))
        name = stem + "_clean.png"
        sstv.write_png_rgb(os.path.join(images_dir, name), img)
        log.info("second look: %s - %d of 240 lines with a signal (certainty %s)", name, info["lines"], info["z"])
        out.append((name, info["lines"]))
    return out


def prune(folder, keep=KEEP_TAPES):
    tapes = sorted(f for f in os.listdir(folder) if f.startswith("sstv_") and f.endswith(".wav"))
    for f in tapes[:-keep] if keep else tapes:
        try:
            os.remove(os.path.join(folder, f))
        except OSError:
            pass
