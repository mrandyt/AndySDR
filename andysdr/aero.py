"""Inmarsat AERO – aircraft ACARS relayed through an Inmarsat L-band satellite (1545 MHz band).

The heavy lifting (BPSK / OQPSK demodulation, FEC, ACARS framing) is done by SatDump's Inmarsat pipelines, which AndySDR
already downloads for the weather satellites.  This module:

  * feeds SatDump the receiver's IQ over the local rtl_tcp bridge, with the wanted channel shifted to DC and the sample rate
    brought down to 240 kS/s (an AERO channel is only 1 - 12 kHz wide);
  * reads the messages SatDump writes (one small JSON file per message) and turns them into the same records the VDL2 and
    ACARS decoders produce, so they appear in the AIRCRAFT TEXT tab;
  * polls SatDump's own statistics (correlator lock, bit-error rate, signal-to-noise) so the screen can say whether it is
    locked on - the number to watch while fine-tuning an antenna;
  * measures where the carrier really is inside the 240 kS/s stream, so the VFO can be centred on it with one press;
  * in AUTO mode steps through the data rates (1200, 600 and 10500 bit/s) until one locks.

Only the forward link (satellite to aircraft) is received - the ground station sends to the aircraft on a continuous
"P-channel" - so the messages are the ones airlines send to their aircraft (weather, load sheets, flight plans, link tests).
Voice (the 8.4 kbit/s AERO-C channels) is deliberately not decoded.
"""
import glob
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import threading
import time

from .config import data_dir
import urllib.request

import numpy as np
from scipy import signal

from .iqbridge import IqBridge

log = logging.getLogger("andysdr.aero")
from .quietlog import swallowed  # noqa: E402
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

RATE = 240000          # IQ rate handed to SatDump: wide enough for the 10.5 kbit/s channel, light enough for any PC
AGC = 20.0             # IqBridge slow gain: keeps the background noise at about this many 8-bit steps (stable level for the PLL)
POLL_S = 2.0           # how often statistics and message files are read
LOCK_WAIT_S = 75       # AUTO: how long one data rate gets to lock before the next is tried (SatDump needs ~10 s to start)
LOSS_RESUME_S = 240    # AUTO: after a lock is lost for this long the search starts again
ROTATE_S = 6 * 3600    # SatDump keeps a soft-symbol file open while it runs: restart into a fresh folder now and then and delete the old one

# key -> SatDump pipeline, bit rate, bandwidth of the signal (Hz, for the carrier finder) and a plain-English name.
# 8.4 kbit/s AERO-C (voice) is not offered on purpose.
MODES = {
    "p1200":  {"pipe": "inmarsat_aero_12",  "bps": 1200,  "bw": 1700.0,  "name": "P-channel 1200 bit/s (Classic Aero)"},
    "p600":   {"pipe": "inmarsat_aero_6",   "bps": 600,   "bw": 850.0,   "name": "P-channel 600 bit/s (Classic Aero)"},
    "p10500": {"pipe": "inmarsat_aero_105", "bps": 10500, "bw": 10500.0, "name": "P-channel 10500 bit/s (Aero H / H+)"},
    # Inmarsat-C: ships' safety broadcasts (EGC / SafetyNET) - BPSK 1200 symbols/s on the NCS common channel
    "stdc":   {"pipe": "inmarsat_std_c",    "bps": 600,   "bw": 2000.0,  "name": "STD-C EGC (ships' safety messages)"},
}
AUTO_ORDER = ["p1200", "p600", "p10500"]

