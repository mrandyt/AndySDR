"""Unknown signals: one button keeps a few seconds of a signal that will not decode, so it can be identified later.

Press CAPTURE on the discone and AndySDR saves, in recordings/unknown/<date>_<freq>MHz/ :
    iq.cu8     the raw radio data (8-bit I/Q pairs, the dongle's own format), PRE_S seconds from before the press and POST_S after
    audio.wav  what the receiver demodulated (the raw FM/AM sound, before any digital muting), 48 kHz
    info.json  frequency, centre, sample rate, mode, bandwidth, signal level, what Auto ID guessed, which decoder was running,
               your name and note, and a small spectrum + waterfall picture
The IQ file opens in Inspectrum, URH, SDR# or GNU Radio (complex unsigned 8-bit, sample rate in info.json), and in a chat
for identification. The last PRE_S seconds are always kept in memory while the discone is tuned, so a press that comes a
moment after the start of the signal still catches the start.
"""
import base64
import json
import logging
import os
import shutil
import threading
import time
import wave
from collections import deque

import numpy as np

from .config import data_dir

log = logging.getLogger("andysdr.unknowns")

PRE_S = 10.0
POST_S = 20.0
MIN_FREE = 500 * 1024 * 1024            # refuse a capture when the disk has less than this free
WF_ROWS, WF_COLS, FFT_N = 64, 256, 2048
_lock = threading.Lock()


def root():
    return os.path.join(data_dir(), "recordings", "unknown")


def to_cu8(x):
    """complex64 in -1..1 (the dongle's reader) -> interleaved unsigned 8-bit I/Q, the format rtl_sdr writes."""
    u = np.empty(len(x) * 2, np.uint8)
    u[0::2] = np.clip(np.rint(x.real * 128.0 + 127.4), 0, 255)
    u[1::2] = np.clip(np.rint(x.imag * 128.0 + 127.4), 0, 255)
    return u.tobytes()


def to_pcm(audio):
    return np.clip(np.asarray(audio, dtype=np.float32) * 32767, -32767, 32767).astype("<i2").tobytes()


class Ring:
    """The last few seconds of radio data and sound, kept in memory while the discone is tuned."""

    def __init__(self, seconds=PRE_S):
        self.max = float(seconds)
        self.q = deque()
        self.dur = 0.0

    def clear(self):
        self.q.clear()
        self.dur = 0.0

    def add(self, iq, pcm, dur):
        self.q.append((iq, pcm, dur))
        self.dur += dur
        while len(self.q) > 1 and self.dur - self.q[0][2] >= self.max:
            self.dur -= self.q.popleft()[2]

    def snapshot(self):
        return list(self.q)


class Capture:
    """One capture in progress: the pre-roll is written at once, then every block until POST_S seconds have passed."""

    def __init__(self, meta, pre, fs, centre):
        stamp = time.strftime("%Y%m%d_%H%M%S")
        self.id = f"{stamp}_{meta['freq_hz'] / 1e6:.4f}MHz"
        base = os.path.join(root(), self.id)
        n = 1
        while os.path.exists(base):
            n += 1
            base = os.path.join(root(), f"{self.id}_{n}")
        self.id = os.path.basename(base)
        self.dir = base
        os.makedirs(self.dir, exist_ok=True)
        self.meta = dict(meta, id=self.id, ts=time.time(), fs=int(fs), centre_hz=int(centre), name="", note="",
                         when=time.strftime("%a %d %b %H:%M:%S"), pre_s=0.0, post_s=0.0, truncated="")
        self.fs = fs
        self.centre = centre
        self.iq = open(os.path.join(self.dir, "iq.cu8"), "wb")
        self.wav = wave.open(os.path.join(self.dir, "audio.wav"), "wb")
        self.wav.setnchannels(1)
        self.wav.setsampwidth(2)
        self.wav.setframerate(48000)
        for iq, pcm, dur in pre:
            self.iq.write(iq)
            self.wav.writeframes(pcm)
            self.meta["pre_s"] += dur
        self.left = POST_S

    def add(self, iq, pcm, dur):
        """True while it wants more."""
        self.iq.write(iq)
        self.wav.writeframes(pcm)
        self.meta["post_s"] += dur
        self.left -= dur
        return self.left > 0

    def close(self, truncated=""):
        for f in (self.iq, self.wav):
            try:
                f.close()
            except Exception:                            # noqa: BLE001
                pass
        self.meta["truncated"] = truncated
        self.meta["pre_s"] = round(self.meta["pre_s"], 1)
        self.meta["post_s"] = round(self.meta["post_s"], 1)

    def finish(self, on_done=None):
        """Close the files and (in the background - it reads the whole IQ file) write info.json with the picture."""
        def run():
            try:
                self.meta["iq_bytes"] = os.path.getsize(os.path.join(self.dir, "iq.cu8"))
                self.meta.update(picture(os.path.join(self.dir, "iq.cu8")))
            except Exception:                            # noqa: BLE001
                log.exception("unknown signal picture")
            try:
                _write(self.dir, self.meta)
            except Exception:                            # noqa: BLE001
                log.exception("unknown signal info")
            if on_done:
                try:
                    on_done(brief(self.meta))
                except Exception:                        # noqa: BLE001
                    log.exception("unknown signal notify")
        threading.Thread(target=run, name="unknown-info", daemon=True).start()


