"""Time machine: every call heard recently, kept as a short sound file you can play again.

Analogue (and anything AndySDR plays itself) is cut into calls at the pauses: a new call starts after GAP_S of
silence.  Digital voice (DMR, P25, NXDN, Fusion, D-Star - including the FreeDMR hotspot) is saved by DSD-FME itself,
one file per call (its -P option), in the 'digital' folder; the file name carries the talkgroup and caller.
Old calls are deleted by age and by total size, so the folder never grows without limit.
"""
import logging
import os
import re
import threading
import time
import wave

import numpy as np

from .quietlog import swallowed

log = logging.getLogger("andysdr.timemachine")

GAP_S = 2.0              # silence that ends a call
MIN_S = 0.6              # shorter bursts (a squelch blip) are not kept
MAX_CALL_S = 300         # one very long transmission is cut every 5 minutes
KEEP_HOURS = 24
KEEP_MB = 300
RATE_IN, RATE_OUT = 48000, 16000          # analogue calls are kept at 16 kHz - plenty for voice, a third the size

# DSD-FME per-call name: <date>_<time>_<rand>_<sys>_<group/private>..._TGT_<tgt>_SRC_<src>.wav
DSD_NAME = re.compile(r"^(\d{8})_(\d{6})_\d+_(.*?)_TGT_(.*?)_SRC_(.*?)\.wav$", re.I)
OWN_NAME = re.compile(r"^(\d{8})_(\d{6})_(\d+)_([A-Z0-9]+)\.wav$")


class TimeMachine:
    def __init__(self, folder, clock=time.time, channel_name=None):
        self.dir = folder
        self.digital = os.path.join(folder, "digital")
        os.makedirs(self.digital, exist_ok=True)
        self.clock = clock
        self.channel_name = channel_name or (lambda f: "")
        self._lock = threading.Lock()
        self._cur = None          # {"t0", "last", "freq", "mode", "parts": [pcm16 at 16 kHz]}
        self._names = {}          # file -> memory channel name at the time
        self._tail = np.zeros(0, dtype=np.int16)
        self.prune()

    # ------------------------------------------------------------------ analogue
    def add(self, t, pcm, freq, mode):
        """One block of what was heard (48 kHz, 16-bit mono bytes) - only blocks that had sound."""
        with self._lock:
            c = self._cur
            if c and (t - c["last"] > GAP_S or c["freq"] != freq or c["mode"] != mode or t - c["t0"] > MAX_CALL_S):
                self._close()
                c = None
            if c is None:
                c = self._cur = {"t0": t, "last": t, "freq": int(freq), "mode": str(mode), "parts": []}
            a = np.frombuffer(pcm, dtype="<i2").astype(np.float32)
            n = len(a) // 3 * 3
            c["parts"].append(a[:n].reshape(-1, 3).mean(axis=1).astype("<i2").tobytes())   # 48 -> 16 kHz
            c["last"] = t

    def tick(self, now=None):
        """Close the call in progress once its silence is long enough (called regularly)."""
        now = self.clock() if now is None else now
        with self._lock:
            if self._cur and now - self._cur["last"] > GAP_S:
                self._close()

    def _close(self):
        c, self._cur = self._cur, None
        if not c:
            return
        pcm = b"".join(c["parts"])
        if len(pcm) / 2 / RATE_OUT < MIN_S:
            return
        name = time.strftime("%Y%m%d_%H%M%S", time.localtime(c["t0"])) + f"_{c['freq']}_{re.sub(r'[^A-Z0-9]', '', c['mode'].upper()) or 'AM'}.wav"
        try:
            with wave.open(os.path.join(self.dir, name), "wb") as w:
                w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE_OUT)
                w.writeframes(pcm)
            self._names[name] = self.channel_name(c["freq"]) or ""
        except OSError:
            swallowed(log, "timemachine:write")

    # ------------------------------------------------------------------ listing
    def _entry(self, folder, f):
        path = os.path.join(folder, f)
        try:
            st = os.stat(path)
        except OSError:
            return None
        dur = max(0.0, (st.st_size - 44) / 2 / (RATE_OUT if folder == self.dir else 8000))
        m = OWN_NAME.match(f)
        if m and folder == self.dir:
            t = time.mktime(time.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S"))
            return {"id": f, "t": t, "dur": round(dur, 1), "freq": int(m.group(3)), "mode": m.group(4),
                    "kind": "analogue", "who": "", "to": "", "name": self._names.get(f, "")}
        m = DSD_NAME.match(f)
        if m and folder == self.digital:
            t = time.mktime(time.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S"))
            sysinfo = m.group(3).replace("_", " ").strip()
            return {"id": "d/" + f, "t": t, "dur": round(dur, 1), "freq": 0, "mode": sysinfo.split(" ")[0][:12] or "DIGITAL",
                    "kind": "digital", "who": m.group(5).strip("_ "), "to": m.group(4).strip("_ "), "name": ""}
        return None

    def calls(self, limit=200):
        out = []
        for folder in (self.dir, self.digital):
            try:
                files = [f for f in os.listdir(folder) if f.lower().endswith(".wav")]
            except OSError:
                files = []
            for f in files:
                e = self._entry(folder, f)
                if e and e["dur"] >= 0.3:
                    out.append(e)
        out.sort(key=lambda e: e["t"], reverse=True)
        return out[:limit]

    def path(self, cid):
        """The file for a call id from calls(), or None (ids are plain file names - nothing else is reachable)."""
        cid = str(cid or "")
        folder = self.dir
        if cid.startswith("d/"):
            folder, cid = self.digital, cid[2:]
        if not cid.lower().endswith(".wav") or os.path.basename(cid) != cid:
            return None
        p = os.path.join(folder, cid)
        return p if os.path.isfile(p) else None

    def prune(self, now=None):
        now = self.clock() if now is None else now
        files = []
        for folder in (self.dir, self.digital):
            try:
                for f in os.listdir(folder):
                    p = os.path.join(folder, f)
                    if f.lower().endswith(".wav") and os.path.isfile(p):
                        st = os.stat(p)
                        files.append((st.st_mtime, st.st_size, p))
            except OSError:
                pass
        files.sort(reverse=True)
        total = 0
        for mt, size, p in files:
            total += size
            if now - mt > KEEP_HOURS * 3600 or total > KEEP_MB * 1e6:
                try:
                    os.remove(p)
                except OSError:
                    pass

    def clear(self):
        with self._lock:
            self._cur = None
        for folder in (self.dir, self.digital):
            for f in os.listdir(folder):
                if f.lower().endswith(".wav"):
                    try:
                        os.remove(os.path.join(folder, f))
                    except OSError:
                        pass