# Channels listeners have reported on Alphasat (25 deg E, the satellite a UK antenna points at).  They are NOT guaranteed:
# Inmarsat moves them, so confirm on the waterfall that there is a narrow carrier at the frequency before trusting a preset.
CHANNELS = [
    {"mhz": 1545.1266, "mode": "p1200", "name": "Alphasat 25E  1200 bit/s (Andy's: locks and decodes)"},
    {"mhz": 1545.2182, "mode": "p600",  "name": "Alphasat 25E  600 bit/s (easiest data)"},
    {"mhz": 1545.2232, "mode": "p600",  "name": "Alphasat 25E  600 bit/s"},
    {"mhz": 1546.100, "mode": "p1200",  "name": "Alphasat 25E  1200 bit/s"},
    {"mhz": 1546.115, "mode": "p600",   "name": "Alphasat 25E  600 bit/s"},
    {"mhz": 1546.130, "mode": "p10500", "name": "Alphasat 25E  10500 bit/s"},
]
# STD-C NCS (common) channel listeners report for Alphasat 25E - confirm on the waterfall (a ~2 kHz hump) before trusting it
STDC_CHANNELS = [{"mhz": 1537.100, "mode": "stdc", "name": "Alphasat 25E STD-C NCS (reported)"}]
BAND_MHZ = (1518.0, 1560.0)      # Inmarsat downlink: the AERO forward channels sit in 1525-1559 MHz


# --------------------------------------------------------------------------------------------------------------------
def _ch(v):
    """A byte (or already a character) from SatDump's JSON -> one printable character, '' if there is none."""
    if isinstance(v, int):
        v = chr(v & 0x7F)
    v = str(v or "")[:1]
    return v if v.isprintable() else ""


def convert_acars(js):
    """One message file written by SatDump's inmarsat_aero_parser -> the record the AIRCRAFT TEXT tab uses (or None).

    Fields in SatDump's JSON: plane_reg, label, mode, tak, bi, message, more_to_come and signal_unit.aes_id (the aircraft's
    24-bit ICAO address).  Everything but ACARS (system tables, log-on packets) is not a message and returns None."""
    if not isinstance(js, dict) or js.get("msg_name") != "ACARS":
        return None
    label = str(js.get("label") or "")
    label = "".join("d" if c == "\x7f" else c for c in label)
    label = "".join(c for c in label if c.isprintable())[:2]
    tak = js.get("tak")
    ack = "NAK" if tak == 0x15 else (_ch(tak) or "?")
    bid = _ch(js.get("bi")) or "?"
    text = str(js.get("message") or "").replace("<DEL>", "").replace("\r\n", "\n").replace("\r", "\n")
    text = "".join(c if (c.isprintable() or c == "\n") else " " for c in text).strip("\n")
    su = js.get("signal_unit") if isinstance(js.get("signal_unit"), dict) else {}
    aes = su.get("aes_id")
    return {"mode": _ch(js.get("mode")) or "2", "reg": str(js.get("plane_reg") or "").lstrip(".").strip(), "ack": ack,
            "label": label, "bid": bid, "down": bid.isdigit(), "msgno": "", "flight": "", "text": text,
            "more": bool(js.get("more_to_come")), "via": "AERO",
            "icao": ("%06X" % aes) if isinstance(aes, int) else ""}


# SatDump's inmarsat_aero_parser msg_name values we group for the activity tally.
VOICE_NAMES = {"C_CHANNEL_ASSIGNMENT", "VOICE", "AERO_C", "CALL_ANNOUNCEMENT"}
def frame_kind(js):
    """Group one AERO frame for the activity tally: 'acars', 'voice', 'logon', 'system' or 'other'."""
    if not isinstance(js, dict):
        return "other"
    n = str(js.get("msg_name") or js.get("pkt_name") or "").upper()
    if n == "ACARS":
        return "acars"
    if n in VOICE_NAMES or "C_CHANNEL" in n or "VOICE" in n:
        return "voice"
    if "LOG_ON" in n or "LOGON" in n or "LOG-ON" in n:
        return "logon"
    if "SYSTEM" in n or "BULLETIN" in n or "TABLE" in n:
        return "system"
    return "other"


EGC_PIECE_WAIT_S = 90.0     # a long EGC message arrives in pieces; wait this long for SatDump to finish it
EGC_DONE_KEEP_S = 600.0     # how long a finished message's number is remembered (late pieces are dropped)


def egc_piece(path):
    """'1' or '2' when this file is one raw piece (part 1 or part 2) of a long EGC message.  SatDump writes every piece
    AND, when the last piece has arrived, the whole message; only the whole message should be shown (19 Dec 2026: a
    MAYDAY alert showed as four cards, each a few words, newest first).  '' for anything else."""
    d = os.path.basename(os.path.dirname(path)).lower()
    if "double header" in d:
        return "2" if re.search(r"part\s*2", d) else "1"
    return ""


