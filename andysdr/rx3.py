"""Third receiver: a spare RTL-SDR dongle (Andy's second Nooelec, on the discone).  It looks after the VHF/UHF jobs the
RSP2 can no longer do (the RSP2 has only the HF loop and the L-band patch), choosing by itself what to do:

  * meteor-shower peaks (the dates in showers.py, 21:30 for about 7 hours): GRAVES radar pings on 143.049 MHz USB
  * every night 22:45-01:45 UTC (Watnall / Herstmonceux balloon launches about 23:15): weather balloons 400-406 MHz
  * the rest of the time (and always, on the ADS-B job): ADS-B aircraft on 1090 MHz
The meteor and balloon slots only happen on the "showers" job; on ADS-B, VDL2 or Search it does just that job.
(A 406 MHz distress-beacon watch was here until 12 Dec; Andy had it removed.)

Settings: rx3_enabled, rx3_device (e.g. rtlsdr:00000001), rx3_gain (dB), rx3_job, rx3_sondes, rx3_showers.
"""
import datetime as dt
import logging
import threading
import time

import numpy as np
from scipy import signal as sps

from . import devices, rtlshare, showers
from .config import VERSION, exact_step, on_grid
from .dsp import DisplaySpectrum, MeterHold, Receiver, Spectrum, display_bytes
from .radiosonde import RadiosondeDecoder

log = logging.getLogger("andysdr.rx3")

FS = 960000
DECIM = 20                            # 960k -> 48k
SHIFT = 150000                        # tune 150 kHz away so the dongle's DC spike is clear of the signal
BLOCK = FS // 10
GRAVES = 143049000
SONDE_LO, SONDE_HI = 400.05e6, 405.95e6
SONDE_TRY_S = 25                      # listen this long to a candidate before trying the next
MAN_OFFSET = 250000                  # in manual mode, keep the dongle's DC spike 250 kHz off the channel you listen to
MAN_KEEP_MIN, MAN_KEEP_MAX = 40000, 400000   # a new channel this far from the dongle's centre is tuned without retuning it
MAN_HOP = 50000                      # stepping across the DC spike: the dongle is recentred so the channel lands just past it
MAN_EDGE = 360000                    # stepping off the end of the picture: it flips so the channel lands near the far side
MAN_STEP_MAX = 300000                # a move this small (or less) counts as stepping/scrolling, a bigger one as a jump
SCAN_MARGIN = 10.0     # dB above the learned noise floor before the scanner stops
STALL_SECS = 4.0       # no samples from the dongle for this long = a stalled USB read: close and reopen it
RTL_MIN_HZ, RTL_MAX_HZ = 24e6, 1766e6   # what the discone's R820T can tune (this receiver has no direct sampling)
SCAN_MAXPARK = 60.0    # s - a stop longer than this is treated as a stuck carrier
SPEC_MIN_DB, SPEC_MAX_DB = -40, 60   # waterfall colour range (RTL power scale)
FS_WIDE = 2400000                    # ADS-B needs a wide stream (1090 MHz); also the "Wide" view when you tune by hand (28 Dec)
ADSB_FREQ = 1090000000
VDL2_DEFAULT = 136975000             # the UK's busiest VDL2 / ACARS channel
NAMES = {"sonde": "weather balloons 400-406 MHz",
         "meteor": "meteor pings (GRAVES 143.049 MHz)", "manual": "manual radio (you are tuning it)",
         "adsb": "ADS-B aircraft (1090 MHz)", "vdl2": "VDL2 / ACARS aircraft (136.975 MHz)", "scan": "scanning for active signals",
         "ais": "AIS ships (161.975 + 162.025 MHz)"}
MAN_FREQS = {"WFM": 99000000, "NFM": 145500000, "AM": 127000000, "USB": 144300000, "LSB": 3700000, "CW": 10140000}
SCAN_RESUME_S = 5.0         # a search holding on a digital channel carries on after this long quiet (scanner "delay")
AUTO_HOLD_S = 45.0          # a decoder Auto started is kept at least this long before Auto may swap it for another
HF_ONLY_DECODERS = ("sstv", "wefax", "ft8", "wspr", "rtty", "morse")   # Auto never starts these above 30 MHz
MAN_MODES = ("WFM", "NFM", "AM", "USB", "LSB", "CW", "DIG", "DIG25")   # every mode the manual radio can demodulate
# decoders the discone can run by itself, alongside whatever the main (L-band) receiver is decoding
# TETRA and TETRAPOL added 13 Dec: Auto ID named a TETRA carrier on 453.700 MHz but the discone could not decode it
DISCONE_DECODERS = ("dsd", "tetra", "tetrapol", "pager", "data", "acars", "sonde", "morse", "ft8", "wspr", "rtty", "wefax", "sstv", "meshsdr", "funcube", "satpkt")
LORA_OFFSET = 268000                 # MeshCore 869.618 this far above the centre: Meshtastic on 869.525 fits in the same stream, and the DC
                                     # spike (869.350) is outside both
DEC_MODE = {"meshsdr": "DIG", "funcube": "DIG", "satpkt": "DIG25", "dsd": "DIG", "tetra": "DIG25", "tetrapol": "DIG", "pager": "NFM", "data": "NFM", "acars": "AM", "sonde": "NFM"}   # the mode a decoder needs
JOBS = ("adsb", "showers", "vdl2", "ais", "scan")   # what Receiver 3 does when you are not driving it by hand
OLD_JOBS = {"auto": "adsb"}                 # "auto" was the 406 MHz beacon watch (+ showers), removed 12 Dec


def adsb_on_rsp2_only(s):
    """True when ADS-B is set to run on the RSP2 only: the discone then never takes the aircraft job (19 Dec)."""
    return str(s.get("adsb_rx", "") or "") == "rsp2"


def adsb_on_dongle(s):
    """True when ADS-B is set to run on the dedicated ADS-B dongle (Receiver 5, 19 Dec)."""
    return str(s.get("adsb_rx", "") or "") == "dongle"


def discone_skips_adsb(s):
    """The discone never takes the aircraft job when ADS-B is set to the RSP2 only or to the ADS-B dongle."""
    return str(s.get("adsb_rx", "") or "") in ("rsp2", "dongle")


def job_of(s):
    j = str(s.get("rx3_job", "adsb") or "adsb")
    j = OLD_JOBS.get(j, j)
    j = j if j in JOBS else "adsb"
    return "vdl2" if j == "adsb" and discone_skips_adsb(s) else j     # ADS-B on the RSP2 / its own dongle: the discone listens for VDL2 aircraft data instead


def shower_now(now=None):
    """The meteor-shower peak running at this moment (UTC), or None."""
    t = dt.datetime.utcfromtimestamp(now or time.time())
    for j in showers.upcoming(t.date() - dt.timedelta(days=2)):
        try:
            h, m = (int(x) for x in j["start"].split(":"))
            start = dt.datetime.fromisoformat(j["date"]).replace(hour=h, minute=m)
        except (ValueError, KeyError):
            continue
        if start <= t < start + dt.timedelta(minutes=int(j.get("duration", 0))):
            return j
    return None


def wanted_mode(s, now=None):
    """What the third receiver should be doing at this moment (UTC)."""
    now = now or time.time()
    job = job_of(s)
    if job != "showers":
        return job
    if s.get("rx3_showers", True) and shower_now(now):
        return "meteor"
    if s.get("rx3_sondes", False):
        t = time.gmtime(now)
        mins = t.tm_hour * 60 + t.tm_min
        if mins >= 22 * 60 + 45 or mins < 1 * 60 + 45:
            return "sonde"
    return "vdl2" if discone_skips_adsb(s) else "adsb"   # between showers and balloons: aircraft (VDL2 when ADS-B is on the RSP2 / its own dongle)



def plan_memory_windows(freqs, fs=FS):
    """Memory SCAN (20 Dec): group memory channels into the fewest dongle windows, so one FFT checks every channel in a
    window.  Returns [(centre_hz, [channel freqs])].  A channel must sit inside the usable part of the window and not on
    the dongle's DC spike, so the centre is nudged where a channel would land on it."""
    half = fs * 0.42 - 6000.0
    span = 2 * half - 80000.0
    fl = sorted({int(f) for f in freqs})
    out, i = [], 0
    while i < len(fl):
        j = i
        while j + 1 < len(fl) and fl[j + 1] - fl[i] <= span:
            j += 1
        grp = fl[i:j + 1]
        mid = (grp[0] + grp[-1]) / 2.0
        centre = mid
        for d in (0, 40000, -40000, 80000, -80000):
            c = mid + d
            if all(abs(f - c) <= half for f in grp) and all(abs(f - c) > 20000 for f in grp):
                centre = c
                break
        out.append((int(centre), grp))
        i = j + 1
    return out


# "Stop only for" (Andy, 24 Dec: "any way of scanning for a particular signal"): what each Auto ID answer could be.
SCAN_WANTS = ("dmr", "nxdn", "p25", "pager", "analogue")
SCAN_WANT_NAMES = {"dmr": "DMR", "nxdn": "NXDN", "p25": "P25", "pager": "pagers", "analogue": "analogue voice"}
KIND_TYPES = {"DMR": {"dmr"}, "P25 / DMR": {"dmr", "p25"}, "Digital 4FSK": {"dmr", "p25"}, "NXDN / dPMR": {"nxdn"},
              "Pager": {"pager"}, "FM voice": {"analogue"}, "AM voice": {"analogue"}, "SSB voice": {"analogue"}}
WANT_ID_S = 5.0             # a stop that Auto ID cannot name in this long is not what you asked for
WANT_CONFIRM_S = 15.0       # "DMR or P25": the decoder gets this long to say which
WANT_NEAR_HZ = 9000
HOLD_DROP_DB = 8.0          # a held channel this far below its own strongest level has gone quiet, whatever the squelch says
WANT_SKIP_S = 60.0          # a signal of another type is left alone this long, then looked at again


def want_verdict(want, sig, parked_s):
    """Is a stop the kind of signal you asked for?  'yes', 'no', or 'wait' while Auto ID is still working it out."""
    if not want:
        return "yes"
    if sig and sig.get("stable"):
        return "yes" if KIND_TYPES.get(sig.get("kind"), set()) & set(want) else "no"
    return "no" if parked_s > WANT_ID_S else "wait"


