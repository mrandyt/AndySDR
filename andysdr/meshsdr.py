"""Receive-only MeshCore with just an SDR (no LoRa board needed).

The radio engine hands this class the raw IQ stream.  It mixes the MeshCore channel to baseband, resamples it to one
sample per LoRa chip, runs the LoRa demodulator (lora.py), parses the MeshCore packets (meshpacket.py) and keeps:

* a node list built from adverts (repeaters, room servers, companions, sensors, with names and positions),
* decoded channel messages (public channel + any #hashtag / keyed channel you add),
* a live packet log and statistics, including packets that were heard but could not be decoded.

Nothing is transmitted.  Direct messages are end-to-end encrypted and are only counted.
"""
import csv
import hashlib
import json
import logging
import os
import queue
import threading
import time

import numpy as np

from . import meshpacket as mp
from .config import data_dir
from .dsp import Mixer
from .iqbridge import FastDown
from .lora import LoraDemod, n_symbols

log = logging.getLogger("andysdr.meshsdr")

PRESET = {"freq": 869618000, "bw": 62500, "sf": 8, "cr": 8}
CHUNK_S = 1.0                      # decode every second of new data
MESHTASTIC = {"freq": 869525000, "bw": 250000, "sf": 11}      # Meshtastic's standard channel in the UK and EU ("LongFast")
MAX_LOG = 300
MAX_MSG = 500