def egc_key(js):
    """What the pieces and the whole message of one EGC broadcast have in common."""
    return (js.get("message_sequence_number"), js.get("service_code_b"))


def convert_stdc(js):
    """One file from SatDump's inmarsat_stdc_parser -> {"kind", "text", "priority", "service", "area", "t"} or None."""
    if not isinstance(js, dict):
        return None
    text = str(js.get("message") or "").replace("\r\n", "\n").replace("\r", "\n")
    text = "".join(c if (c.isprintable() or c == "\n") else " " for c in text).strip()
    if not text:
        return None
    def g(*keys):
        for k in keys:
            if js.get(k) not in (None, ""):
                return str(js.get(k))
        return ""
    service = g("service_code_and_address_name", "service_code_txt", "service_code", "service")
    return {"kind": g("pkt_name") or "STD-C", "text": text, "priority": g("priority_txt", "priority"),
            "service": service,
            "net": egc_net(service, g("priority_txt", "priority"), text),   # SafetyNET / FleetNET / other, for the filter
            "area": g("address_txt", "area", "region"), "les": g("les_id_txt", "les_name", "les_id"),
            "sat": g("sat_id_txt", "sat_name", "sat_id"), "seq": g("message_sequence_number", "sequence_no", "message_number"),
            "t": js.get("timestamp")}


def egc_net(service, priority, text):
    """Which EGC service a message belongs to: 'safety' (SafetyNET), 'fleet' (FleetNET) or 'other'. SatDump names the
    service; where it doesn't, the content of a maritime-safety broadcast is a strong hint. Unknown stays 'other' rather
    than being guessed as safety."""
    s = (service or "").lower()
    if "fleet" in s:
        return "fleet"
    if "safety" in s or "safetynet" in s:
        return "safety"
    blob = f"{priority} {text}".lower()
    if any(w in blob for w in ("navarea", "navtex", "meteo", "météo", "gale warning", "navigational warning",
                               "securite", "sécurité", "pan pan", "mayday", "distress", "weather bulletin",
                               "nav warning", "search and rescue")):
        return "safety"                                  # unmistakable maritime-safety content
    return "other"


LOG_LOCK = re.compile(r"(?:Viterbi BER : ([0-9.]+)%, )?Lock : (SYNCED|NOSYNC|SYNCING)")
LOG_SNR = re.compile(r"SNR : (-?[0-9.]+)dB")


def lock_value(v):
    """SatDump's lock_state: the text SYNCED, a bool, or 0/1/2 (NOSYNC / SYNCING / SYNCED)."""
    if isinstance(v, str):
        return v.upper() == "SYNCED"
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v >= 2
    return False


def parse_stats(js):
    """SatDump's /api statistics (a dict per module) -> {lock, ber, corr, snr, peak_snr, carrier_hz} for the keys present."""
    out = {}
    if not isinstance(js, dict):
        return out
    for v in js.values():
        if not isinstance(v, dict):
            continue
        if "lock_state" in v:
            out["lock"] = lock_value(v.get("lock_state"))
            if isinstance(v.get("viterbi_ber"), (int, float)):
                out["ber"] = float(v["viterbi_ber"])
            if isinstance(v.get("correlator_corr"), (int, float)):
                out["corr"] = float(v["correlator_corr"])
        if "snr" in v and isinstance(v.get("snr"), (int, float)):
            out["snr"] = float(v["snr"])
            if isinstance(v.get("peak_snr"), (int, float)):
                out["peak_snr"] = float(v["peak_snr"])
            if isinstance(v.get("freq"), (int, float)):
                out["carrier_hz"] = float(v["freq"])
    return out