def scan_window_hits(x, fs, centre, chans, bw=10000.0, margin=SCAN_MARGIN, floor_from="channels"):
    """Look at every channel in one dongle window at once (one FFT) instead of tuning each in turn.
    Returns (hits, floor_db): hits = [(freq, dB above the window's median channel)] for channels at least
    ``margin`` dB up, strongest first.  ~0.2 s a window instead of 0.3 s a channel (12 Dec)."""
    if not len(chans) or len(x) < 1024:
        return [], None
    n = len(x)
    w = np.hanning(n).astype(np.float32)
    p = np.abs(np.fft.fftshift(np.fft.fft(x * w))) ** 2
    f = centre + (np.arange(n) - n // 2) * (fs / n)
    cs = np.concatenate(([0.0], np.cumsum(p)))
    ch = np.asarray(chans, dtype=float)
    a = np.searchsorted(f, ch - bw / 2)
    b = np.searchsorted(f, ch + bw / 2)
    b = np.maximum(b, a + 1)
    pw = (cs[b] - cs[a]) / (b - a)
    db = 10 * np.log10(pw + 1e-20)
    if floor_from == "spectrum":                  # a few memory channels in a window: the noise floor is the whole spectrum's, not theirs
        floor = float(10 * np.log10(np.median(p) / 0.693 + 1e-20))   # median of noise power bins is ln2 of their mean
    else:
        floor = float(np.median(db))
    rel = db - floor
    idx = np.nonzero(rel >= margin)[0]
    hits = sorted(((int(ch[i]), round(float(rel[i]), 1)) for i in idx), key=lambda h: -h[1])
    return hits, floor

SHARE_WATCH_S = 15.0                # how often the idle check runs
SHARE_IDLE_S = 600                  # nobody connected for 10 minutes: the shared dongle goes back to AndySDR (21 Dec)


class Rx3:
    _dec_lock = threading.RLock()              # (also set per receiver in __init__; this covers test doubles)

    def __init__(self, radio):
        self.radio = radio
        self.s = radio.s
        self._dec_lock = threading.RLock()     # your decoder button and Auto ID take turns (see decoder_start)
        self.dev = None
        self.thread = None
        self.run = False
        self.error = ""
        self.level = None
        self.mode = None
        self.detail = ""
        self.discard = 0
        self.target = 0
        self.scan = None
        self.sdec = None
        self.sonde_frames = 0
        self.pings = 0
        self._found = ([], 0.0)
        # manual radio (tune / waterfall / listen)
        self.manual = False
        self.want_audio = False
        self.m_freq = 99000000
        self.m_mode = "WFM"
        self._restore_manual()           # back on the channel you were listening to before a restart / update (12 Dec)
        # the gain you set by hand, kept over restarts (13 Dec: it started at 50 / the job's gain each time; above ~30 dB
        # the discone's dongle gets worse, Andy keeps it at 28-30). None = follow the auto gain.
        try:
            g0 = self.s.get("rx3_m_gain", 29.0) if hasattr(getattr(self, "s", None), "get") else 29.0
            self.m_gain = None if g0 in (None, "", "auto") else max(0.0, min(50.0, float(g0)))
        except (TypeError, ValueError):
            self.m_gain = 29.0
        self.m_sq = -60.0
        self.m_level = None
        self.mrx = None
        self.mspec = None
        self._retune = False
        # aircraft jobs
        self.vdec = None                 # VDL2 decoder when that job is on
        self.aisdec = None               # AIS decoder when that job is on
        self.ais_msgs = 0
        self.adsb_on = False
        self.msgs = 0                    # ACARS messages seen via VDL2 on this receiver
        self.fs = FS
        self.share = None                # rtlshare.RtlShare while the dongle is lent to SDR++ / SDR# on another PC
        self.share_error = ""

    # ---------------------------------------------------------------- settings / devices
    def cfg(self):
        s = self.s
        return {"enabled": bool(s.get("rx3_enabled", False)), "device": str(s.get("rx3_device", "") or ""),
                "gain": float(s.get("rx3_gain", 40.0)), "sondes": bool(s.get("rx3_sondes", False)),
                "showers": bool(s.get("rx3_showers", True)), "job": job_of(s),
                "scan_lo": float(s.get("rx3_scan_lo", 144.0e6)), "scan_hi": float(s.get("rx3_scan_hi", 146.0e6)),
                "scan_step": float(s.get("rx3_scan_step", 12500.0)), "scan_sq": float(s.get("rx3_scan_sq", -45.0)),
                "scan_mode": str(s.get("rx3_scan_mode", "NFM")),
                "scan_want": [w for w in SCAN_WANTS if w in (s.get("rx3_scan_want") or [])],     # stop only for these; empty = any signal
                "scan_src": "memory" if s.get("rx3_scan_src") == "memory" else "range",   # a frequency range, or the memory banks (20 Dec)
                "passes": bool(s.get("rx3_passes", False)), "pass_gain": float(s.get("rx3_pass_gain", 40.0)),
                "pass_max_el": float(s.get("rx3_pass_max_el", 45)),
                "wide": bool(s.get("rx3_wide", False)),          # tuning by hand: 2.4 MHz of the band on screen, not 0.96
                "share": bool(s.get("rx3_share", False)), "share_port": int(s.get("rx3_share_port", rtlshare.DEFAULT_PORT) or rtlshare.DEFAULT_PORT)}

    def configure(self, **kw):
        if kw and set(kw) <= {"scan_sq"}:               # the squelch slider: change it live, no dongle restart (12 Dec)
            self.s["rx3_scan_sq"] = max(-120.0, min(0.0, float(kw["scan_sq"])))
            self.s.save()
            if getattr(self, "mrx", None) is not None and self.status().get("mode") == "scan":
                self.mrx.squelch_db = self.s["rx3_scan_sq"]
            self._push()
            return
        if "wide" in kw:                                 # the running receiver changes over by itself: no dongle restart
            self.s["rx3_wide"] = bool(kw.pop("wide"))
            if not kw:
                self.s.save()
                self._push()
                return
        if "scan_want" in kw:
            ticked = kw.pop("scan_want") or []
            self.s["rx3_scan_want"] = [w for w in SCAN_WANTS if w in ticked]
            self.scan_skip = {}                          # what was passed over before may be wanted now
            if not kw:                                   # takes effect at the next stop, no dongle restart
                self.s.save()
                self._push()
                return
        if "enabled" in kw:
            self.s["rx3_enabled"] = bool(kw["enabled"])
        if "device" in kw:
            self.s["rx3_device"] = str(kw["device"] or "")
        if "gain" in kw:
            self.s["rx3_gain"] = max(0.0, min(50.0, float(kw["gain"])))
            if self.dev is not None and not self.manual:
                try:
                    self.dev.set_gain(self.s["rx3_gain"])
                except Exception:   # noqa: BLE001
                    pass
        if kw.get("scan_src") == "memory" and kw.get("job") == "scan" and not self.memory_scan_channels():
            raise ValueError("No memory channels above 30 MHz to scan - import or store some first (banks that are switched off are skipped)")
        if kw.get("job") == "back":
            # ending a search: back to the job the discone had before it (13 Dec: STOP always went to ADS-B, so the
            # Meteor-showers job - GRAVES at 21:30 - would not have run after an evening airband search)
            prev = self.s.get("rx3_job_prev")
            kw["job"] = prev if prev in JOBS and prev not in ("scan", "ais") else "adsb"
        if "job" in kw and kw["job"] in JOBS:
            old = self.s.get("rx3_job")
            if kw["job"] in ("scan", "ais") and old in JOBS and old not in ("scan", "ais"):
                self.s["rx3_job_prev"] = old
            self.s["rx3_job"] = kw["job"]
        for k, lo, hi in (("scan_lo", 24e6, 1700e6), ("scan_hi", 24e6, 1700e6), ("scan_step", 1000, 500000), ("scan_sq", -120, 0)):
            if k in kw:
                self.s["rx3_" + k] = max(lo, min(hi, float(kw[k])))
        if "scan_mode" in kw and kw["scan_mode"] in ("NFM", "FM", "AM", "WFM"):
            self.s["rx3_scan_mode"] = kw["scan_mode"]
        if kw.get("scan_src") == "memory":
            self.s["rx3_scan_src"] = "memory"
        elif kw.get("scan_src") == "range" or kw.get("job") == "scan":
            self.s["rx3_scan_src"] = "range"                 # SRCH started the search: a range, not the memory banks
        for k in ("sondes", "showers", "passes"):
            if k in kw:
                self.s["rx3_" + k] = bool(kw[k])
        if "share" in kw:
            self.s["rx3_share"] = bool(kw["share"])
        if "share_port" in kw:
            self.s["rx3_share_port"] = max(1024, min(65535, int(kw["share_port"])))
        if "pass_gain" in kw:
            self.s["rx3_pass_gain"] = max(0.0, min(50.0, float(kw["pass_gain"])))
        if "pass_max_el" in kw:
            self.s["rx3_pass_max_el"] = max(0.0, min(90.0, float(kw["pass_max_el"])))
        self.s.save()
        self.restart()

    def _scan_mode(self):
        """The demodulator the search is using: the stopped memory channel's own mode, else the range's."""
        m = getattr(self, "scan_mode_now", None) if getattr(self, "scan_mem", False) else None
        return m or self.cfg()["scan_mode"]

    def memory_scan_channels(self):
        """[(freq, mode, name)] of the memory channels the discone can scan: enabled banks, no lockout, 24 MHz and up."""
        mem = getattr(self.radio, "memory", None)
        if mem is None:
            return []
        out, seen = [], set()
        for _b, _ch, e in mem.scan_list():
            try:
                f = int(e["freq"])
            except (KeyError, TypeError, ValueError):
                continue
            if not RTL_MIN_HZ <= f <= RTL_MAX_HZ or f in seen:
                continue
            seen.add(f)
            m = str(e.get("mode") or "NFM").upper()
            out.append((f, m if m in ("NFM", "FM", "AM", "WFM") else ("AM" if m == "AM" else "NFM"), str(e.get("name") or "")))
        return out

    def key(self):
        return self.cfg()["device"] if self.run else None

    # ---------------------------------------------------------------- its own decoders (remaster stage 4)
    def _dec(self):
        """This receiver's own decoder manager - made on first use, wired to the same logs and tabs as the main one."""
        if getattr(self, "decoders", None) is None:
            from .decoders import DecoderManager
            r = self.radio
            d = DecoderManager(r.s, r._emit, tag="rx3")
            main = getattr(r, "decoders", None)
            for a in ("proplog", "stationlog", "datalink", "space", "packets", "rigctl", "on_ft8_heard"):
                if main is not None and hasattr(main, a):
                    setattr(d, a, getattr(main, a))
            d.meshsdr = getattr(r, "meshsdr", None)
            d.freq_fn = lambda: self.m_freq
            d.job_fn = lambda: None
            d.dial_fn = lambda: self.m_freq
            d.rate_fn = lambda: self.fs
            if getattr(r, "pager", None) is not None:
                d.on_pager = lambda line: r.pager.add_line(line, self.m_freq, "Discone")
            if getattr(r, "lastheard", None) is not None:
                def heard(line):
                    self._want_line(line)
                    r.lastheard.feed(line, rx="discone", freq=self.m_freq)
                d.on_dsd_line = heard
            else:
                d.on_dsd_line = self._want_line
            d.aprs = getattr(r, "aprs", None)            # packets heard by the discone show in the APRS tab
            self.decoders = d
        return self.decoders

    def decoder_active(self):
        d = getattr(self, "decoders", None)
        return d.active if d is not None else None

    def decoder_start(self, dec_id, sub="auto", auto=False):
        """Start a decoder on the discone. Returns False when Auto ID's start is skipped because you chose one.

        14 Dec 2026, 453.200 MHz: NXDN chosen by hand was replaced by Auto ID's DSD "auto" within a second. Auto ID
        decides on the radio thread, the button arrives on the server thread: Auto checked "is a decoder of yours
        running?" (no), the button started NXDN, then Auto's start replaced it and marked it as Auto's own. Now both
        go through one lock, and Auto checks again inside it."""
        with self._dec_lock:
            if auto:
                a = getattr(self, "auto", None)
                d = getattr(self, "decoders", None)
                if a is not None and d is not None and d.active and not a.get("owned"):
                    return False                         # you picked this decoder: Auto leaves it alone
            self._decoder_start(dec_id, sub, auto)
            if auto and getattr(self, "auto", None) is not None:
                self.auto["owned"], self.auto["t_started"] = True, time.time()
            return True

    def _decoder_start(self, dec_id, sub="auto", auto=False):
        if dec_id not in DISCONE_DECODERS:
            raise ValueError(f"{dec_id} cannot run on the discone receiver")
        main = getattr(self.radio, "decoders", None)
        if dec_id == "dsd" and main is not None and main.active == "dsd":
            raise ValueError("The digital voice decoder is already running on the L-band receiver - stop it there first")
        if dec_id == "meshsdr":
            if main is not None and main.active == "meshsdr":
                raise ValueError("MeshCore is already running on the RSP2 - stop it there first")
            self.radio.meshsdr.watch = True
            self.m_freq = int(self.radio.meshsdr.cfg()["freq"])
        d = getattr(self, "decoders", None)
        if d is not None and d.active == dec_id and (dec_id != "dsd" or (getattr(d, "sub", None) or "auto") == (sub or "auto")):
            # pressing the decoder that is already running restarted it - DMR on 167.925 restarted 4 times in 15 s
            # (13 Dec) and each restart drops a moment of the call. Same decoder, same type: leave it running.
            if not auto and getattr(self, "auto", None) is not None:
                self.auto["owned"] = False
            self._push()
            return
        if dec_id in DEC_MODE:
            self.m_mode = DEC_MODE[dec_id]
        elif dec_id == "sstv" and self.m_freq > 30e6:
            self.m_mode = "NFM"                          # the ISS and 2 m: FM (it went to USB, which is right on HF only)
        elif dec_id in ("ft8", "wspr", "rtty", "wefax", "sstv") and self.m_mode not in ("USB", "LSB"):
            self.m_mode = "USB"
        self.manual = True                               # a decoder needs the receiver parked on one frequency
        self._retune = True
        self._dec().start(dec_id, sub)
        if dec_id == "meshsdr":
            self._retune = True                          # again, now that the decoder is on: it wants the dongle centred its own way
        if not auto and getattr(self, "auto", None) is not None:
            self.auto["owned"] = False                   # your choice: Auto ID will not swap or stop it
            self._kept().on(dec_id, self.m_freq)
        self._log(f"Receiver 3: {dec_id} decoder started on {self.m_freq / 1e6:.4f} MHz {self.m_mode}")
        self._push()

    def _restart_dec(self, dec_id, sub):
        try:
            if self.manual and not self.decoder_active():
                self.decoder_start(dec_id, sub)
        except Exception as e:                           # noqa: BLE001
            log.warning("rx3: could not restart the %s decoder after the restart: %s", dec_id, e)

    def _kept(self):
        if getattr(self, "kept_off", None) is None:
            from .autodetect import KeptOff
            self.kept_off = KeptOff()
        return self.kept_off

    def decoder_off(self):
        """OFF or "Turn off" pressed: stop the decoder, and Auto ID leaves it off on this channel."""
        dec = self.decoder_active()
        if dec:
            self._kept().off(dec, self.m_freq)
        self.decoder_stop()

    def decoder_stop(self):
        d = getattr(self, "decoders", None)
        if d is not None and d.active:
            d.stop()
            self._log("Receiver 3: decoder stopped")
        self._push()

    # ---------------------------------------------------------------- manual radio controls
    @property
    def want_audio(self):
        """True when the discone should make sound: asked for explicitly, or a screen that is viewing the discone has its
        sound on. Before, this was one flag that leaving manual tuning (and a few decoder / ADS-B / zombie changes) switched
        off - and nothing but a change of view or a restart switched it on again, so the discone stayed silent with AUDIO ON
        lit (20 Dec: no sound on a DMR channel and on Radio 1)."""
        if getattr(self, "_want_audio", False):
            return True
        fn = getattr(self, "listeners_fn", None)
        try:
            return bool(fn and fn())
        except Exception:                                # noqa: BLE001
            return False

    @want_audio.setter
    def want_audio(self, v):
        self._want_audio = bool(v)

    def manual_on(self, on):
        self.manual = bool(on)
        if not self.manual:
            self._cap_end("the discone left manual tuning")
            if getattr(self, "rec", None) is not None:
                self.record(False)
            if self.cfg()["job"] != "scan":          # a search plays its stops: leaving hand-tuning used to mute it (12 Dec)
                self.want_audio = False
            d = getattr(self, "decoders", None)
            if d is not None and d.active:
                d.stop()
        self._push()

    def centre_signal(self):
        """The Centre button on the discone: move the tuning onto the nearest signal (see centre.py)."""
        from . import centre
        say = lambda lvl, text: self.radio._emit("event", {"level": lvl, "text": "Discone – " + text})
        if not self.manual or not self.run:
            say("warn", "Centre: tune it to a frequency by hand first")
            return
        if (self.decoder_active() or "") in centre.FIXED:
            say("warn", "Centre: the decoder that is running needs this exact frequency – stop it first")
            return

        def moved(off, db, freq):
            if not self.manual or int(self.m_freq) != freq:
                return
            if off is not None and abs(off) >= 5:
                self.manual_tune(freq=int(round(freq + off)), mode=self.m_mode)
            say(*centre.words(off, db, freq))
        self._centre_job = centre.Job(self.m_freq, self.m_mode, self.mrx.bandwidth(), self.center - self.m_freq, moved)

    def manual_tune(self, freq=None, mode=None):
        self.touched = time.time()                       # someone is at the controls: AO-73 waits (ISS pictures do not)
        self._auto_hold = 0.0                            # tuned (or HOLD pressed) by hand: stay here
        mode = (mode or "").upper()
        if mode == "FM":
            mode = "NFM"
        if mode in MAN_MODES:                            # was MAN_FREQS: DIG / DIG25 / FM were silently ignored
            self.m_mode = mode
        if freq is not None:
            f = int(freq)
            lo = self._min_hz()
            if not lo <= f <= RTL_MAX_HZ:
                # the R820T cannot tune it - asking it to used to wedge the receiver (e.g. stuck on 0.059 MHz CW)
                log.warning("rx3: refused tune to %.4f MHz - outside the discone dongle's range", f / 1e6)
                self._log(f"Receiver 3: {f / 1e6:.4f} MHz is outside what the discone dongle can tune "
                          f"({lo / 1e6:g}–{RTL_MAX_HZ / 1e6:.0f} MHz)")
            else:
                self.m_freq = f
                if not mode:                             # no mode given: don't keep one that cannot suit this frequency
                    if self.m_mode == "WFM" and not 87.5e6 <= f <= 108e6:
                        self.m_mode = "NFM"              # (12 Dec: a PMR channel was being heard as broadcast FM)
                    elif 108e6 <= f < 137e6 and self.m_mode in ("NFM", "FM", "WFM"):
                        self.m_mode = "AM"               # airband
                    elif 87.5e6 <= f <= 108e6 and self.m_mode in ("NFM", "FM", "AM"):
                        self.m_mode = "WFM"
        elif mode and (not self.m_freq or (mode == "WFM" and not 87.5e6 <= self.m_freq <= 108e6)):
            # a MODE button changes the mode only - it used to jump to that mode's default frequency (12 Dec). The one
            # jump kept: WFM chosen outside the broadcast band goes to 99 MHz, as broadcast FM is all WFM is for
            f = MAN_FREQS.get(mode)
            if f is not None and self._min_hz() <= f <= RTL_MAX_HZ:
                self.m_freq = f
        self.manual = True
        self._auto_reset()
        self._retune = True
        self._push()

    # ---------------------------------------------------------------- CAPTURE: keep an unknown signal for identification
    def _cap_feed(self, x, out):
        """Every block: keep the last PRE_S seconds in memory, and feed a capture that is running."""
        try:
            from . import unknowns as U
            ring = getattr(self, "_pre", None)
            if ring is None:
                ring = self._pre = U.Ring(U.PRE_S)
            fs = getattr(self, "fs", FS)
            key = (int(self.center), int(fs))
            if getattr(self, "_pre_key", None) != key:
                ring.clear()                             # a retune: older blocks are on another centre frequency
                self._pre_key = key
            iq, pcm, dur = U.to_cu8(x), U.to_pcm(out["audio"]), len(x) / float(fs)
            cap = getattr(self, "_cap", None)
            if cap is not None:
                if (cap.centre, cap.fs) != key:
                    self._cap_end("the dongle was retuned")
                elif not cap.add(iq, pcm, dur):
                    self._cap_end("")
            ring.add(iq, pcm, dur)
        except Exception:                                # noqa: BLE001
            log.exception("rx3 capture")

    def _cap_end(self, why):
        cap = getattr(self, "_cap", None)
        self._cap = None
        if cap is None:
            return
        cap.close(why)
        self._log(f"Receiver 3: captured {cap.meta['freq_hz'] / 1e6:.4f} MHz ({cap.meta['pre_s'] + cap.meta['post_s']:.0f} s)"
                  + (f" - stopped early: {why}" if why else ""))

        def done(brief):
            try:
                self.radio._emit("unknown_added", brief)
                self.radio._emit("event", {"level": "info", "text":
                                           f"Captured {brief['freq_hz'] / 1e6:.4f} MHz - see the UNKNOWN SIGNALS tab"})
            except Exception:                            # noqa: BLE001
                pass
        cap.finish(done)
        self._push()

    def capture_unknown(self):
        """CAPTURE: save the last 10 s and the next 20 s of this signal (raw radio data, sound and notes)."""
        from . import unknowns as U
        if getattr(self, "_cap", None) is not None:
            raise ValueError("Already capturing - wait for it to finish")
        ring = getattr(self, "_pre", None)
        if not self.manual or self.mrx is None or ring is None or not ring.q:
            raise ValueError("Tune the discone to the signal first (it has to be playing on the screen), then press Capture")
        if not U.free_ok():
            raise ValueError("Less than 500 MB free on the PC's disk - clear some space first")
        d = getattr(self, "decoders", None)
        sig = dict(getattr(self, "signal", None) or {})
        meta = {"freq_hz": int(self.m_freq), "mode": self.m_mode, "bw_hz": self._bw_now(), "level_db": self.level,
                "m_level_db": self.m_level, "gain": self.m_gain, "auto": {k: v for k, v in sig.items() if v is not None},
                "decoder": (d.active if d is not None else None), "decoder_sub": (getattr(d, "sub", None) if d is not None else None),
                "version": VERSION}
        self._cap = U.Capture(meta, ring.snapshot(), getattr(self, "fs", FS), int(self.center))
        self._log(f"Receiver 3: capturing {self.m_freq / 1e6:.4f} MHz - the last {self._cap.meta['pre_s']:.0f} s and the next {U.POST_S:.0f} s")
        self._push()

    def record(self, on):
        """REC while viewing the discone: its own sound to a WAV in the recordings folder (it recorded the RSP2, 12 Dec)."""
        import os
        import wave
        from .config import data_dir, exact_step, on_grid
        rec = getattr(self, "rec", None)
        if on and rec is None:
            if not self.manual:
                raise ValueError("Tune the discone to a frequency first - REC records what you are listening to")
            d = os.path.join(data_dir(), "recordings")
            os.makedirs(d, exist_ok=True)
            path = os.path.join(d, time.strftime("audio_%Y%m%d_%H%M%S_") + f"{self.m_freq / 1e6:.4f}MHz_discone.wav")
            w = wave.open(path, "wb")
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(48000)
            self.rec = w
            self._log(f"Receiver 3: recording to {path}")
        elif not on and rec is not None:
            self.rec = None
            try:
                rec.close()
            except Exception:                            # noqa: BLE001
                pass
            self._log("Receiver 3: recording stopped")
        self._push()

    def _lockouts(self):
        lo = self.s.get("rx3_scan_lockouts") or []
        return lo if isinstance(lo, list) else []

    def scan_request(self, what):
        """SKIP ("skip") or L/O ("lockout") on the discone's search; the scan loop acts on it at its next block."""
        if self.status().get("mode") != "scan" or self.manual:
            raise ValueError("SKIP and L/O work while the discone is searching")
        self._scan_req = what

    def scan_lockouts_clear(self):
        self.s["rx3_scan_lockouts"] = []
        self.s.save()

    def _min_hz(self):
        """24 MHz on the usual R820T dongles; 0.5 MHz when this receiver's dongle is an RTL-SDR Blog V4 (HF upconverter)."""
        from .devices import rtl_min_hz
        return rtl_min_hz(self.dev) if self.dev is not None else RTL_MIN_HZ

    def set_live_gain(self, g):
        """The RF GAIN knob while the discone is viewed. Manual radio: its own gain. A job (ADS-B, scan, ...): the job's
        gain, applied straight to the dongle and remembered - without restarting the job (configure() would)."""
        if self.manual:
            self.manual_set(gain=g)
            return
        g = max(0.0, min(50.0, float(g)))
        if self.s.get("rx3_gain") == g:
            return
        self.s["rx3_gain"] = g
        try:
            self.s.save()
        except Exception:                                # noqa: BLE001
            log.exception("settings not saved")
        if self.dev is not None:
            try:
                self.dev.set_gain(g)
            except Exception:                            # noqa: BLE001
                pass
        self._push()

    def manual_set(self, **kw):
        if "gain" in kw:
            g = kw["gain"]
            g = None if g in (None, "", "auto") else max(0.0, min(50.0, float(g)))
            if g != self.m_gain:                         # the same gain again must not retune (it drops samples)
                self.m_gain = g
                self._retune = True          # re-apply the new gain to the dongle next block (manual mode never did this - the knob did nothing)
                try:
                    self.s["rx3_m_gain"] = "auto" if g is None else g      # remembered for the next start
                    self.s.save()
                except Exception:                        # noqa: BLE001
                    pass
        if "squelch" in kw:
            self.m_sq = max(-120.0, min(0.0, float(kw["squelch"])))
            if self.mrx:
                self.mrx.squelch_db = self.m_sq
        if "mode" in kw and kw["mode"]:
            self.manual_tune(mode=kw["mode"])
        if "audio" in kw:
            self.want_audio = bool(kw["audio"])
        self._push()

    def candidates(self, force=False):
        found, when = self._found
        if self.dev is None and (force or time.time() - when > 30):
            try:
                found = list(devices.list_rtl_native())
            except Exception as e:                       # noqa: BLE001
                log.warning("rx3: looking for dongles: %s", e)
                found = []
            self._found = (found, time.time())
        rx2 = getattr(self.radio, "satrx", None)
        taken = {getattr(getattr(self.radio, "dev", None), "key", None)}
        if rx2 is not None:
            taken.add(rx2.cfg()["device"])
        for nm in ("rx4", "rx5"):
            rxn = getattr(self.radio, nm, None)
            if rxn is not None and rxn.cfg()["enabled"]:
                taken.add(rxn.cfg()["device"])
        tidx = {getattr(d, "index", None) for d in found if d.key in taken} - {None}      # also hide the other twin of a dongle already in use
        return [d for d in found if d.key not in taken and getattr(d, "index", None) not in tidx]

    # ---------------------------------------------------------------- running
    def _on_iss(self):
        """The receiver that has borrowed this dongle for an ISS picture pass, or None."""
        r = getattr(getattr(self, "radio", None), "issrx", None)
        return r if r is not None and r.busy() else None

    def restart(self):
        with self.__dict__.setdefault("_restart_lock", threading.RLock()):      # one at a time: the minute's retry and the end of a pass can meet
            self._restart()

    def _restart(self):
        if self._on_iss() is not None:                   # the dongle is on an ISS pass: the scheduler restarts this afterwards
            self._push()
            return
        self.stop()
        c = self.cfg()
        if not c["enabled"] or not c["device"]:
            self._push()
            return
        d = next((x for x in self.candidates(True) if x.key == c["device"]), None)
        if d is None:
            self.error = "the discone dongle was not found (plugged in? its own serial?)"
            self._push()
            return
        if c["share"]:
            self._share_begin(d, c["share_port"])
            return
        self.dev = d
        self.run = True
        self.thread = threading.Thread(target=self._loop, name="rx3", daemon=True)
        self.thread.start()

    # ---------------------------------------------------------------- lending the dongle to SDR++ / SDR# (21 Dec)
    def _share_begin(self, d, port):
        """The Discone's dongle becomes an rtl_tcp server for programs on other PCs.  AndySDR's own Discone receiver is
        stopped meanwhile (a dongle can only be opened by one program), and goes back by itself when nobody is using it."""
        self.share_error = ""
        sh = rtlshare.RtlShare(d, port, on_state=self._push)
        try:
            sh.start()
        except Exception as e:                       # noqa: BLE001
            self.share_error = str(e)
            self.s["rx3_share"] = False              # fall back to the normal Discone, never leave it dead
            self.s.save()
            log.warning("rx3: network share did not start: %s", e)
            self._push()
            self.restart()
            return
        self.share = sh
        self.share_t = threading.Timer(SHARE_WATCH_S, self._share_watch)
        self.share_t.daemon = True
        self.share_t.start()
        self._log(f"Receiver 3: the discone dongle is shared on the network (port {port}) - AndySDR's own discone jobs are paused")
        self._push()

    def _share_watch(self):
        """Every 15 s: if nobody has used the shared dongle for SHARE_IDLE_S, hand it back to AndySDR."""
        sh = self.share
        if sh is None or not sh.run:
            return
        if not sh.client and time.time() - sh.idle_since >= SHARE_IDLE_S:
            self._log("Receiver 3: nobody used the shared discone for 10 minutes - handed back to AndySDR")
            self.s["rx3_share"] = False
            self.s.save()
            threading.Thread(target=self.restart, name="rx3-unshare", daemon=True).start()
            return
        self.share_t = threading.Timer(SHARE_WATCH_S, self._share_watch)
        self.share_t.daemon = True
        self.share_t.start()

    def _share_end(self):
        t = getattr(self, "share_t", None)
        if t is not None:
            t.cancel()
        self.share_t = None
        sh, self.share = self.share, None
        if sh is not None:
            try:
                sh.stop()
            except Exception:                        # noqa: BLE001
                pass

    def stop(self):
        self._share_end()
        self.run = False
        self._ping_close()
        if self.adsb_on:
            try:
                self.radio.adsb.stop()
            except Exception:                            # noqa: BLE001
                pass
            self.adsb_on = False
        self.vdec = None
        self.fs = FS
        t = self.thread
        if t is not None and t is not threading.current_thread():
            t.join(3)
        self.thread = None
        if self.dev is not None:
            try:
                self.dev.close()
            except Exception:                            # noqa: BLE001
                pass
        self.dev = None

    shutdown = stop

    def _tune(self, f):
        """Put frequency f at 0 Hz of the 48k output (the dongle sits SHIFT above it)."""
        self.target = int(f)
        self.center = int(self.target + SHIFT)
        self.dev.set_center(self.center)
        self.discard = 3

    def _loop(self):
        dev = self.dev
        if hasattr(dev, "_stream_start"):
            # The plain reader (rtlsdr_read_sync) has no timeout: one lost USB transfer and it blocks for ever, freezing this
            # whole loop - level, waterfall, tuning, mode, even the stall watchdog below. That is what kept wedging the discone.
            # The async reader gives up after 0.5 s and can always be cancelled, so the watchdog can reopen the dongle.
            dev.async_read = True
            dev.sync_fallback = False
        try:
            dev.set_sample_rate(FS)
            dev.set_center(ADSB_FREQ)
            dev.open()
            dev.set_gain(self.cfg()["gain"])
            self.error = ""
        except Exception as e:                           # noqa: BLE001
            self.error = f"could not open the dongle: {e}"
            self.run = False
            self._push()
            return
        self.mode = None
        taps = {bw: sps.firwin(161, bw, fs=FS).astype(np.complex64) for bw in (8000, 18000)}
        bw = 18000
        zi = np.zeros(160, np.complex64)
        self.wspec = Spectrum(2048)
        self.dspec = DisplaySpectrum()
        self._wf_t = 0.0
        n0 = 0
        last_push = last_mode = 0.0
        quiet = time.time()
        self._reopen_fails = 0
        self._reopen_t = 0.0
        while self.run:
            now = time.time()
            # Stall watchdog, for EVERY mode. Manual / ADS-B / scan used to skip the only "no samples" check, so when the
            # dongle's USB read stalled they just spun on empty reads for ever: level frozen, no waterfall, tuning and
            # mode changes never taking. Now: no samples for STALL_SECS -> close and reopen the dongle and carry on.
            ls = getattr(dev, "last_sample_t", 0.0) or 0.0
            if ls > self._reopen_t:
                self._reopen_fails = 0                   # samples are flowing (again)
            if ls and now - ls > STALL_SECS * (1 + min(self._reopen_fails, 8)):   # back off if reopening is not helping
                self._reopen_fails += 1
                ok = self._reopen(dev)
                self._reopen_t = time.time()             # after open() stamped last_sample_t, so only a real read clears it
                quiet = time.time()
                self._push()
                if not ok:
                    break
                continue
            want = "manual" if self.manual else wanted_mode(self.s, now)
            if want != self.mode or (now - last_mode > 30 and not self.manual):
                last_mode = now
                if want != self.mode:
                    self._begin(want)
                    bw = 18000 if want == "vdl2" else 8000
                    zi = np.zeros(160, np.complex64)
            if self.mode == "manual":
                self._manual_block(dev)
                continue
            if self.mode == "adsb":
                self._adsb_block(dev)
                continue
            if self.mode == "scan":
                self._scan_block(dev)
                continue
            if self.mode == "ais":
                self._ais_block(dev)
                continue
            if self.mode == "sonde":
                self._sonde_step(now)
            try:
                x = dev.read(BLOCK)
            except Exception as e:                       # noqa: BLE001
                log.warning("rx3 read: %s", e)
                x = np.zeros(0, np.complex64)
            if not len(x):
                if not ls and time.time() - quiet > 5:   # a dongle that does not report last_sample_t: the old give-up
                    self.error = "the discone dongle stopped delivering samples"
                    break
                time.sleep(0.05)                         # otherwise the stall watchdog above reopens it
                continue
            quiet = time.time()
            if self.discard > 0:
                self.discard -= 1
                continue
            self.level = round(float(10 * np.log10(np.mean(np.abs(x) ** 2) + 1e-12)), 1)
            self._emit_wf(x, self.center, self.target)
            if self.mode == "sonde" and self.scan is not None:
                self._sonde_spectrum(x)
                continue
            t = (np.arange(len(x)) + n0 % FS) / FS          # 150 kHz is whole cycles per second
            n0 += len(x)
            y = x * np.exp(2j * np.pi * SHIFT * t).astype(np.complex64)
            y, zi = sps.lfilter(taps[bw], 1.0, y, zi=zi)
            y = y[(DECIM - (n0 - len(x)) % DECIM) % DECIM::DECIM].astype(np.complex64)
            try:
                self._feed(y)
            except Exception:                            # noqa: BLE001
                log.exception("rx3 decode")
            if time.time() - last_push > 5:
                last_push = time.time()
                self._push()
        try:
            dev.close()
        except Exception:                                # noqa: BLE001
            pass
        self.run = False
        self._push()

    # ---------------------------------------------------------------- manual radio
    def _reopen(self, dev):
        """The dongle has stopped delivering samples (a stalled USB read - these RTL dongles do it now and then).
        Close it and open it again: open() puts the sample rate, centre frequency and AGC back and resets the
        transfer buffer. Then put the gain back and carry on with the same job - the job is NOT restarted, so an
        ADS-B decoder is not started twice and a manual frequency / mode is kept."""
        stale = time.time() - (getattr(dev, "last_sample_t", 0.0) or 0.0)
        log.warning("rx3: no samples from the discone dongle for %.0f s - reopening it (attempt %d)",
                    stale, self._reopen_fails)
        self._log("Receiver 3: the dongle stopped streaming - reopening it")
        try:
            dev.close()
        except Exception:                                # noqa: BLE001
            pass
        time.sleep(0.5)
        try:
            dev.open()
            g = getattr(dev, "gain", None)
            if g is not None:
                dev.set_gain(float(g))
        except Exception as e:                           # noqa: BLE001
            self.error = f"the discone dongle stopped and could not be reopened: {e}"
            log.warning("rx3 reopen failed: %s", e)
            return False
        self.error = ""
        self.discard = 3
        self.reopens = getattr(self, "reopens", 0) + 1
        return True

    def _manual_begin(self, dev):
        rd = getattr(self, "_restore_dec", None)
        if rd and rd[0] in DISCONE_DECODERS:
            self._restore_dec = None
            threading.Timer(1.5, lambda: self._restart_dec(*rd)).start()
        self.scan = None
        self._set_fs(self._man_fs())
        self.mrx = Receiver(self.fs)
        self.mrx.bw_lookup = self._bw_for                # the width you chose for each mode (13 Dec: RSP2 only before)
        self.mrx.set_mode(self.m_mode if self.m_mode in MAN_MODES else "NFM")
        self.mrx.set_bandwidth(self._bw_for(self.mrx.mode))
        self.mrx.squelch_db = self.m_sq
        self.mspec = Spectrum(8192 if self.fs == FS_WIDE else 4096)     # about the same detail per MHz
        self.meter, self.m_meter, self._meter_t = MeterHold(), None, 0.0
        self._man_last_f = None                          # a fresh start is a jump, not a step
        self._man_apply_tune(dev)
        self._man_push = 0.0
        self.detail = f"{self.m_freq / 1e6:.4f} MHz {self.m_mode}"
        self._log(f"Receiver 3: manual radio on {self.m_freq / 1e6:.4f} MHz {self.m_mode}")

    def _man_fs(self):
        """The dongle's rate while you tune by hand. "Wide" shows 2.4 MHz of the band instead of 0.96. MeshCore keeps the
        narrow stream its decoder was built on, and so does a search's short stop on a signal (no rate change each stop)."""
        d = getattr(self, "decoders", None)
        if (d is not None and getattr(d, "active", None) == "meshsdr") or getattr(self, "_auto_hold", 0.0):
            return FS
        return FS_WIDE if self.cfg().get("wide") else FS

    def _man_apply_tune(self, dev):
        d = getattr(self, "decoders", None)
        if d is not None:
            d.dsd_floor = None                           # a new channel has its own noise floor
        if getattr(self, "rds", None) is not None and int(self.m_freq) != getattr(self, "_rds_f", None):
            self.rds.reset()                             # a new station: forget the old name and text
        self._rds_f = int(self.m_freq)
        lora = d is not None and getattr(d, "active", None) == "meshsdr"
        if lora and abs(int(self.m_freq) - self.radio.meshsdr.cfg()["freq"]) > 100000:
            d.stop()                                     # tuned away from the MeshCore channel
            log.info("rx3: tuned to %.4f MHz, so MeshCore listening stopped", self.m_freq / 1e6)
            lora = False
        # A channel still inside the stream the dongle is already giving (and clear of its DC spike) is tuned in
        # software: nothing to retune, no samples thrown away. Every step used to retune the dongle and drop the next
        # 0.3 s, so stepping or turning the wheel froze the waterfall and the sound until you stopped (12 Dec).
        k = getattr(self, "fs", FS) / FS                 # a wide stream has more room either side
        keep_max, edge = MAN_KEEP_MAX * k, int(MAN_EDGE * k)
        want = int(self.radio.meshsdr.cfg()["freq"]) if lora else int(self.m_freq)      # LoRa: the dongle stays put on a nudge
        off = want - int(getattr(self, "center", 0) or 0)
        same = (getattr(self, "_man_dev", None) is dev and getattr(dev, "center", None) == getattr(self, "center", None)
                and self.mrx is not None and getattr(self, "_man_mrx", None) is self.mrx)
        moved = not (same and (MAN_KEEP_MIN <= abs(off) <= keep_max if not lora else 200000 <= off <= 340000))
        last = getattr(self, "_man_last_f", None)
        self._man_last_f = int(self.m_freq)
        step = 0 if last is None else int(self.m_freq) - last
        if moved:
            if lora:
                new_off = LORA_OFFSET
            elif step and abs(step) <= MAN_STEP_MAX:
                # Scrolling/stepping along: keep the channel travelling across the WHOLE picture. Recentring with the
                # channel always 250 kHz below the centre let the marker use only the left half (20 Dec: "it only uses
                # about half"). Going up it now hops over the DC spike to just above it, and at the far end flips to
                # near the left edge; going down it is the mirror image.
                up = step > 0
                if same and abs(off) < MAN_KEEP_MIN:
                    new_off = MAN_HOP if up else -MAN_HOP
                else:
                    new_off = -edge if up else edge
            else:
                new_off = -MAN_OFFSET                    # a jump or a fresh start: the channel sits 250 kHz below the centre
            self.center = int(want - new_off)
            dev.set_center(self.center)
            self._man_dev, self._man_mrx = dev, self.mrx
        if self.mrx and self.mrx.mode != self.m_mode:
            self.mrx.set_mode(self.m_mode)
        g = self.m_gain if self.m_gain is not None else self.cfg()["gain"]
        if moved or g != getattr(self, "_man_gain", None):
            try:
                dev.set_gain(float(g))
            except Exception:                            # noqa: BLE001
                pass
            self._man_gain = g
            self.discard = 3
        self._retune = False

    def _manual_block(self, dev):
        if self.mrx is None or self.fs != self._man_fs():     # the second: Wide was switched, or MeshCore started / stopped
            self._manual_begin(dev)
        if self._retune:
            self._man_apply_tune(dev)
            self.detail = f"{self.m_freq / 1e6:.4f} MHz {self.m_mode}"
        try:
            x = dev.read(self.fs // 10)
        except Exception as e:                           # noqa: BLE001
            log.warning("rx3 manual read: %s", e)
            time.sleep(0.05)
            return
        if not len(x):
            time.sleep(0.05)
            return
        if self.discard > 0:
            self.discard -= 1
            return
        self.level = round(float(10 * np.log10(np.mean(np.abs(x) ** 2) + 1e-12)), 1)
        now = time.time()
        ld = getattr(self, "decoders", None)
        if ld is not None and getattr(ld, "active", None) == "meshsdr":
            # LoRa is decoded from the raw stream, always at its own channel: nudging the dial used to drag the listener
            # off frequency with it, deaf but still saying "Listening" (27 Dec, a whole night)
            ld.feed_iq(x, self.fs, self.radio.meshsdr.cfg()["freq"] - self.center)
        if True:
            # one waterfall row per 50 ms of samples, however big the block the dongle hands over (~20 a second). It
            # used to be two rows per block at most every 70 ms - the async reader's bigger blocks made that ~10 a
            # second, a jerky waterfall next to the RSP2's 20 (12 Dec)
            self._man_push = now
            k = max(1, int(round(len(x) / (self.fs * 0.05))))
            for part in np.array_split(x, k):
                db = self.mspec.process(part, alpha=0.5)
                if db is not None:
                    zp = getattr(self.radio, "zombies", None)
                    if zp is not None and zp.session is not None:        # listening for a zombie satellite: look for its carrier
                        try:
                            zp.probe(db, self.center, self.fs, zp.session["freq"])
                        except Exception:                            # noqa: BLE001
                            log.exception("zombie probe")
                    q = self._wf_bytes(db)
                    self.radio._emit("spectrum3", {"center": self.center, "fs": self.fs, "freq": self.m_freq,
                                                   "data": q.tobytes(), "min": SPEC_MIN_DB, "max": SPEC_MAX_DB, **self._fine(part)})
        out = self.mrx.process(x.astype(np.complex64), self.m_freq - self.center)
        try:
            self._auto_feed(out)                         # Auto ID on the discone too (12 Dec - it only ran on the RSP2)
        except Exception:                                # noqa: BLE001
            log.exception("rx3 auto-identify")
        cj = getattr(self, "_centre_job", None)
        if cj is not None and cj.feed(out["iq240"], self.m_freq, (self.mspec.avg, self.center, self.fs)):
            self._centre_job = None
        self.m_level = round(float(out["level_db"]), 1)
        # the signal meter on the screen. It used to move only every 3 s, and once more each time the squelch was touched,
        # so moving the squelch looked as if it changed the signal (24 Dec)
        self.m_meter = self.meter.feed(self.m_level, now)
        if now - self._meter_t >= 0.2:
            self._meter_t = now
            self.radio._emit("rx3_level", {"level": self.m_meter})
        self._cap_feed(x, out)                           # the "unknown signal" pre-roll and CAPTURE
        self._scan_hold_check(out)
        if self.m_mode == "WFM" and out.get("mpx") is not None:      # RDS: station name and radio text (88-108 MHz)
            try:
                if getattr(self, "rds", None) is None:
                    from .rds import RdsDecoder
                    self.rds = RdsDecoder()
                if self.rds.feed(out["mpx"]) and time.time() - getattr(self, "_rds_push", 0) > 1.0:
                    self._rds_push = time.time()
                    self._push()
            except Exception:                            # noqa: BLE001
                log.exception("rx3 rds")
        d = getattr(self, "decoders", None)
        if d is not None and d.active:                   # this receiver's own decoder gets every block
            try:
                d.feed(out)
            except Exception:                            # noqa: BLE001
                log.exception("rx3 decoder")
            self._note_dsd_lock(d)
        if self.want_audio or getattr(self, "rec", None) is not None:
            audio = out["audio"]
            mute = self.s.get("mute_digital_audio", True)
            active = d.active if d is not None else None
            if active in ("dsd", "tetra", "tetrapol", "pager", "data") and mute and not self._analogue_through(out, d, active):
                audio = np.zeros_like(audio)             # no coded noise while a digital decoder runs
            da = getattr(d, "dsd_audio", None) if d is not None else None
            if active == "dsd" and da is not None:
                # the decoded voice from DSD-FME: the discone used to play only the raw digital signal ("tones"),
                # the voice came back from the decoder and was never played (12 Dec)
                v = da.take(len(audio))
                if v is not None:
                    audio = v * float(self.s.get("dsd_voice_gain", 1.0)) + (0 if mute else audio)
            pcm = np.clip(audio * 32767, -32767, 32767).astype("<i2").tobytes()
            if self.want_audio:
                self.radio._emit("audio3", pcm)
            rec = getattr(self, "rec", None)
            if rec is not None:
                try:
                    rec.writeframes(pcm)
                except Exception:                        # noqa: BLE001
                    log.exception("rx3 recording")
                    self.rec = None

    ANALOGUE_AFTER_S = 0.6   # an open squelch with no digital sync for this long = an FM signal: let it be heard
    DIGITAL_HOLD_S = 2.0     # ... unless digital was locked this recently (the gap between DMR bursts / overs)

    def _analogue_through(self, out, d, active):
        """True when the channel carries FM speech, not digital: with the DMR decoder running, the FM audio was muted
        always, so analogue repeaters and FM users were silent (13 Dec, 70 cm repeaters). Like a scanner's mixed mode:
        squelch open, and DSD-FME has found no sync for a moment -> the FM audio plays; a sync mutes it again."""
        if active != "dsd":
            return False
        now = time.time()
        if not out.get("squelch_open"):
            self._ana_t0 = None
            return False
        if now - float(getattr(d, "dsd_sync_t", 0.0) or 0.0) < self.DIGITAL_HOLD_S:
            self._ana_t0 = None
            return False
        t0 = getattr(self, "_ana_t0", None)
        if t0 is None:
            self._ana_t0 = now
            return False
        return now - t0 >= self.ANALOGUE_AFTER_S

    def _wf_bytes(self, db):
        """dB -> 0..255 for the waterfall. The colour scale follows the noise floor: the fixed -40..60 dB scale painted
        the whole waterfall black when the floor sat below -40 dB (ADS-B on 2.4 MHz, or a low gain) - a flat line
        that looked like a lock-up (8 Dec)."""
        ok = np.isfinite(db)
        fl = float(np.percentile(db[ok], 20)) if ok.any() else SPEC_MIN_DB
        w = getattr(self, "_wlo", None)
        self._wlo = fl - 6.0 if w is None else 0.9 * w + 0.1 * (fl - 6.0)
        lo = min(self._wlo, SPEC_MIN_DB)
        return np.clip((np.nan_to_num(db, nan=lo) - lo) / (SPEC_MAX_DB - lo) * 255, 0, 255).astype(np.uint8)

    def _fine(self, x):
        """The fine waterfall row, only when a screen is watching this receiver. Call after _wf_bytes (same scale)."""
        if "discone" not in getattr(self.radio, "fine_views", ()):
            return {}
        db = self.dspec.process(x)
        return {} if db is None else {"fine": display_bytes(db, min(self._wlo, SPEC_MIN_DB), SPEC_MAX_DB)}

    def _emit_wf(self, x, center, freq):
        if getattr(self, "wspec", None) is None or time.time() - self._wf_t < 0.045:      # up to ~20 rows a second
            return
        self._wf_t = time.time()
        db = self.wspec.process(x, alpha=0.5)
        if db is None:
            return
        q = self._wf_bytes(db)
        self.radio._emit("spectrum3", {"center": int(center), "fs": int(self.fs), "freq": int(freq),
                                       "data": q.tobytes(), "min": SPEC_MIN_DB, "max": SPEC_MAX_DB, **self._fine(x)})

    def _set_fs(self, fs):
        if self.fs != fs:
            self.fs = fs
            try:
                self.dev.set_sample_rate(fs)
            except Exception:                            # noqa: BLE001
                log.exception("rx3 set_sample_rate")

    # ---------------------------------------------------------------- the auto jobs
    def _begin(self, m):
        old = self.mode
        if old == "adsb" and m != "adsb":                # leaving ADS-B: hand the shared decoder back
            try:
                self.radio.adsb.stop()
            except Exception:                            # noqa: BLE001
                pass
            self.adsb_on = False
        if old == "vdl2" and m != "vdl2":
            self.vdec = None
        if old == "ais" and m != "ais":
            self.aisdec = None
        if old == "meteor" and m != "meteor":
            self._ping_close()                           # the night's meteor replay is finished
        self.mode = m
        self.scan = None
        if m == "adsb":
            self._set_fs(FS_WIDE)
            self.dev.set_center(ADSB_FREQ)               # 1090 MHz direct; the demod handles the DC centre
            self.discard = 4
            try:
                self.radio.adsb.start()
                self.adsb_on = True
            except Exception:                            # noqa: BLE001
                self.error = "could not start the ADS-B decoder"
            self.detail = "1090 MHz – aircraft positions on the ADS-B map"
            self._log("Receiver 3: ADS-B aircraft watch on 1090 MHz")
            self._push()
            return
        self._set_fs(self._man_fs() if m == "manual" else FS)
        if m == "scan":
            c = self.cfg()
            self.mrx = Receiver(FS)
            self.mrx.set_mode(c["scan_mode"] if c["scan_mode"] in ("WFM", "NFM", "AM", "FM") else "NFM")
            self.mrx.squelch_db = c["scan_sq"]
            st = exact_step(c["scan_step"])              # 8.33 kHz = 25000/3 exactly; the channel grid, not lo + n x 8330
            first = on_grid(c["scan_lo"], st)
            if first < c["scan_lo"]:
                first = int(round(first + st))
            n = max(0, int((c["scan_hi"] - first) // st))
            self.scan_centres = [int(round(first + k * st)) for k in range(n + 1)] or [int(c["scan_lo"])]
            self.scan_i = 0
            self.scan_parked = False
            self.scan_hold = 0.0
            back = getattr(self, "_resume_from", None)    # coming back from a hold: carry on from there, keep the hits
            self._resume_from = None
            if not back:
                self.scan_hits = []
            half = FS * 0.42                              # usable half-width of one window (edges roll off)
            step = 2 * half - 50000
            self.scan_windows = [float(c) for c in np.arange(c["scan_lo"] + half - 25000, c["scan_hi"] + half, step)] \
                or [float(c["scan_lo"])]
            self.scan_mem, self.scan_names, self.scan_modes, self.scan_mode_now = False, {}, {}, None
            if c["scan_src"] == "memory":                 # the memory banks, not a range (20 Dec)
                chs = self.memory_scan_channels()
                if chs:
                    plan = plan_memory_windows([f for f, _m, _n in chs])
                    self.scan_mem = True
                    self.scan_centres = [f for _c, g in plan for f in g]
                    self.scan_windows = [float(cc) for cc, _g in plan]
                    self.scan_names = {f: n for f, _m, n in chs}
                    self.scan_modes = {f: m for f, m, _n in chs}
            self.scan_wi = 0
            self.scan_pass = 0
            if back:
                nxt = [i for i, w in enumerate(self.scan_windows) if w - half > back]
                self.scan_wi = nxt[0] if nxt else 0
            self.scan_freq = self.scan_centres[0]
            self._win_tune()
            if self.scan_mem:
                self.detail = f"memory scan: {len(self.scan_centres)} channels"
                self._log(f"Receiver 3: scanning {len(self.scan_centres)} memory channels in {len(self.scan_windows)} windows")
            else:
                self.detail = f"{c['scan_lo']/1e6:.3f}-{c['scan_hi']/1e6:.3f} MHz {c['scan_mode']}"
                self._log(f"Receiver 3: scanning {c['scan_lo']/1e6:.3f}-{c['scan_hi']/1e6:.3f} MHz")
            self._push()
            return
        if m == "vdl2":
            from .vdl2 import Vdl2Decoder
            self.vdec = Vdl2Decoder(on_message=self._acars, on_status=lambda st: None)
            self._tune(VDL2_DEFAULT)
            self.detail = f"{VDL2_DEFAULT / 1e6:.3f} MHz – ACARS in the Aircraft Text tab"
            self._log(f"Receiver 3: VDL2 / ACARS on {VDL2_DEFAULT / 1e6:.3f} MHz")
            self._push()
            return
        if m == "ais":
            from .ais import AisDecoder, AIS_CENTRE
            self.aisdec = AisDecoder(self._ais_msg, centre=AIS_CENTRE)
            self._set_fs(FS)
            self.target, self.center = 162000000, AIS_CENTRE
            self.dev.set_center(AIS_CENTRE)
            self.discard = 3
            self._ais_t = 0.0
            self.detail = "161.975 + 162.025 MHz - ships in the AIS tab"
            self._log("Receiver 3: AIS ships on 161.975 + 162.025 MHz")
            self._push()
            return
        if m == "manual":
            self.mrx = None                              # built on first manual block
            self.detail = f"{self.m_freq / 1e6:.4f} MHz {self.m_mode}"
            self._push()
            return
        self.mrx = None
        if m == "meteor":
            self._tune(GRAVES)
            self.usb = sps.firwin(201, 1500, fs=48000) * np.exp(2j * np.pi * 1500 * np.arange(201) / 48000)
            self.usb_zi = np.zeros(200, np.complex128)
            try:
                self.radio.meteors.reset_audio()
            except Exception:                            # noqa: BLE001
                pass
            j = shower_now()
            self.detail = "143.049 MHz USB" + (f" – {j['name'].split(':')[1].split('(')[0].strip()}" if j else "")
        else:
            self.sdec = None
            self.cands = []
            self.try_t = 0.0
            self._sonde_scan_start()
        self._log(f"Receiver 3: {NAMES[m]}")
        self._push()

    def _scan_tune(self):
        self.center = int(self.scan_freq + MAN_OFFSET)
        self.dev.set_center(self.center)
        self.discard = 2

    def _win_tune(self):
        """Tune the next whole window (every channel in it is checked at once)."""
        wins = self.scan_windows
        off = (FS * 0.42 - 25000) if (self.scan_pass % 2 and not getattr(self, "scan_mem", False)) else 0.0   # every other range sweep shifted, so the DC gap moves
        self.center = int(wins[self.scan_wi] + off)
        self.dev.set_center(self.center)
        self.scan_freq = int(self.center)
        self.discard = 1

    def _scan_next(self):
        if getattr(self, "scan_windows", None):
            self.scan_wi += 1
            if self.scan_wi >= len(self.scan_windows):
                self.scan_wi = 0
                self.scan_pass += 1
            self._win_tune()
            return
        self.scan_i = (self.scan_i + 1) % len(self.scan_centres)
        self.scan_freq = self.scan_centres[self.scan_i]
        self._scan_tune()

    def _scan_block(self, dev):
        try:
            x = dev.read(BLOCK)
        except Exception as e:                           # noqa: BLE001
            log.warning("rx3 scan read: %s", e)
            time.sleep(0.05)
            return
        if not len(x) or self.discard > 0:
            if self.discard > 0:
                self.discard -= 1
            else:
                time.sleep(0.02)
            return
        self.level = round(float(10 * np.log10(np.mean(np.abs(x) ** 2) + 1e-12)), 1)
        now = time.time()
        sweeping = not self.scan_parked and getattr(self, "scan_windows", None)
        if not sweeping or now - getattr(self, "_sweep_wf", 0.0) > 1.0:
            # the sweep moves 0.8 MHz every 0.2 s: drawing each one made the waterfall a jumble. While sweeping it
            # gets one row a second; on a stop it is drawn as normal (12 Dec)
            self._sweep_wf = now
            self._emit_wf(x, self.center, self.scan_freq)
        if sweeping:
            self._scan_window(x, now)
            return
        out = self.mrx.process(x.astype(np.complex64), self.scan_freq - self.center)
        lv = float(out["level_db"])
        if self.scan_parked and getattr(self, "scan_floor", None) is None:
            self.scan_floor = lv - getattr(self, "_park_rel", SCAN_MARGIN)   # the window said how far up it is
        if not self.scan_parked:                         # learn the noise floor from the channels it steps over
            fl = getattr(self, "scan_floor", None)
            self.scan_floor = lv if fl is None else (fl + 0.3 * (lv - fl) if lv < fl else fl + 0.02 * (lv - fl))
        floor = getattr(self, "scan_floor", lv)
        # a signal must clear the squelch AND stand well above the noise floor, so a high gain cannot jam it open
        open_ = lv > self.cfg()["scan_sq"] and lv > floor + SCAN_MARGIN
        skip = getattr(self, "scan_skip", {})
        req, self._scan_req = getattr(self, "_scan_req", None), None
        if req:                                          # SKIP / L/O pressed while viewing the discone (12 Dec)
            f = int(self.scan_freq)
            if req == "lockout":
                lo = self._lockouts()
                if f not in lo:
                    lo.append(f)
                    self.s["rx3_scan_lockouts"] = sorted(lo)
                    self.s.save()
                self._log(f"Receiver 3 scan: {f/1e6:.4f} MHz locked out")
            else:
                skip[f] = now + 20
                self.scan_skip = skip
                self._log(f"Receiver 3 scan: skipped {f/1e6:.4f} MHz (ignored for 20 s)")
            self.scan_parked = False
            self._scan_next()
            self._push()
            return
        if self.scan_parked and now - getattr(self, "scan_since", now) > SCAN_MAXPARK:
            skip[self.scan_freq] = now + 300             # a carrier that never goes away: skip it for 5 minutes
            self.scan_skip = skip
            self._log(f"Receiver 3 scan: {self.scan_freq/1e6:.4f} MHz stays on - skipping it for 5 minutes")
            self.scan_parked = False
            self._scan_next()
            return
        if not self.scan_parked and (skip.get(self.scan_freq, 0) > now or int(self.scan_freq) in self._lockouts()):
            self._scan_next()
            return
        if self.scan_parked:
            try:
                self._auto_feed(out, freq=self.scan_freq, label_only=True)   # ID the stop
            except Exception:                            # noqa: BLE001
                log.exception("rx3 auto-identify (search)")
            want = self._want()
            since = getattr(self, "scan_since", now)
            v = "yes" if getattr(self, "_want_ok", None) == since else want_verdict(want, getattr(self, "signal", None), now - since)
            if v == "yes":
                self._want_ok = since                    # accepted once: an odd second later on does not cut it off
            if v == "no":
                self._want_reject(self.scan_freq, now)
                self.scan_parked = False
                self._scan_next()
                self._push()
                return
            if v == "wait":                              # silent while it checks; a signal that has gone is let go sooner
                self.detail = f"checking {self.scan_freq/1e6:.4f} MHz for {self._want_text(want)}"
                if open_:
                    self.scan_hold = now
                elif now - self.scan_hold > 2.5:
                    self.scan_hits = [h for h in self.scan_hits if h["t"] != self.scan_since]
                    self.scan_parked = False
                    self._scan_next()
                return
            if self._scan_autohold():                    # digital: hold here and decode it (Andy, 13 Dec)
                return
            self.detail = f"STOP {self.scan_freq/1e6:.4f} MHz ({out['level_db']:.0f} dB)"
            if self.want_audio:
                pcm = np.clip(out["audio"] * 32767, -32767, 32767).astype("<i2").tobytes()
                self.radio._emit("audio3", pcm)
            if open_:
                self.scan_hold = now
            elif now - self.scan_hold > 2.5:             # signal gone: resume scanning
                self.scan_parked = False
                self._scan_next()
        else:
            if open_:
                self.scan_parked = True
                self.scan_hold = now
                self.scan_since = now
                self.scan_freq = int(self.scan_freq)
                self.scan_hits = ([{"freq": self.scan_freq, "t": now, "db": round(out["level_db"], 1)}] + self.scan_hits)[:30]
                self.detail = f"STOP {self.scan_freq/1e6:.4f} MHz"
                self._log(f"Receiver 3 scan: signal on {self.scan_freq/1e6:.4f} MHz ({out['level_db']:.0f} dB)")
            else:
                self.detail = f"scanning {self.scan_freq/1e6:.4f} MHz"
                self._scan_next()
        if now - getattr(self, "_spush", 0) > 2:
            self._spush = now
            self._push()

    # ---------------------------------------------------------------- "Stop only for"
    def _want(self):
        """The signal types the search stops for (none = any). Needs Auto ID, which does not run on wide FM."""
        w = self.cfg().get("scan_want")
        return w if w and self.s.get("auto_identify", True) and self._scan_mode() != "WFM" else []

    @staticmethod
    def _want_text(want):
        return " / ".join(SCAN_WANT_NAMES[w] for w in want)

    def _want_reject(self, freq, now, what=None):
        """Not the type asked for: off the list of finds, and passed over for a minute."""
        f = int(freq)
        skip = dict(getattr(self, "scan_skip", {}))
        skip[f] = now + WANT_SKIP_S
        if not getattr(self, "scan_mem", False):         # a 5 or 6.25 kHz step meets the same signal again next door
            for c in getattr(self, "scan_centres", None) or []:
                if abs(c - f) <= WANT_NEAR_HZ:
                    skip[int(c)] = now + WANT_SKIP_S
        self.scan_skip = skip
        self.scan_hits = [h for h in getattr(self, "scan_hits", []) if int(h["freq"]) != f]
        what = what or (getattr(self, "signal", None) or {}).get("label") or "not identified"
        self._log(f"Receiver 3 search: {f / 1e6:.4f} MHz passed over ({what})")

    def _want_line(self, line):
        """A clean line from the voice decoder names the system it is really locked to."""
        from .lastheard import RE_SYNC
        m = RE_SYNC.search(line)
        if m and "err" not in line.lower():
            self._want_seen = (getattr(self, "_want_seen", []) + [(time.time(), m.group(1).lower())])[-12:]

    def _want_hold_ok(self, now):
        """While the search holds to decode: is it still the type asked for, now the decoder has had a look?"""
        want = self._want()
        d = getattr(self, "decoders", None)
        if not want or d is None or d.active != "dsd":
            return True
        t0 = getattr(self, "_auto_hold", 0.0)
        seen = [k for t, k in list(getattr(self, "_want_seen", [])) if t >= t0]
        if len(seen) >= 4:
            top = max(set(seen), key=seen.count)
            if top not in want:
                self._want_reject(self.m_freq, now, top.upper())
                return False
            return True
        unsure = KIND_TYPES.get(getattr(self, "_hold_kind", ""), set()) - set(want)
        if unsure and now - t0 > WANT_CONFIRM_S:
            self._want_reject(self.m_freq, now, "could not confirm it")
            return False
        return True

    def _scan_window(self, x, now):
        req, self._scan_req = getattr(self, "_scan_req", None), None   # SKIP between stops: nothing to skip
        skip = getattr(self, "scan_skip", {})
        lock = set(self._lockouts())
        half = FS * 0.42
        chans = [f for f in self.scan_centres
                 if abs(f - self.center) <= half - 6000 and abs(f - self.center) > 15000
                 and f not in lock and skip.get(f, 0) <= now]
        hits, _ = scan_window_hits(x.astype(np.complex64), FS, self.center, chans, floor_from="spectrum" if getattr(self, "scan_mem", False) else "channels")
        if hits:
            f, rel = hits[0]
            self.scan_freq = int(f)
            if getattr(self, "scan_mem", False):          # the channel's own mode and name
                self.scan_mode_now = self.scan_modes.get(int(f), "NFM")
                try:
                    self.mrx.set_mode(self.scan_mode_now)
                except Exception:                         # noqa: BLE001
                    log.exception("rx3 memory scan: mode")
            self.scan_parked = True
            self.scan_hold = self.scan_since = now
            self._park_rel = rel
            self.scan_floor = None
            self._auto_reset()
            self._scan_tune()                            # park: tune it properly (channel 250 kHz off the DC spike)
            self.scan_hits = ([{"freq": self.scan_freq, "t": now, "db": rel}] + self.scan_hits)[:30]
            nm = getattr(self, "scan_names", {}).get(int(f), "") if getattr(self, "scan_mem", False) else ""
            self.detail = f"STOP {self.scan_freq/1e6:.4f} MHz" + (f" {nm}" if nm else "")
            self._log(f"Receiver 3 scan: signal on {self.scan_freq/1e6:.4f} MHz" + (f" ({nm})" if nm else "") + f" ({rel:.0f} dB up)")
            self._push()
            return
        c = self.cfg()
        self.detail = f"memory scan: {len(self.scan_centres)} channels" if getattr(self, "scan_mem", False) else f"scanning {c['scan_lo']/1e6:.3f}-{c['scan_hi']/1e6:.3f} MHz"
        if self._want():
            self.detail += f" for {self._want_text(self._want())}"
        self._scan_next()
        if now - getattr(self, "_spush", 0) > 2:
            self._spush = now
            self._push()

    def _adsb_block(self, dev):
        try:
            x = dev.read(BLOCK)
        except Exception as e:                           # noqa: BLE001
            log.warning("rx3 adsb read: %s", e)
            time.sleep(0.05)
            return
        if not len(x):
            time.sleep(0.02)
            return
        if self.discard > 0:
            self.discard -= 1
            return
        self.level = round(float(10 * np.log10(np.mean(np.abs(x) ** 2) + 1e-12)), 1)
        self._emit_wf(x, ADSB_FREQ, ADSB_FREQ)
        try:
            self.radio.adsb.feed(x, self.fs)
        except Exception:                                # noqa: BLE001
            log.exception("rx3 adsb feed")
        if time.time() - getattr(self, "_apush", 0) > 5:
            self._apush = time.time()
            self._push()

    def _ais_msg(self, msg, chan, db):
        self.ais_msgs = getattr(self, "ais_msgs", 0) + 1
        self.radio.ais.update(msg, chan, time.time(), db)

    def _ais_block(self, dev):
        try:
            x = dev.read(BLOCK)
        except Exception as e:                           # noqa: BLE001
            log.warning("rx3 ais read: %s", e)
            time.sleep(0.05)
            return
        if not len(x):
            time.sleep(0.02)
            return
        if self.discard > 0:
            self.discard -= 1
            return
        self.level = round(float(10 * np.log10(np.mean(np.abs(x) ** 2) + 1e-12)), 1)
        self._emit_wf(x, self.center, self.target)
        try:
            if self.aisdec is not None:
                self.aisdec.process(x)
        except Exception:                                # noqa: BLE001
            log.exception("rx3 ais")
        now = time.time()
        if now - getattr(self, "_ais_t", 0) >= 2.0:
            self._ais_t = now
            t = self.radio.ais
            t.prune(now)
            st = t.stats(now)
            self.detail = f"{st['ships']} ships, {st['msgs']} messages" if st["msgs"] else "listening on 161.975 + 162.025 MHz"
            try:
                self.radio._emit("ais", {"ships": t.snapshot(now), "stats": st, "active": True, "src": "dongle"})
            except Exception:                            # noqa: BLE001
                pass
            self._push()

    def _acars(self, msg):
        self.msgs += 1
        try:
            self.radio.decoders._acars_msg(msg)          # same handler the main VDL2 uses -> Aircraft Text tab
        except Exception:                                # noqa: BLE001
            log.exception("rx3 acars")

    def _feed(self, y):
        if self.mode == "vdl2":
            if self.vdec:
                self.vdec.process(y)
        elif self.mode == "meteor":
            a, self.usb_zi = sps.lfilter(self.usb, 1.0, y, zi=self.usb_zi)
            audio = np.real(a).astype(np.float32)
            self._ping_hist(audio)
            for p in self.radio.meteors.feed(audio * 20.0, GRAVES):
                self.pings += 1
                self._ping_save(p)
                self.radio._emit("meteor", {"who": "Meteor ping (Receiver 3)", "to": f"{p['secs']} s",
                                            "text": f"{p['snr']} dB, Doppler {p['doppler']:+d} Hz", "freq": GRAVES})
        elif self.mode == "sonde" and self.sdec is not None:
            prev = np.concatenate(([self.last], y[:-1]))
            self.last = y[-1]
            self.sdec.process(np.angle(y * np.conj(prev)).astype(np.float32))

    # balloons: sweep 400-406 MHz for carriers, then listen to each for a while; stay while frames decode
    def _sonde_scan_start(self):
        self.scan = {"centres": list(np.arange(SONDE_LO + 400e3, SONDE_HI, 800e3)), "i": 0, "acc": None, "n": 0, "peaks": []}
        self.dev.set_center(int(self.scan["centres"][0]))
        self.discard = 3
        self.detail = "searching 400-406 MHz"

    def _sonde_spectrum(self, x):
        sc = self.scan
        n = 4096
        seg = x[: (len(x) // n) * n].reshape(-1, n)
        if not len(seg):
            return
        p = np.mean(np.abs(np.fft.fftshift(np.fft.fft(seg * np.hanning(n), axis=1), axes=1)) ** 2, axis=0)
        sc["acc"] = p if sc["acc"] is None else sc["acc"] + p
        sc["n"] += 1
        if sc["n"] < 5:
            return
        db = 10 * np.log10(sc["acc"] / sc["n"] + 1e-20)
        floor = float(np.median(db))
        c = sc["centres"][sc["i"]]
        f = c + (np.arange(n) - n // 2) * FS / n
        keep = (np.abs(f - c) < 380e3) & (np.abs(f - c) > 8e3)
        for k in np.argsort(db)[::-1][:20]:
            if keep[k] and db[k] > floor + 12 and all(abs(f[k] - q[0]) > 20e3 for q in sc["peaks"]):
                sc["peaks"].append((float(f[k]), float(db[k] - floor)))
        sc["i"] += 1
        sc["acc"], sc["n"] = None, 0
        if sc["i"] < len(sc["centres"]):
            self.dev.set_center(int(sc["centres"][sc["i"]]))
            self.discard = 3
            return
        self.cands = sorted(sc["peaks"], key=lambda q: -q[1])[:8]
        self.scan = None
        self.try_t = 0.0
        if not self.cands:
            self._sonde_scan_start()
            self.detail = "no balloon signal yet - searching again"

    def _sonde_step(self, now):
        if self.scan is not None:
            return
        if self.sdec is not None and self.sdec.frames > self.sonde_seen:
            self.sonde_seen = self.sdec.frames
            self.try_t = now                            # still decoding: stay on it
            return
        if now - self.try_t < SONDE_TRY_S:
            return
        if not self.cands:
            self.sdec = None
            self._sonde_scan_start()
            return
        f, snr = self.cands.pop(0)
        f = round(f / 1e3) * 1e3
        self._tune(f)
        self.sdec = RadiosondeDecoder(on_sonde=self._sonde)
        self.sonde_seen = 0
        self.last = np.complex64(0)
        self.try_t = now
        self.detail = f"trying {f / 1e6:.3f} MHz ({snr:.0f} dB)"

    def _sonde(self, r):
        self.sonde_frames += 1
        self.detail = f"balloon {r['id']} on {self.target / 1e6:.3f} MHz"
        try:
            dl = self.radio.decoders.datalink
            if dl:
                dl.add_sonde(r, self.target)
        except Exception:                                # noqa: BLE001
            pass
        if self.sonde_frames % 30 == 1:
            self._log(f"Receiver 3: sonde {r['id']} {r['lat']:.4f}, {r['lon']:.4f}  {r['alt']:.0f} m on {self.target / 1e6:.3f} MHz")

    # ---------------------------------------------------------------- output
    def _log(self, text):
        try:
            self.radio.decoders.log(text)
        except Exception:                                # noqa: BLE001
            log.info(text)

    def status(self):
        st, iss = self._status(), self._on_iss()
        if iss is not None:
            st.update(iss.on_screen())
        return st

    def _status(self):
        c = self.cfg()
        return dict(c, running=self.run, error=self.error, level=self.level, mode=self.mode,
                    doing=NAMES.get(self.mode, "") if self.run else "", detail=self.detail if self.run else "",
                    pings=self.pings, sonde_frames=self.sonde_frames, ais_msgs=getattr(self, "ais_msgs", 0), meteor_hours=self._hours(),
                    decoder=self.decoder_active() or "", decoder_sub=self._dec_sub(), manual=self.manual, m_freq=self.m_freq, m_mode=self.m_mode, acars=self.msgs,
                    scan_freq=getattr(self, "scan_freq", 0), scan_parked=getattr(self, "scan_parked", False), scan_hits=getattr(self, "scan_hits", [])[:10],
                    scan_name=(getattr(self, "scan_names", {}).get(int(getattr(self, "scan_freq", 0) or 0), "") if getattr(self, "scan_mem", False) else ""),
                    scan_mode_now=(getattr(self, "scan_mode_now", None) if getattr(self, "scan_mem", False) else None),
                    cap_left=(round(max(0.0, self._cap.left), 1) if getattr(self, "_cap", None) is not None else 0),
                    m_gain=self.m_gain, m_squelch=self.m_sq, m_bw=self._bw_now(), m_bw_set=self._bw_for(self._bw_mode()), m_level=self.m_level, m_meter=getattr(self, "m_meter", None), audio=self.want_audio,
                    reopens=getattr(self, "reopens", 0),
                    rds=(self.rds.info() if getattr(self, "rds", None) is not None and self.manual and self.m_mode == "WFM" else None),
                    devices=[{"key": d.key, "label": d.label} for d in self.candidates()],
                    recording=getattr(self, "rec", None) is not None,
                    voice=self._voice_stats(), auto_hold=bool(getattr(self, "_auto_hold", 0.0)),
                    shared=(self.share.status() if self.share is not None else None), share_error=self.share_error,
                    signal=getattr(self, "signal", None) if (self.manual or getattr(self, "scan_parked", False)) else None)

    # ------------------------------------------------------------------ Auto ID (same classifier as the RSP2)
    def _auto(self):
        a = getattr(self, "auto", None)
        if a is None:
            import queue
            from collections import deque
            from .autodetect import SignalClassifier
            a = self.auto = {"cls": SignalClassifier(), "q": queue.Queue(maxsize=1), "busy": False, "gen": 0,
                             "owned": False, "failed": set(), "pre": deque(maxlen=30), "result": None}
            threading.Thread(target=self._auto_worker, name="rx3-autoid", daemon=True).start()
        return a

    def _auto_reset(self):
        a = getattr(self, "auto", None)
        self.signal = None
        if a is None:
            return
        a["cls"].reset(forget=True)
        a["cls"].history.clear()
        a["gen"] += 1
        a["failed"].clear()
        a["pre"].clear()
        if a["owned"]:                                   # the decoder Auto started belonged to the old channel
            a["owned"] = False
            self.decoder_stop()
            if self.m_mode in ("DIG", "DIG25"):
                self.m_mode = "NFM"                      # ...and so did its digital demodulator: a new channel starts as NFM

    def _auto_feed(self, out, freq=None, label_only=False):
        mode = self._scan_mode() if label_only else self.m_mode
        if not self.s.get("auto_identify", True) or mode == "WFM":
            return
        a = self._auto()
        res, a["result"] = a["result"], None
        if res is not None and res[1] == a["gen"]:
            self._auto_apply(a["cls"].decide(res[0]), label_only=label_only)
        d = getattr(self, "decoders", None)
        active = d.active if d is not None else None
        if active and not a["owned"]:
            return                                       # you chose a decoder: leave it alone
        if active in ("ft8", "wspr", "rtty", "wefax", "sstv", "sonde", "acars", "funcube", "satpkt"):
            return
        if not out.get("squelch_open"):
            a["cls"].reset()
            a["pre"].clear()
            return
        if not active:
            a["pre"].append(out)
        got = a["cls"].collect(out)
        if got and not a["busy"]:
            try:
                a["q"].put_nowait((got, mode, int(freq or self.m_freq), a["gen"]))
                a["busy"] = True
            except Exception:                            # noqa: BLE001
                pass

    def _auto_worker(self):
        a = self.auto
        while True:
            (iq, audio), mode, freq, gen = a["q"].get()
            try:
                res = a["cls"].classify(iq, audio, mode, freq)
            except Exception:                            # noqa: BLE001
                log.exception("rx3 classify")
                res = None
            a["busy"] = False
            if res is not None:
                a["result"] = (res, gen)                 # applied on the radio thread, at its next block

    # ---------------------------------------------------------------- search: hold and decode
    # A search that stops on a digital transmission (DMR, NXDN, TETRA, a pager ...) holds there and starts the decoder, so
    # you hear the voice or see the messages, then carries on searching once the channel has been quiet for
    # SCAN_RESUME_S. It used to only name the signal and play its raw buzz (Andy, 13 Dec: "need it to decode when
    # searching and finds a transmission"). Analogue speech plays as before without holding. HOLD makes it stay for good.
    def _scan_autohold(self):
        sig = getattr(self, "signal", None) or {}
        dec = sig.get("decoder") or ""
        if not sig.get("stable") or not dec or dec not in DISCONE_DECODERS or dec in HF_ONLY_DECODERS:
            return False
        if not self.s.get("auto_identify", True) or dec in getattr(self, "auto", {}).get("failed", ()):
            return False
        try:
            self.m_freq = int(self.scan_freq)
            self.m_mode = DEC_MODE.get(dec, self._scan_mode() if self._scan_mode() in MAN_MODES else "NFM")
            self.m_sq = self.cfg()["scan_sq"]
            self.manual = True
            self._retune = True
            self._auto_hold = time.time()
            self._hold_act = time.time()
            self._hold_kind = sig.get("kind") or ""
            self.scan_parked = False
            if self.decoder_start(dec, sig.get("sub") or "auto", auto=True) is False:
                return False
            a = getattr(self, "auto", None)
            if a is not None:
                a["owned"], a["t_started"] = True, time.time()
            self._log(f"Receiver 3 search: holding on {self.m_freq / 1e6:.4f} MHz to decode {sig.get('label') or dec}")
            return True
        except Exception as e:                           # noqa: BLE001
            log.warning("rx3 search hold: %s", e)
            self._auto_hold = 0.0
            return False

    def _scan_hold_check(self, out):
        """While the search holds on a digital channel: back to searching once it has been quiet long enough."""
        if not getattr(self, "_auto_hold", 0.0) or self.cfg()["job"] != "scan":
            return
        now = time.time()
        if not self._want_hold_ok(now):                  # the decoder says it is another system
            self._auto_hold = 0.0
            self._resume_from = float(self.m_freq)
            self.manual_on(False)
            return
        d = getattr(self, "decoders", None)
        # with the search squelch OPEN every level counted as a signal, so the search never left a channel it had held
        # (seen live, 24 Dec): the drop from the held signal's own strongest level now ends it too
        lv = float(out.get("level_db", -200))
        if getattr(self, "_hold_pk_t", None) != self._auto_hold:
            self._hold_pk_t, self._hold_pk = self._auto_hold, lv
        self._hold_pk = max(self._hold_pk, lv)
        busy = lv > self.cfg()["scan_sq"] and lv > self._hold_pk - HOLD_DROP_DB
        try:
            if d is not None and d.active == "dsd" and d.dsd_recent_sync(2):
                busy = True
        except Exception:                                # noqa: BLE001
            pass
        if busy:
            self._hold_act = now
        elif now - getattr(self, "_hold_act", now) > SCAN_RESUME_S:
            self._auto_hold = 0.0
            self._log(f"Receiver 3 search: {self.m_freq / 1e6:.4f} MHz quiet - searching again")
            self._resume_from = float(self.m_freq)
            self.manual_on(False)                        # stops the decoder; the search carries on from here

    def _voice_stats(self):
        """Seconds of decoded digital voice received from the decoder and played out, and how long since the last."""
        d = getattr(self, "decoders", None)
        da = getattr(d, "dsd_audio", None) if d is not None else None
        if da is None:
            return None
        return {"got_s": round(getattr(da, "got_s", 0.0), 1), "played_s": round(getattr(da, "played_s", 0.0), 1),
                "ago_s": round(time.time() - da.last_rx, 1) if getattr(da, "last_rx", 0) else None}

    SEEN_DSD_S = 1800.0                                  # a channel where digital voice really locked stays "known" for 30 min

    def _dsd_known_here(self):
        try:
            k = int(round(self.m_freq / 1000.0))
            if str(k) in (self.s.get("dsd_memory") or {}):
                return True
            # also a channel that locked during THIS run: 453.100 MHz, 20 Dec - Auto flipped TETRA <-> DMR every 25 s on a
            # channel DSD-FME was decoding (TG 905 voice), because "remembered" only covers the frame types it cycles
            return time.time() - getattr(self, "_dsd_seen", {}).get(k, -1e9) < self.SEEN_DSD_S
        except Exception:                                # noqa: BLE001
            return False

    def _note_dsd_lock(self, d):
        """Called every block: note the frequency while DSD-FME holds a real lock on it."""
        try:
            if d is not None and d.active == "dsd" and d.dsd_recent_sync(5.0):
                if not hasattr(self, "_dsd_seen"):
                    self._dsd_seen = {}
                self._dsd_seen[int(round(self.m_freq / 1000.0))] = time.time()
        except Exception:                                # noqa: BLE001
            pass

    def _auto_apply(self, r, label_only=False):
        if not r:
            return
        a = self.auto
        self.signal = {k: r.get(k) for k in ("kind", "label", "stable", "decoder", "sub", "snr", "bw", "baud", "conf")}
        if not r.get("stable") or label_only:
            self._push()
            return
        dec, sub = r.get("decoder") or "", r.get("sub") or "auto"
        if dec in HF_ONLY_DECODERS and self.m_freq > 30e6:
            # sideband picture / data modes live on HF. On 454.100 MHz (13 Dec) Auto took a burst for SSTV, started
            # it and switched the radio to USB - after that the channel's real (FM / digital) traffic was lost
            self._push()
            return
        d = getattr(self, "decoders", None)
        active = d.active if d is not None else None
        if active and not a["owned"]:
            return
        if self._dsd_known_here():
            # a channel whose digital voice has locked here before (DMR on 453.100): its bursts sometimes read as TETRA or
            # NXDN. Auto still swapped DMR -> TETRA a dozen times in 20 minutes there (13 Dec) - each time the decoder was
            # off between calls the next burst started TETRA, and 45 s later DMR again. Known channel: digital voice stays.
            if dec in ("tetra", "tetrapol"):
                dec, sub = "dsd", "auto"
            if dec == "dsd" and active == "dsd":
                return
        if dec and dec in DISCONE_DECODERS and dec not in a["failed"] and not self._kept().has(dec, self.m_freq):
            if active == dec and (dec != "dsd" or d.sub == sub):
                return
            if active == "dsd" and d.dsd_recent_sync(30):
                return                                   # locked onto digital voice: don't swap it for one odd second
            if active and active != dec:
                # 453.100 MHz, 13 Dec: Auto flipped DMR <-> TETRA every few seconds on a DMR channel, restarting the
                # decoder each time, so nothing was ever heard. A decoder Auto started is kept at least AUTO_HOLD_S, and
                # never swapped away from a channel whose digital-voice system is already known (it locked here before).
                if time.time() - a.get("t_started", 0.0) < AUTO_HOLD_S:
                    return
                if active == "dsd" and self._dsd_known_here():
                    return
            try:
                if self.decoder_start(dec, sub, auto=True) is False:
                    return
            except Exception as e:                       # noqa: BLE001
                a["failed"].add(dec)
                self._log(f"Receiver 3: Auto found {r.get('label')} but could not start its decoder ({e})")
                return
            a["owned"] = True
            a["t_started"] = time.time()
            if dec in ("dsd", "pager", "data") and self.decoders is not None:
                for past in list(a["pre"]):              # what was heard while it was being identified
                    try:
                        self.decoders.feed(past)
                    except Exception:                    # noqa: BLE001
                        break
            a["pre"].clear()
            self._log(f"Receiver 3: Auto – {r.get('label')} on {self.m_freq/1e6:.4f} MHz, decoder started")
            log.info("rx3 auto-identify: %s -> %s/%s (%.4f MHz)", r.get("kind"), dec, sub, self.m_freq / 1e6)
        elif active and a["owned"] and r.get("kind") in ("FM voice", "AM voice", "SSB voice"):
            if active == "dsd" and (d.dsd_recent_sync(30) or self._dsd_known_here()):
                return                                   # a digital channel between calls: keep the decoder running
            self.decoder_stop()                          # back to plain voice
            a["owned"] = False
        self._push()

    # ---------------------------------------------------------------- meteor replay
    # Every ping of a meteor night goes into one recording, one after another with a short gap: the night's REPLAY, in
    # the RECORDINGS tab as meteors_<date>.wav (Andy, 12 Dec). A whole night of plain hiss would be 2 GB and mostly
    # nothing; the pings alone are a few minutes. Each clip runs from 1 s before the ping to 0.5 s after it.
    PING_RATE = 16000
    PING_KEEP_S = 10.0

    def _ping_hist(self, audio):
        h = getattr(self, "_phist", None)
        h = audio if h is None else np.concatenate((h, audio))
        keep = int(48000 * self.PING_KEEP_S)
        self._phist = h[-keep:]

    def _ping_save(self, p):
        try:
            import os
            import wave
            from .config import data_dir
            h = getattr(self, "_phist", None)
            if h is None or not len(h):
                return
            n = int(48000 * min(self.PING_KEEP_S, float(p.get("secs") or 0.1) + 1.6))
            x = h[-n:]
            x = x[: len(x) // 3 * 3].reshape(-1, 3).mean(axis=1)          # 48 -> 16 kHz (the ping is near 1 kHz)
            pk = float(np.max(np.abs(x))) if len(x) else 0.0
            if pk > 0:
                x = x * (0.8 / pk)                                        # every ping equally loud
            x = np.concatenate((x, np.zeros(int(self.PING_RATE * 0.3), np.float32)))   # a short gap before the next
            pcm = np.clip(x * 32767, -32767, 32767).astype("<i2").tobytes()
            night = time.localtime(float(p.get("t") or time.time()) - 12 * 3600)        # a night after midnight still counts as the evening's
            name = time.strftime("meteors_%Y%m%d_night.wav", night)
            folder = os.path.join(data_dir(), "recordings")
            os.makedirs(folder, exist_ok=True)
            path = os.path.join(folder, name)
            w = getattr(self, "_pwav", None)
            if w is None or getattr(self, "_pwav_path", None) != path:
                self._ping_close()
                if os.path.exists(path):                                 # restarted in the night: carry on in a new part
                    k = 2
                    while os.path.exists(path[:-4] + f"_part{k}.wav"):
                        k += 1
                    path = path[:-4] + f"_part{k}.wav"
                w = wave.open(path, "wb")
                w.setnchannels(1); w.setsampwidth(2); w.setframerate(self.PING_RATE)
                self._pwav, self._pwav_path = w, os.path.join(folder, name)
                self._log(f"Receiver 3: meteor pings are being saved to {os.path.basename(path)} (RECORDINGS tab)")
            w.writeframes(pcm)                                            # the header is updated on every write
        except Exception:                                                 # noqa: BLE001 - never upset the receiver
            log.exception("rx3 meteor replay")

    def _ping_close(self):
        w = getattr(self, "_pwav", None)
        self._pwav = None
        if w is not None:
            try:
                w.close()
            except Exception:                                             # noqa: BLE001
                pass

    def _hours(self):
        try:
            return self.radio.meteors.hourly(24)
        except Exception:                                # noqa: BLE001
            return []

    def _push(self):
        try:
            self.radio._emit("rx3", self.status())
        except Exception:                                # noqa: BLE001
            pass
        self._remember_manual()

    # ---------------------------------------------------------------- remembered listening
    # The channel you listen to by hand (frequency, mode, and a decoder you picked yourself) is kept in the settings, so
    # a restart or an update puts the discone straight back on it. It used to come back on its job (ADS-B) and you had to
    # find the channel again (Andy, 12 Dec). A decoder Auto ID chose is not kept: Auto picks it again on the channel.
    def _dec_sub(self):
        """The decoder's variant (dmr / p25 / nxdn ... for digital voice), so the screen can light the right button."""
        d = getattr(self, "decoders", None)
        return (getattr(d, "sub", None) or "") if d is not None and d.active else ""

    def _bw_mode(self):
        mr = getattr(self, "mrx", None)
        return mr.mode if mr is not None and getattr(self, "manual", False) else ("NFM" if self.m_mode == "FM" else self.m_mode)

    def _bw_now(self):
        mr = getattr(self, "mrx", None)
        try:
            return int(mr.bandwidth()) if mr is not None and getattr(self, "manual", False) else 0
        except Exception:                                # noqa: BLE001
            return 0

    def _bw_for(self, mode):
        """The channel width chosen by hand for this mode on the discone (0 = the mode's default)."""
        try:
            return int(((self.s.get("rx3_bw_modes") or {}) if hasattr(getattr(self, "s", None), "get") else {}).get(mode, 0) or 0)
        except (TypeError, ValueError):
            return 0

    def set_bandwidth(self, hz):
        """BW filter on the discone: the channel width for the mode you are listening in, remembered per mode
        like the RSP2's. 0 = the mode's default."""
        hz = int(hz or 0)
        mr = getattr(self, "mrx", None)
        mode = self._bw_mode()
        m = dict(self.s.get("rx3_bw_modes") or {})
        if hz:
            m[mode] = hz
        else:
            m.pop(mode, None)
        self.s["rx3_bw_modes"] = m
        if mr is not None:
            mr.set_bandwidth(hz)
        self._push()

    def _manual_state(self):
        if not getattr(self, "manual", False) or getattr(self, "_auto_hold", 0.0):
            return None                                  # (a search's short hold is not "your channel")
        d = getattr(self, "decoders", None)
        a = getattr(self, "auto", None)
        dec = d.active if d is not None and d.active and not (a and a.get("owned")) else ""
        return {"freq": int(self.m_freq), "mode": str(self.m_mode), "decoder": dec or "",
                "sub": (getattr(d, "sub", None) or "auto") if dec else ""}

    def _remember_manual(self):
        try:
            st = self._manual_state()
            if st == self.s.get("rx3_listen"):
                return
            now = time.time()
            if now - getattr(self, "_listen_saved_t", 0.0) < 3.0:      # tuning by hand: not a disk write per step
                if not getattr(self, "_listen_timer", None):
                    def later():
                        self._listen_timer = None
                        self._remember_manual()
                    self._listen_timer = threading.Timer(3.0, later)
                    self._listen_timer.daemon = True
                    self._listen_timer.start()
                return
            self._listen_saved_t = now
            self.s["rx3_listen"] = st
            self.s.save()
        except Exception:                                # noqa: BLE001 - never upset the receiver
            log.exception("rx3 remember listening")

    def _restore_manual(self):
        st = self.s.get("rx3_listen") if hasattr(getattr(self, "s", None), "get") else None
        if not isinstance(st, dict) or not st.get("freq"):
            return
        try:
            self.m_freq = int(st["freq"])
            if st.get("mode") in MAN_MODES:
                self.m_mode = st["mode"]
            self.manual = True
            self.want_audio = True
            self._restore_dec = (st.get("decoder") or "", st.get("sub") or "auto")
            log.info("rx3: back on %.4f MHz %s, as before the restart", self.m_freq / 1e6, self.m_mode)
        except (TypeError, ValueError):
            pass