class _Chain:
    """One LoRa channel: mixes it down, resamples to one sample a chip and hands over each packet once."""

    def __init__(self, freq, bw, sf, on_frame, on_weak, name):
        self.freq, self.bw, self.name = int(freq), int(bw), name
        self.on_frame, self.on_weak = on_frame, on_weak
        self.dm = LoraDemod(sf, bw)
        self.keep = (n_symbols(255, sf, 4, True, self.dm.ldro) + 30) * self.dm.N     # longest packet + preamble, in chips
        self.mixer = Mixer()
        self.fs = None

    def _reset(self, fs):
        self.fs = fs
        self.down = FastDown(fs, self.bw, cut=0.5)    # LoRa fills its channel to the edges
        self.new, self.new_n = [], 0                  # chips waiting for the next look
        self.buf = np.zeros(0, dtype=np.complex64)    # history, one sample a chip
        self.bins, self.peaks = np.zeros(0, np.int64), np.zeros(0)      # the preamble search of that history, kept
        self.base = 0                                 # absolute number of the first chip in it
        self.read = []                                # (from, to) of the packets already read, in absolute chips
        self.seen, self.weak = [], []                 # (abs start, payload hash), abs start of unreadable preambles

    def feed(self, x, fs, offset):
        if fs != self.fs:
            self._reset(fs)
        y = self.down.process(self.mixer.process(x, offset, fs))
        self.new.append(y)
        self.new_n += len(y)
        if self.new_n < CHUNK_S * self.bw:
            return
        dm, N = self.dm, self.dm.N
        step = N // 4
        buf = self.buf = np.concatenate([self.buf] + self.new)
        self.new, self.new_n = [], 0
        k0 = len(self.bins)                                       # only the new part has to be searched
        nb, npk = dm.windows(buf[k0 * step:])
        self.bins, self.peaks = np.concatenate([self.bins, nb]), np.concatenate([self.peaks, npk])
        now = time.time()
        for fr in dm.process(buf, carrier_hz=float(self.freq), wins=(self.bins, self.peaks),
                             skip=lambda t: any(a <= self.base + t < b for a, b in self.read)):
            self.read.append((self.base + fr.start - 3 * N, self.base + fr.end))
            key, h = self.base + fr.start, hashlib.md5(fr.payload).hexdigest()
            if any(abs(key - k) < 3 * N and h == hh for k, hh in self.seen):
                continue
            self.seen.append((key, h))
            self.on_frame(fr, now)
        for w, _n, strength in dm.last_runs:                      # preambles whose packet should be complete by now
            t = w * (N // 4)
            key = self.base + t
            if len(buf) - t < self.keep or any(abs(key - k) < 40 * N for k, _h in self.seen) or any(abs(key - k) < 40 * N for k in self.weak):
                continue
            self.weak.append(key)
            self.on_weak(self, now, strength)
        # forget history older than one maximum-length packet and the last chunk
        drop = max(0, len(buf) - int(self.keep + 1.3 * CHUNK_S * self.bw)) // step
        if drop:
            self.buf = buf[drop * step:].copy()
            self.bins, self.peaks = self.bins[drop:], self.peaks[drop:]
            self.base += drop * step
        self.seen = [(k, h) for k, h in self.seen[-80:] if k > self.base - 45 * N]
        self.read = [(a, b) for a, b in self.read[-80:] if b > self.base]
        self.weak = [k for k in self.weak[-80:] if k > self.base - 45 * N]


class MeshSdr:
    def __init__(self, settings, emit):
        self.s = settings
        self.emit = emit
        self.running = False
        self.watch = False               # on the discone: Meshtastic's channel next door is watched as well
        self.lock = threading.RLock()
        self.q = queue.Queue(maxsize=400)
        self.thread = None
        self.nodes = {}                  # pubkey hex -> dict
        self.messages = []
        self.packets = []
        self.stats = self._new_stats()
        self.channels = {}               # name -> 16-byte secret
        self._dirty = False
        self._last_emit = 0.0
        self._nodes_path = os.path.join(data_dir(), "meshsdr_nodes.json")
        self._msg_path = os.path.join(data_dir(), "meshsdr_messages.jsonl")
        self._load()
        self._load_channels()

    # ---------------------------------------------------------------- settings
    def cfg(self):
        c = dict(PRESET)
        c.update(self.s.get("meshsdr") or {})
        for k in ("freq", "bw", "sf", "cr"):
            c[k] = int(c[k])
        return c

    def set_cfg(self, **kw):
        c = dict(self.s.get("meshsdr") or {})
        for k in ("freq", "bw", "sf", "cr"):
            if k in kw and kw[k] not in (None, ""):
                v = float(kw[k])
                if k == "freq" and v < 1e6:
                    v *= 1e6                               # accepted in MHz
                if k == "bw" and v < 1000:
                    v *= 1000                              # accepted in kHz
                c[k] = int(round(v))
        c["sf"] = max(5, min(12, int(c.get("sf", 8))))
        self.s["meshsdr"] = c
        self.s.save()
        self._mark()

    def _load_channels(self):
        self.channels = {"Public": mp.PUBLIC_SECRET}
        for spec in self.s.get("meshsdr_channels") or []:
            sec = mp.channel_secret(spec)
            if sec:
                self.channels[spec if spec.startswith("#") else "key " + hashlib.sha256(sec).hexdigest()[:6]] = sec

    def add_channel(self, spec):
        spec = (spec or "").strip()
        if spec and not spec.startswith("#") and len(spec) not in (24, 32) and spec.lower() != "public":
            spec = "#" + spec
        if not mp.channel_secret(spec):
            return False
        lst = [x for x in (self.s.get("meshsdr_channels") or []) if x != spec]
        lst.append(spec)
        self.s["meshsdr_channels"] = lst
        self.s.save()
        self._load_channels()
        self._mark()
        return True

    def remove_channel(self, spec):
        self.s["meshsdr_channels"] = [x for x in (self.s.get("meshsdr_channels") or []) if x != spec]
        self.s.save()
        self._load_channels()
        self._mark()

    # ---------------------------------------------------------------- storage
    def _new_stats(self):
        return {"started": 0.0, "frames": 0, "bad_crc": 0, "not_mesh": 0, "by_type": {}, "last_frame": 0.0,
                "best_snr": None, "samples": 0, "meshtastic": 0, "weak": 0, "dropped": 0}

    def _load(self):
        try:
            with open(self._nodes_path, "r", encoding="utf-8") as f:
                self.nodes = json.load(f)
        except (OSError, ValueError):
            self.nodes = {}
        try:
            with open(self._msg_path, "r", encoding="utf-8") as f:
                self.messages = [json.loads(l) for l in f.readlines()[-MAX_MSG:] if l.strip()]
        except (OSError, ValueError):
            self.messages = []

    def _save_nodes(self):
        try:
            with open(self._nodes_path + ".tmp", "w", encoding="utf-8") as f:
                json.dump(self.nodes, f)
            os.replace(self._nodes_path + ".tmp", self._nodes_path)
        except OSError:
            pass

    def clear(self):
        with self.lock:
            self.nodes, self.messages, self.packets = {}, [], []
            self.stats = self._new_stats()
            if self.running:
                self.stats["started"] = time.time()
        self._save_nodes()
        try:
            os.remove(self._msg_path)
        except OSError:
            pass
        self._mark()

    # ---------------------------------------------------------------- control
    def start(self):
        if self.running:
            return
        self.running = True
        self.stats["started"] = time.time()
        self.q = queue.Queue(maxsize=400)
        self.thread = threading.Thread(target=self._worker, name="meshsdr", daemon=True)
        self.thread.start()
        self._mark()

    def stop(self):
        if not self.running:
            return
        self.running = False
        try:
            self.q.put_nowait(None)
        except queue.Full:
            pass
        self._save_nodes()
        self._mark()

    def shutdown(self):
        self.stop()
        self._save_nodes()

    def feed(self, iq, fs, offset):
        """Called by the engine for every block of raw IQ (centre-relative offset of the MeshCore channel in Hz)."""
        if not self.running:
            return
        try:
            self.q.put_nowait((np.array(iq, np.complex64), float(fs), float(offset)))
        except queue.Full:
            self.stats["dropped"] = self.stats.get("dropped", 0) + len(iq)      # behind: drop rather than stall the radio

    # ---------------------------------------------------------------- DSP worker
    def _worker(self):
        cfg = self.cfg()
        chains = [_Chain(cfg["freq"], cfg["bw"], cfg["sf"], self._on_frame, self._on_weak, "MeshCore" if cfg["freq"] == PRESET["freq"] else "LoRa")]
        if self.watch and abs(MESHTASTIC["freq"] - cfg["freq"]) < 200000:       # both networks fit in the discone's stream
            chains.append(_Chain(MESHTASTIC["freq"], MESHTASTIC["bw"], MESHTASTIC["sf"], self._on_meshtastic, self._on_weak, "Meshtastic"))
        log.info("LoRa listening started: %s", ", ".join(f"{c.name} {c.freq / 1e6:.3f} MHz" for c in chains))
        heard_s, logged = 0.0, time.time()
        while self.running:
            try:
                item = self.q.get(timeout=1.0)
            except queue.Empty:
                continue
            if item is None:
                break
            x, fs, offset = item
            self.stats["samples"] += len(x)
            heard_s += len(x) / fs
            if time.time() - logged > 3600:
                logged = time.time()
                self._report(heard_s)
            for c in chains:
                try:
                    c.feed(x, fs, offset + c.freq - cfg["freq"])
                except Exception:                                 # noqa: BLE001 - a bad buffer must not kill the worker
                    log.exception("lora decode (%s)", c.name)
            self._tick()
        self._tick(force=True)
        self._report(heard_s, "stopped")

    def _report(self, heard_s, what="still listening"):
        """An hourly line in the log, so a silent night can be told from a night of not listening."""
        st = self.stats
        log.info("LoRa %s: %.1f min of radio heard, %d MeshCore + %d Meshtastic packets, %d damaged, %d too weak, %d samples dropped",
                 what, heard_s / 60, st["frames"], st.get("meshtastic", 0), st["bad_crc"], st.get("weak", 0), st.get("dropped", 0))

    def _on_weak(self, chain, now, strength):
        """A LoRa preamble with no readable packet behind it: too weak, or another network's settings."""
        self.stats["weak"] = self.stats.get("weak", 0) + 1
        self._entry({"t": now, "type": "?", "route": "", "hops": None, "via": [], "len": 0, "snr": None, "cfo": None, "net": chain.name,
                     "text": f"heard a LoRa burst on the {chain.name} channel, too weak or damaged to read"})

    def _on_meshtastic(self, fr, now):
        """Meshtastic sends its header in the clear (who, to whom, packet number); the contents are encrypted and left alone."""
        st = self.stats
        st["last_frame"] = now
        p = fr.payload
        if fr.crc_ok is False or len(p) < 16:
            st["bad_crc"] += 1
            txt = f"heard a Meshtastic packet but it was damaged ({len(p)} bytes)"
        else:
            st["meshtastic"] = st.get("meshtastic", 0) + 1
            to, src = int.from_bytes(p[0:4], "little"), int.from_bytes(p[4:8], "little")
            hops = max(0, (p[12] >> 5) - (p[12] & 7))
            txt = f"Meshtastic node !{src:08x} to {'everyone' if to == 0xFFFFFFFF else f'!{to:08x}'}, {hops} hop{'' if hops == 1 else 's'} away (contents encrypted)"
        self._entry({"t": now, "type": "Meshtastic", "route": "", "hops": None, "via": [], "len": len(p), "snr": round(fr.snr_db, 1),
                     "cfo": round(fr.cfo_hz), "net": "Meshtastic", "text": txt})

    # ---------------------------------------------------------------- packets
    def _on_frame(self, fr, now):
        st = self.stats
        st["last_frame"] = now
        if not fr.crc_ok and fr.crc_ok is not None:
            st["bad_crc"] += 1
            self._log(now, fr, None, "heard a LoRa frame but its checksum failed (%d bytes)" % len(fr.payload), None)
            return
        st["frames"] += 1
        st["best_snr"] = fr.snr_db if st["best_snr"] is None else max(st["best_snr"], fr.snr_db)
        d = mp.parse(fr.payload)
        if d is None:
            st["not_mesh"] += 1
            self._log(now, fr, None, "LoRa frame that is not a MeshCore packet (%d bytes)" % len(fr.payload), None)
            return
        st["by_type"][d["type_name"]] = st["by_type"].get(d["type_name"], 0) + 1
        advert = group = None
        if d["ptype"] == 4:
            advert = mp.parse_advert(d["payload"])
            if advert:
                self._node(advert, d, fr, now)
        elif d["ptype"] in (5, 6):
            group = mp.decode_group(d["payload"], self.channels)
            if group and "text" in group and d["ptype"] == 5:
                self._message(group, d, fr, now)
        self._log(now, fr, d, mp.summarize(d, advert, group), advert)

    def _node(self, a, d, fr, now):
        with self.lock:
            n = self.nodes.get(a["pubkey"], {})
            n.update({"pubkey": a["pubkey"], "name": a["name"] or n.get("name", ""), "type": a["type_name"],
                      "last": now, "adv_ts": a["timestamp"], "hops": d["hops"], "snr": round(fr.snr_db, 1),
                      "count": n.get("count", 0) + 1, "first": n.get("first", now)})
            if a["lat"] is not None:
                n["lat"], n["lon"] = a["lat"], a["lon"]
            self.nodes[a["pubkey"]] = n
        self._mark()

    def _message(self, g, d, fr, now):
        m = {"t": now, "channel": g["channel"], "sender": g["sender"], "text": g["text"], "hops": d["hops"],
             "snr": round(fr.snr_db, 1)}
        with self.lock:
            self.messages.append(m)
            self.messages = self.messages[-MAX_MSG:]
        try:
            with open(self._msg_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(m) + "\n")
        except OSError:
            pass
        self._mark()

    def _log(self, now, fr, d, text, advert):
        via = []
        if d:
            for h in d["path"]:                                   # name the repeaters this packet travelled through
                names = [n["name"] for k, n in self.nodes.items() if k.startswith(h) and n.get("type") == "repeater" and n.get("name")]
                via.append(names[0] if len(names) == 1 else h)
        self._entry({"t": now, "type": d["type_name"] if d else "?", "route": d["route_name"] if d else "", "hops": d["hops"] if d else None,
             "via": via, "len": len(fr.payload), "snr": round(fr.snr_db, 1), "cfo": round(fr.cfo_hz), "net": "MeshCore", "text": text})

    def _entry(self, e):
        """One line in the packet log on the screen, and in the day's file so that a night's listening can be read later."""
        with self.lock:
            self.packets.append(e)
            self.packets = self.packets[-MAX_LOG:]
        try:
            d = os.path.join(data_dir(), "lora")
            os.makedirs(d, exist_ok=True)
            path = os.path.join(d, time.strftime("lora_%Y-%m-%d.csv", time.localtime(e["t"])))
            new = not os.path.exists(path)
            with open(path, "a", encoding="utf-8-sig" if new else "utf-8", newline="") as f:
                w = csv.writer(f)
                if new:
                    w.writerow(["Time", "Network", "Type", "Bytes", "SNR dB", "Off frequency Hz", "Via", "What"])
                what = str(e["text"])
                w.writerow([time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(e["t"])), e["net"], e["type"], e["len"], e["snr"], e["cfo"],
                            " > ".join(e["via"]), "'" + what if what[:1] in "=+-@" else what])
        except OSError:
            pass
        self._mark()

    # ---------------------------------------------------------------- publishing
    def _mark(self):
        self._dirty = True

    def _tick(self, force=False):
        now = time.time()
        if (self._dirty and now - self._last_emit > 1.0) or now - self._last_emit > 20.0 or force:   # (20 s: keeps the clock on the screen going)
            self._dirty = False
            self._last_emit = now
            self.emit("meshsdr", self.snapshot())
            if now % 30 < 1.5:
                self._save_nodes()

    def snapshot(self):
        cfg = self.cfg()
        with self.lock:
            nodes = sorted(self.nodes.values(), key=lambda n: -n.get("last", 0))
            st = dict(self.stats)
            st["by_type"] = dict(st["by_type"])
            return {"running": self.running, "discone": self.running and self.watch, "cfg": cfg, "nodes": nodes[:2000], "messages": self.messages[-200:],
                    "packets": self.packets[-120:], "stats": st,
                    "channels": [{"name": k, "hash": "%02x" % mp.chan_hash(v)} for k, v in self.channels.items()],
                    "user_channels": list(self.s.get("meshsdr_channels") or []), "now": time.time()}