def estimate_offset(iq, fs, bw_hz, span_hz=9000.0, min_snr_db=2.5):
    """Where is the carrier inside this stream?  Returns (offset_hz, snr_db) or None when nothing stands out.

    A BPSK / QPSK data signal is a hump of power about `bw_hz` wide centred on the carrier.  The power spectrum is smoothed
    with a window that wide and the strongest place within +-span_hz of the cursor is taken (the centre of the hump), then
    refined by the power-weighted centre of the hump.  snr_db compares the hump with the median noise floor."""
    iq = np.asarray(iq)
    if len(iq) < 16384 or bw_hz <= 0:
        return None
    nper = 4096
    f, p = signal.welch(iq, fs, nperseg=nper, return_onesided=False, detrend=False)
    f, p = np.fft.fftshift(f), np.fft.fftshift(p)
    df = fs / nper
    w = max(3, int(round(bw_hz / df)))
    sm = np.convolve(p, np.ones(w) / w, mode="same")
    floor = float(np.median(sm))
    if floor <= 0:
        return None
    zone = np.abs(f) <= span_hz
    idx = np.flatnonzero(zone)
    if idx.size == 0:
        return None
    k = int(idx[np.argmax(sm[idx])])
    snr = 10 * np.log10(max(sm[k], 1e-30) / floor)
    if snr < min_snr_db:
        return None
    lo, hi = max(0, k - w // 2 - w // 4), min(len(p), k + w // 2 + w // 4 + 1)
    seg = np.clip(p[lo:hi] - floor, 0, None)
    off = float(np.sum(f[lo:hi] * seg) / np.sum(seg)) if np.sum(seg) > 0 else float(f[k])
    return off, float(snr)


def purge_old(images_dir, days=1.0):
    """Delete the working folders (aero_YYYYMMDD_HHMMSS) of earlier sessions: the messages are in the daily CSV already."""
    n = 0
    for d in glob.glob(os.path.join(images_dir, "aero_*")):
        try:
            if os.path.isdir(d) and time.time() - os.path.getmtime(d) > days * 86400:
                shutil.rmtree(d, ignore_errors=True)
                n += 1
        except OSError:
            pass
    return n


# --------------------------------------------------------------------------------------------------------------------
def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


# Filenames that mean a voice codec (AMBE / vocoder) was added by hand.  AndySDR ships none of these and never calls
# one; this only lets the screen label a voice channel, and warn + ask for an acknowledgement if a codec is present.
CODEC_PATTERNS = ("ambe", "mbelib", "libmbe", "mbe_synth", "vocoder", "imbe", "dvsi", "md380", "aero_c", "aeroc")
_codec_cache = {"t": 0.0, "val": None}


def voice_codec_present(extra_dirs=()):
    """The name of a voice codec a user has added, or None.  Cached for 30 s.  AndySDR itself contains no codec."""
    import sys
    now = time.time()
    if now - _codec_cache["t"] < 30:
        return _codec_cache["val"]
    roots = list(extra_dirs) + [data_dir()]
    for base in (getattr(sys, "executable", ""), sys.argv[0] if sys.argv else "", os.getcwd()):
        if base:
            roots.append(os.path.dirname(os.path.abspath(base)))
    dirs = []
    for r in roots:                                   # each root, plus a codec / codecs folder inside it (the usual place)
        if r and r not in dirs:
            dirs.append(r)
        for sub in ("codec", "codecs"):
            d = os.path.join(r, sub)
            if d not in dirs:
                dirs.append(d)
    found = None
    for d in dirs:
        try:
            entries = os.listdir(d)
        except OSError:
            continue
        for name in entries:
            low = name.lower()
            if low.endswith((".dll", ".so", ".dylib", ".exe", ".bin")) and any(pp in low for pp in CODEC_PATTERNS):
                found = name
                break
        if found:
            break
    _codec_cache.update(t=now, val=found)
    return found


class AeroRunner:
    """One AERO session: IQ bridge + SatDump process + the readers around them."""

    def __init__(self, exe, out_dir, sub="auto", on_message=None, on_status=None, on_log=None, popen=None, on_stdc=None,
                 lock_wait=LOCK_WAIT_S, poll=POLL_S):
        self.exe = list(exe) if isinstance(exe, (list, tuple)) else [exe]
        self.out_dir = out_dir
        self.auto = sub not in MODES
        self.mode = sub if sub in MODES else AUTO_ORDER[0]
        self.on_message = on_message or (lambda m: None)
        self.on_stdc = on_stdc or (lambda m: None)
        self.on_status = on_status or (lambda s: None)
        self.on_log = on_log or (lambda t, k="decoder": None)
        self.popen = popen or (lambda args, **kw: subprocess.Popen(args, **kw))
        self.lock_wait, self.poll = lock_wait, poll
        self.bridge = None
        self.proc = None
        self.http_port = 0
        self.run_dir = out_dir
        self.alive = False
        self.seen = set()
        self.frames = 0
        self.messages = 0
        self.kinds = {}                 # frame counts by type: acars / voice / logon / system / other
        self.stats = {}
        self.t_start = 0.0          # when the current SatDump process was launched
        self.t_lock = 0.0           # last time the correlator was locked
        self.locked_once = False
        self.off = None             # (offset_hz, snr_db) of the carrier relative to the VFO
        self._buf = []
        self._buf_n = 0
        self._lock = threading.Lock()
        self._gen = 0
        self._last_offset = None
        self._pieces = {}               # EGC pieces waiting for their whole message (key -> pieces and last time seen)
        self._egc_done = {}             # EGC messages already shown whole (key -> time)
        self._clock = time.monotonic

    # ----------------------------------------------------------------------------------------------------------- life
    def start(self):
        os.makedirs(self.out_dir, exist_ok=True)
        self.bridge = IqBridge(out_rate=RATE, agc_target=AGC)
        self.bridge.tap = self._tap
        self.alive = True
        self.bridge.start()
        self._launch()
        threading.Thread(target=self._loop, name="aero-poll", daemon=True).start()

    def stop(self):
        self.alive = False
        self._kill()
        if self.bridge:
            self.bridge.stop()
            self.bridge = None
        self.on_status({"running": False})

    def feed(self, iq, fs, offset=0.0):
        b = self.bridge
        if not b:
            return
        if self._last_offset is None or abs(offset - self._last_offset) > 2.0:
            self._reset_measure()                 # the cursor moved: what was measured so far refers to the old place
        self._last_offset = offset
        b.feed(iq, fs, offset)

    def _reset_measure(self):
        with self._lock:
            self._buf, self._buf_n = [], 0
        self.off = None

    def measurement(self):
        """(offset_hz, snr_db) of the carrier relative to the VFO, or None."""
        return self.off

    def _kill(self):
        p, self.proc = self.proc, None
        if p:
            try:
                p.terminate()
                p.wait(timeout=4)
            except Exception:  # noqa: BLE001
                try:
                    p.kill()
                except Exception:  # noqa: BLE001
                    swallowed(log, "aero:253")

    def _launch(self):
        self._kill()
        old = self.run_dir if self._gen else None
        if old:
            self._scan_files()                    # last look for messages before the folder is thrown away
            if self.mode == "stdc":
                self._flush_pieces(force=True)
            shutil.rmtree(old, ignore_errors=True)
        m = MODES[self.mode]
        self._gen += 1
        self.run_dir = os.path.join(self.out_dir, f"run{self._gen}")
        os.makedirs(self.run_dir, exist_ok=True)
        self.http_port = _free_port()
        self.stats = {}
        self.t_start = time.time()
        args = self.exe + ["live", m["pipe"], self.run_dir, "--source", "rtltcp", "--ip_address", "127.0.0.1",
                           "--port", str(self.bridge.port), "--samplerate", str(RATE), "--frequency", "1546.1e6",
                           "--gain", "30", "--http_server", f"127.0.0.1:{self.http_port}"]
        self.proc = self.popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        threading.Thread(target=self._read_out, args=(self.proc,), name="aero-out", daemon=True).start()
        self.on_log(f"AERO: SatDump started for {m['name']}")

    def _read_out(self, proc):
        """SatDump's console, minus the chatter: a line per packet and the message text (which AndySDR lists itself)."""
        in_msg = False
        try:
            for raw in iter(proc.stdout.readline, b""):
                line = ANSI.sub("", raw.decode("utf-8", "replace")).strip()
                if not line:
                    continue
                stamped = line.startswith("[")
                if stamped:
                    in_msg = False
                if "(D)" in line or "(T)" in line or (not stamped and in_msg):
                    continue
                if "ACARS message (" in line:
                    in_msg = True                 # the lines that follow are the message text
                    continue
                if "Packet :" in line:
                    continue
                m_lk = LOG_LOCK.search(line)              # some decoders (STD-C) only say their lock in the log
                if m_lk:
                    with self._lock:
                        self.log_lock = (time.time(), m_lk.group(2) == "SYNCED",
                                         float(m_lk.group(1)) / 100 if m_lk.group(1) else None)
                m_sn = LOG_SNR.search(line)
                if m_sn:
                    with self._lock:
                        self.log_snr = (time.time(), float(m_sn.group(1)))
                self.on_log(line)
        except (OSError, ValueError):
            pass

    # ---------------------------------------------------------------------------------------------------- carrier finder
    def _tap(self, iq):
        """Called by the bridge with the 240 kS/s stream (wanted channel at DC): keep about 1.5 s of it."""
        with self._lock:
            self._buf.append(iq.copy())
            self._buf_n += len(iq)
            while self._buf_n > 1.5 * RATE and len(self._buf) > 1:
                self._buf_n -= len(self._buf.pop(0))

    def _measure_offset(self):
        with self._lock:
            data = np.concatenate(self._buf) if self._buf else None
        if data is None:
            self.off = None
            return
        self.off = estimate_offset(data, RATE, MODES[self.mode]["bw"])

    # ------------------------------------------------------------------------------------------------------- the loop
    def _loop(self):
        while self.alive:
            try:
                self._poll_once()
            except Exception as e:  # noqa: BLE001
                log.warning("aero poll: %s", e)
            end = time.time() + self.poll
            while self.alive and time.time() < end:
                time.sleep(0.1)

    def _read_stats(self):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.http_port}/api", timeout=1.5) as r:
                return parse_stats(json.loads(r.read().decode("utf-8", "replace")))
        except Exception:  # noqa: BLE001
            return {}

    def _scan_files(self):
        """Read every message file SatDump has finished, then delete it (AndySDR keeps its own record in the daily CSV)."""
        for path in glob.glob(os.path.join(self.out_dir, "**", "*.json"), recursive=True):
            if path in self.seen:
                continue
            try:
                if time.time() - os.path.getmtime(path) < 0.5:
                    continue                      # still being written
                with open(path, "r", encoding="utf-8") as f:
                    js = json.load(f)
            except (OSError, ValueError):
                continue
            self.frames += 1
            if self.mode != "stdc":
                k = frame_kind(js)
                self.kinds[k] = self.kinds.get(k, 0) + 1
            if self.mode == "stdc":
                part = egc_piece(path) if isinstance(js, dict) else ""
                if part:
                    self._hold_piece(js, part)           # shown inside the whole message, or after a wait if it never comes
                    try:
                        os.remove(path)
                    except OSError:
                        self.seen.add(path)
                    continue
                if isinstance(js, dict) and js.get("pkt_name") == "EGC Message":
                    k = egc_key(js)
                    self._egc_done[k] = self._clock()
                    self._pieces.pop(k, None)             # its pieces are inside this message
                m = convert_stdc(js)
                if m:
                    self.messages += 1
                    self.on_stdc(m)
                elif isinstance(js, dict):
                    # packets with no message text (signalling, bulletin board, station lists...) are not shown yet.
                    # Count them by kind and write the first of each kind to the log, so a "Network info" panel
                    # can be built from what the satellite really sends.
                    name = str(js.get("pkt_name") or js.get("pkt_id") or "unnamed")[:60]
                    self.kinds[name] = self.kinds.get(name, 0) + 1
                    if self.kinds[name] == 1:
                        log.info("STD-C packet kind seen: %s  %s", name, json.dumps(js, default=str)[:900])
                try:
                    os.remove(path)
                except OSError:
                    self.seen.add(path)
                continue
            m = convert_acars(js)
            if m:
                self.messages += 1
                self.on_message(m)
            try:
                os.remove(path)
            except OSError:
                self.seen.add(path)
        if self.mode == "stdc":
            self._flush_pieces()

    def _hold_piece(self, js, part):
        """One raw piece of a long EGC message: keep it until the whole message arrives (then it is dropped)."""
        now = self._clock()
        self._egc_done = {k: t for k, t in self._egc_done.items() if now - t < EGC_DONE_KEEP_S}
        k = egc_key(js)
        if k in self._egc_done:
            return                                        # the whole message was already shown
        slot = self._pieces.setdefault(k, {"js": [], "t": now})
        n = js.get("packet_sequence_number")
        if any(p[1].get("packet_sequence_number") == n and p[0] == part for p in slot["js"]):
            return                                        # the same piece heard twice
        slot["js"].append((part, js))
        slot["t"] = now

    def _flush_pieces(self, force=False):
        """Pieces whose whole message never came (the last piece was lost): after a wait, show what arrived as ONE
        message, in order, and say that it is incomplete."""
        now = self._clock()
        for k in [k for k, v in self._pieces.items() if force or now - v["t"] >= EGC_PIECE_WAIT_S]:
            slot = self._pieces.pop(k)
            ordered = sorted(slot["js"], key=lambda pj: (int(pj[1].get("packet_sequence_number") or 0) * 2 + (pj[0] == "2")))
            base = dict(ordered[-1][1])
            base["message"] = "".join(str(pj[1].get("message") or "") for pj in ordered)
            m = convert_stdc(base)
            if m:
                m["text"] += "\n(Some pieces of this message were not received.)"
                self.messages += 1
                self.on_stdc(m)

    def _poll_once(self):
        st = self._read_stats()
        if st:
            self.stats = st
        self._scan_files()
        self._measure_offset()
        now = time.time()
        ll = getattr(self, "log_lock", None)
        if ll and now - ll[0] < 90 and "lock" not in self.stats:      # the decoder only reports its lock in its log
            self.stats = dict(self.stats, lock=ll[1], **({"ber": ll[2]} if ll[2] is not None else {}))
        ls = getattr(self, "log_snr", None)
        if ls and now - ls[0] < 30 and "snr" not in self.stats:
            self.stats = dict(self.stats, snr=ls[1])
        locked = bool(self.stats.get("lock"))
        if locked:
            self.t_lock = now
            self.locked_once = True
        up = now - self.t_start
        if self.alive and up > ROTATE_S:
            self.on_log("AERO: starting a fresh SatDump session (housekeeping)")
            self._launch()
            return
        if self.auto and self.alive:
            lost = self.locked_once and now - self.t_lock > LOSS_RESUME_S
            if (not locked and up > self.lock_wait and not self.locked_once) or lost:
                self._next_mode(lost)
        self._publish(locked, up)

    def _next_mode(self, lost):
        i = (AUTO_ORDER.index(self.mode) + 1) % len(AUTO_ORDER)
        self.mode = AUTO_ORDER[i]
        self.locked_once = False
        self.on_log(("AERO: lock lost - " if lost else "AERO: no lock yet - ") + f"trying {MODES[self.mode]['name']}")
        self._launch()

    def _publish(self, locked, up):
        m = MODES[self.mode]
        if up < 12 and not self.stats:
            state = "starting"
        elif locked:
            state = "locked"
        elif self.off:
            state = "carrier"                    # a carrier is there, the decoder has not locked to it (yet)
        else:
            state = "searching"
        s = {"running": True, "mode": self.mode, "mode_name": m["name"], "bps": m["bps"], "auto": self.auto, "state": state,
             "lock": locked, "frames": self.frames, "messages": self.messages, "kinds": dict(self.kinds), "up": int(up)}
        codec = voice_codec_present()
        if codec:
            s["codec"] = codec
        for k in ("ber", "snr", "peak_snr", "corr"):
            if k in self.stats:
                s[k] = round(self.stats[k], 3)
        if self.off:
            s["off_hz"], s["off_snr"] = round(self.off[0], 1), round(self.off[1], 1)
        self.on_status(s)