def picture(path):
    """A small spectrum (averaged) and waterfall from the IQ file: 64 rows x 256 columns, pooled by maximum."""
    n = os.path.getsize(path) // 2
    if n < FFT_N * 2:
        return {}
    raw = np.memmap(path, np.uint8, "r")                 # only the rows drawn are read: 30 s of the wide view is 144 MB
    starts = np.linspace(0, n - FFT_N, WF_ROWS).astype(int)
    win = np.hanning(FFT_N).astype(np.float32)
    rows = []
    for s in starts:
        b = np.asarray(raw[2 * s:2 * (s + FFT_N)], np.float32) - 127.4
        iq = (b[0::2] + 1j * b[1::2]) / 128.0
        p = np.abs(np.fft.fftshift(np.fft.fft(iq * win))) ** 2
        rows.append(p.reshape(WF_COLS, FFT_N // WF_COLS).max(axis=1))
    p = np.array(rows)
    db = 10 * np.log10(p + 1e-12)
    avg = 10 * np.log10(p.mean(axis=0) + 1e-12)
    lo, hi = float(np.percentile(db, 5)), float(np.percentile(db, 99.9))
    if hi - lo < 10:
        hi = lo + 10
    wf = np.clip((db - lo) / (hi - lo) * 255, 0, 255).astype(np.uint8)
    return {"spec": [round(float(v), 1) for v in avg], "wf": base64.b64encode(wf.tobytes()).decode(),
            "wf_rows": WF_ROWS, "wf_cols": WF_COLS, "wf_lo": round(lo, 1), "wf_hi": round(hi, 1)}


def _write(d, meta):
    tmp = os.path.join(d, "info.json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(meta, f)
    os.replace(tmp, os.path.join(d, "info.json"))


def brief(m):
    """The list row: everything but the picture."""
    return {k: v for k, v in m.items() if k not in ("spec", "wf")}


def _dir_for(cid):
    cid = os.path.basename(str(cid or ""))
    d = os.path.join(root(), cid)
    ok = cid and os.path.realpath(d).startswith(os.path.realpath(root()) + os.sep) and os.path.isdir(d)
    return d if ok else None


def listing(limit=60):
    out = []
    try:
        names = os.listdir(root())
    except OSError:
        return out
    for n in sorted(names, reverse=True)[:limit]:
        try:
            with open(os.path.join(root(), n, "info.json"), encoding="utf-8") as f:
                out.append(brief(json.load(f)))
        except (OSError, ValueError):
            if os.path.isdir(os.path.join(root(), n)):    # still being written (or died half way): show it plainly
                out.append({"id": n, "when": n, "pending": True})
    return out


def edit(cid, name=None, note=None):
    d = _dir_for(cid)
    if not d:
        raise ValueError("That capture no longer exists")
    with _lock:
        p = os.path.join(d, "info.json")
        with open(p, encoding="utf-8") as f:
            m = json.load(f)
        if name is not None:
            m["name"] = str(name)[:120]
        if note is not None:
            m["note"] = str(note)[:2000]
        _write(d, m)
    return brief(m)


def delete(cid):
    d = _dir_for(cid)
    if not d:
        raise ValueError("That capture no longer exists")
    shutil.rmtree(d)


def free_ok():
    try:
        os.makedirs(root(), exist_ok=True)
        return shutil.disk_usage(root()).free >= MIN_FREE
    except OSError:
        return True
