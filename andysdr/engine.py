"""The radio: owns the receiver hardware, DSP, scanner, decoders. Runs in its own thread."""
import logging
import os
import queue
import threading
import time
import wave
import csv
import io
from collections import deque

import numpy as np

from . import aero, capturemeta, devices, ft8, satmerge
from .adsb import ADSB_FREQ, Adsb
from .rx3 import adsb_on_dongle, adsb_on_rsp2_only, discone_skips_adsb
from .meshsdr import MeshSdr
from .ism import IsmSensors
from .datalink import DatalinkStore
from .dmrdb import DmrDb
from .repeaters import Repeaters
from .lastheard import LastHeard
from .autodetect import KeptOff, SignalClassifier, UNSETTLED
from .config import DEFAULTS as SETTINGS_DEFAULTS, data_dir, exact_step, on_grid
from .decoders import DecoderManager, find_exe
from .pager import PagerStore
from . import centre
from .dsp import (AUDIO_RATE, BLOCK_SECONDS, MODES, DisplaySpectrum, display_bytes, Receiver, Spectrum, find_peaks_db,
                  pick_sample_rate)
from .memory import MemoryBank
from .scheduler import Scheduler
from .biasmon import BiasMonitor, judge
from . import framesnr, freqcheck, gaincal, hfreport, passlog, rigctl
from .sstv import SstvDecoder

log = logging.getLogger("andysdr.engine")
from .quietlog import swallowed  # noqa: E402
from .timemachine import TimeMachine  # noqa: E402
from .tones import ToneFinder  # noqa: E402
from .health import StationHealth  # noqa: E402
from .seltones import SignallingTones  # noqa: E402
from .rds import RdsDecoder  # noqa: E402
from . import meteorscatter  # noqa: E402
from . import navtex  # noqa: E402
from . import mpt1327  # noqa: E402
from .sondehunt import SondeHunter  # noqa: E402
from . import sondehunt  # noqa: E402
from . import sondehub  # noqa: E402
from .msgdb import MsgDb  # noqa: E402

SPEC_MIN_DB, SPEC_MAX_DB = -130.0, -10.0
AG_HIGH_DB = -45.0       # auto RF gain: a signal stronger than this (in the channel, dB from full scale) is eased down
AG_BLOCKS = 6            # ... if it stays that strong for this many 50 ms blocks
AG_SETTLE_S = 1.0        # ... and then waits this long for the radio to settle before the next step
AG_STEP_FRAC = 0.06      # each step lowers the gain by this fraction of the receiver's gain range ...
AG_STEP_MAX_DB = 3.0     # ... but never more than this, or a wide-range receiver moves in huge jumps
AG_MAX_DROP = 0.35       # ... but never by more than this fraction of the range in total
AG_QUIET_DB = 10.0       # auto RF gain: the channel is "quiet" when it is this far below the strong-signal level ...
AG_RECOVER_S = 6.0       # ... for this long: the gain then climbs back one step (so a weak caller after a strong one is still heard)
AG_OVL_DROP = 0.5        # when the receiver itself reports ADC overload, the gain may be eased down this fraction of the range
AG_DROP_MAX_DB = 20.0    # ... and whatever the fractions work out at, never further down than this in total
SV_SETTLE_S = 2.0        # daily HF survey: after easing the gain down, wait this long (the receiver must settle) before the next step
SV_RECOVER_S = 120.0     # ... and after this long with no overload at all the gain climbs back one step, towards the knob

# Decoders the automatic gain must leave alone. Two kinds. Those that are handed raw IQ (ADS-B, MeshCore, the
# sensor bands, AERO, the satellites) have no VFO channel worth measuring, so the level the automatic gain reads is
# not the signal it thinks it is - and ADS-B has no gain of its own, so every step taken here is a step off its
# range. And those where the amplitude *is* the information: ACARS is AM, a weather fax or an SSTV picture is drawn
# by amplitude, so moving the gain mid-message corrupts the thing being decoded rather than rescuing it. What is
# left - FM voice, pagers, packet - is what the automatic gain was written for, where only the frequency carries
# meaning and backing off a distorting signal genuinely helps.
AG_STEADY = frozenset({"adsb", "meshsdr", "ism", "aero", "goes", "metop", "lrpt", "acars", "wefax", "sstv",
                       "vdl2", "ft8", "wspr", "rtty", "sonde", "hfdl", "ais", "funcube", "satpkt"})
FREQ_CHECK_EVERY_S = 6.0     # how often to check where the carrier really is during a pass

AUTO_MODE_VOTES = 4          # readings in a row, all taken on a real signal, before the demodulator is changed
AUTO_MODE_HOLD_S = 15.0      # ... and this long between changes, so a change can be heard before the next one
AUTO_MODE_MIN_SNR = 8.0      # with no squelch to go by, a reading this weak is the gap between bursts, not a signal
AUTO_MODE_MAX_SWAPS = 3      # changed its mind this often on one frequency: stop, it clearly cannot tell

AG_HOLD_S = 60.0         # ... but not for this long after a strong signal pushed it down again soon after a climb
MUTE_WHEN_DECODING = ("dsd", "tetra", "tetrapol", "pager", "data")
REPLAY_MAX_S = 120                    # the replay buffer remembers up to two minutes of what you heard


def find_spurs(rows, hop, step):
    """Receiver spurs: a weak 'signal' at the same place in several hops of the sweep (e.g. 0.7 MHz into every
    1.93 MHz hop) is made by the receiver, not a transmitter.  Returns the set of frequencies that are spurs.
    A row much stronger than the others at that place (a real station that happens to sit there) is kept."""
    if hop <= 0:
        return set()
    tol = max(step * 2, 20000)
    have = sorted((r for r in rows if r.get("off") is not None), key=lambda r: r["off"])
    clusters, cur = [], []
    for r in have:
        if cur and r["off"] - cur[-1]["off"] > tol:
            clusters.append(cur)
            cur = []
        cur.append(r)
    if cur:
        clusters.append(cur)
    spurs = set()
    for g in clusters:
        if len({int(round((r["freq"] - r["off"]) / hop)) for r in g}) < 3:     # needs the same place in 3+ hops
            continue
        med = float(np.median([r["peak"] for r in g]))
        for r in g:
            if r["peak"] <= med + 6:
                spurs.add(r["freq"])
    return spurs


def survey_audit(rows, step, sweeps, hop=0):
    """One row per transmission, and what each looks like.
    Hits on neighbouring steps are one signal (a 12.5 kHz station is seen on two or three 5 kHz steps; a TV
    multiplex on hundreds): they are merged into one row at the strongest point, covering lo - hi.  Then each is
    labelled: wide signal (digital TV / DAB / wideband data), constant (on in nearly every sweep: a carrier,
    beacon, continuous data or interference), busy, or occasional."""
    spurs = find_spurs(rows, hop, step)
    spur_rows = [r for r in rows if r["freq"] in spurs]
    rows = sorted((r for r in rows if r["freq"] not in spurs), key=lambda x: x["freq"])
    gap = max(2 * step, 15000)
    groups, cur = [], []
    for r in rows:
        if cur and r["freq"] - cur[-1]["freq"] > gap:
            groups.append(cur)
            cur = []
        cur.append(r)
    if cur:
        groups.append(cur)
    out = []
    many = sweeps >= 5
    for g in groups:
        best = max(g, key=lambda x: x["peak"])
        lo, hi = g[0]["freq"], g[-1]["freq"]
        width = hi - lo + step
        row = dict(best, lo=lo, hi=hi, width=width,
                   count=max(x["count"] for x in g), first=min(x["first"] for x in g), last=max(x["last"] for x in g),
                   name=next((x["name"] for x in g if x["name"]), ""))
        row["pct"] = max(x["pct"] for x in g)
        if width >= 5_000_000:
            kind = "wide signal – probably digital TV" if 470e6 <= best["freq"] <= 790e6 else "wide signal (several MHz)"
        elif width >= 1_000_000:
            kind = "wide signal – probably DAB radio" if 174e6 <= best["freq"] <= 240e6 else "wide signal (about 1-2 MHz)"
        elif width >= 100_000:
            kind = "wideband data / several channels side by side"
        elif many and row["pct"] >= 90:
            kind = "constant – carrier, beacon, continuous data or interference"
        elif many and row["pct"] >= 30:
            kind = "busy – frequent transmissions"
        else:
            kind = "occasional transmissions"
        row["kind"] = kind
        row["cat"] = kind.split()[0]               # busy / occasional / constant / wideband / wide
        out.append(row)
    for r in spur_rows:
        out.append(dict(r, lo=r["freq"], hi=r["freq"], width=step, kind="receiver spur – not a transmission", cat="spur"))
    order = {"busy": 0, "occasional": 1, "constant": 2, "wideband": 3, "wide": 4, "spur": 6}
    out.sort(key=lambda x: (order.get(x["cat"], 5), -x["count"], -x["peak"]))
    summary = {}
    for x in out:
        summary[x["cat"]] = summary.get(x["cat"], 0) + 1
    return out, summary


# The daily HF survey (Settings / Scan tab): sweeps 0.15-28 MHz whenever the radio is idle and writes one report a day.
HF_DAILY_DEFAULTS = {"on": False, "at": "08:00", "lo": 150000, "hi": 28000000, "step": 5000, "mode": "AM",
                     "idle_min": 10, "push": True, "stop_at": "", "stop_next": 0}

AUTO_CENTRE_MIN = 150.0        # Hz - below this the VFO is close enough, leave it
AUTO_CENTRE_MAX = 2500.0       # Hz - above this a measured offset is a neighbouring carrier, not cold-start drift: do not auto-jump


class Radio:
    def __init__(self, settings):
        self.s = settings
        self.memory = MemoryBank()
        self.listeners = []          # callables(kind, payload)
        self.cmd_q = queue.Queue()
        self.dev = None
        self.dev_list = []
        self.rx = None
        self.spec = Spectrum(4096)
        self.fine_views = frozenset()     # receivers some screen wants the fine waterfall of (set by the server)
        self.dspec = DisplaySpectrum()
        self.decoders = DecoderManager(settings, self._emit)
        self.decoders.junk_hook = self._decoder_junk
        from .ft8hop import Hopper
        self.ft8hop = Hopper()                    # FT8 when idle: follows the open band through the day
        self.decoders.on_ft8_heard = self.ft8hop.heard
        from .propagation import PropLog
        self.proplog = PropLog()                  # stations heard per band and hour (FT8 / FT4 / WSPR)
        self.decoders.proplog = self.proplog
        from .stationlog import StationLog, default_folder
        self.stationlog = StationLog(lambda: self.s.get("stations_folder") or default_folder())
        self.decoders.stationlog = self.stationlog
        self._ft8hop_t = 0.0
        self._hfdl_hop = None         # {groups, order, i, auto, t, group} while HFDL is running
        self._hfdl_own = False        # True while AndySDR itself moves the VFO for HFDL (so that does not stop the decoder)
        self.pager = PagerStore(settings, self._emit)
        self.datalink = DatalinkStore(settings, self._emit)
        self.decoders.datalink = self.datalink
        from .funcube import SpaceLog
        self.space = SpaceLog(data_dir(), self._emit)     # telemetry of satellites (AO-73), kept on the PC
        self.decoders.space = self.space
        from .ax25sat import PacketLog
        self.packets = PacketLog(data_dir(), self._emit)  # packets of CANVAS
        self.decoders.packets = self.packets
        from .aprs import AprsTable                      # APRS stations: from the RT-950 Pro over Bluetooth, or multimon-ng on any receiver
        self.aprs = AprsTable(data_dir(), self._emit, pos_fn=lambda: (settings.get("adsb_lat"), settings.get("adsb_lon"))
                              if settings.get("adsb_lat") is not None and settings.get("adsb_lon") is not None else None,
                              call_fn=lambda: settings.get("aprs_call") or settings.get("bm_callsign") or "")
        self.decoders.aprs = self.aprs
        from .rt950 import Rt950Link
        self.rt950 = Rt950Link(settings, self.aprs, self._emit)
        self.adsb = Adsb(settings, self._emit)
        from .ais import AisTable                       # ships heard by the discone's AIS job (2.2.8)
        self.ais = AisTable(pos_fn=lambda: (settings.get("adsb_lat"), settings.get("adsb_lon"))
                            if settings.get("adsb_lat") is not None and settings.get("adsb_lon") is not None else None)
        self.decoders.adsb = self.adsb
        self.decoders.ais_table = self.ais
        self.meshsdr = MeshSdr(settings, self._emit)
        self.decoders.meshsdr = self.meshsdr
        # Lets a trunking decoder retune AndySDR to follow a call onto its voice channel and back again. Inside the
        # slice already being captured that costs nothing: `_tune` just moves which part of it is listened to.
        self.rigctl = rigctl.RigctlServer(lambda: self.freq, self.set_frequency,
                                          log_cb=lambda t: self.decoders.log(t),
                                          get_mode=lambda: self.mode)
        self.decoders.rigctl = self.rigctl
        self.ism = IsmSensors(self._emit, freq_fn=lambda: self.freq, on_new=lambda row, text: self.decoders.log(text))
        self.decoders.ism = self.ism
        self.decoders.freq_fn = lambda: self.freq
        self.decoders.job_fn = lambda: self.job
        self.decoders.dial_fn = lambda: (ft8.match_freq(self.freq, self.mode) or (None, self.freq))[1]
        self.decoders.rate_fn = lambda: self.dev.sample_rate if self.dev else 2400000
        self.decoders.on_pager = lambda line: self.pager.add_line(
            line, self.freq, self.channel[2].get("name", "") if self.channel else "")
        self.dmrdb = DmrDb(settings, self._emit_dmrdb,
                           memory_tg=lambda: {t["tgid"]: t.get("name", "") for t in self.memory.data.get("talkgroups", [])
                                              if t.get("name")})
        self.repeaters = Repeaters(settings, self._emit)
        self.lastheard = LastHeard(settings, self._emit, self.dmrdb, freq_fn=lambda: self.freq,
                                   on_new=lambda row, text: self.decoders.log(text))
        self.decoders.on_dsd_line = self.lastheard.feed
        self.running = False
        self.thread = None
        self.freq = int(self.s["frequency"])
        self.mode = self.s["mode"]
        self.scan = {"state": "manual"}   # manual | scan | search | hold
        self.activity = {}                # search hits
        self.survey = None                # a band survey (Sweep & log) in progress
        self.search_lockouts = set()
        self.temp_lock = {}               # ("m", bank, ch) or ("f", Hz) -> (expires_at, label)  -  temporary "skip for a while"
        self.discard = 0
        self.last_spec = None
        self.spec_fresh = False
        self.rec = None
        self.replay = deque(maxlen=int(REPLAY_MAX_S / BLOCK_SECONDS))   # (time, pcm, freq, mode) of every block that had sound
        self.tm = TimeMachine(os.path.join(data_dir(), "timemachine"))      # every recent call, to play again
        self.tones = ToneFinder()         # CTCSS tone of the FM station being heard
        self.seltones = SignallingTones()  # DTMF and five-tone selcall heard on FM
        self.rds = RdsDecoder()            # station name and radio text of FM broadcast stations
        self._rds_logged = None
        self.mpt = mpt1327.Mpt1327()       # MPT1327 trunking control channel
        self.navtex = navtex.Navtex()        # NAVTEX maritime text on 518 / 490 / 4209.5 kHz
        self._nvx = None                     # a NAVTEX listen that the HF survey started (2.3.7)
        self._nvx_cool = {}                  # channel id -> time before which the survey may not start another listen
        self.meteors = meteorscatter.MeteorCounter(os.path.join(data_dir(), "meteors"))   # GRAVES radar pings
        self.health = StationHealth(os.path.join(data_dir(), "health.json"), alert=self._health_alert)
        from .warmup import WarmupLog
        self.warmup = WarmupLog(os.path.join(data_dir(), "warmup.json"))   # learns each receiver's cold-start drift
        self._health_t = 0.0
        self.tone_t = 0.0                 # when the tone was last heard
        try:
            self.msgdb = MsgDb(os.path.join(data_dir(), "messages.db"))      # searchable history of everything decoded
            self.listeners.append(self.msgdb.on_event)
        except Exception:      # noqa: BLE001
            log.exception("message history")
            self.msgdb = None
        self._tm_t = 0.0
        self.priority = None              # (bank, ch)
        self._last_state = 0
        self.level_db = -120.0
        self.ag_cur = None        # auto RF gain: the gain actually in use (None = the knob's value)
        self.gcal = None          # a gain calibration sweep in progress (see gaincal)
        self.ag_freq = None
        self.ag_over = 0
        self.ag_t = 0.0
        self.ag_log_t = 0.0
        self.ag_quiet_t = None    # auto RF gain: since when the channel has been quiet (None = not quiet)
        self.ag_raised_t = 0.0    # ... when the gain last climbed back
        self.ag_hold_t = 0.0      # ... no climbing back before this time
        self.ag_ovl_seen = 0      # ... ADC overload events counted by the receiver so far
        self.ag_ovl_t = 0.0       # ... when the receiver last reported an overload
        self.sv_gain = None       # daily HF survey: the gain it had eased down to (the next sweep starts there, not at the knob)
        self.sv_ovl_seen = None   # ... ADC overload events the receiver had counted at the last look (None = not looked yet)
        self.sv_ovl_t = 0.0       # ... when the receiver last overloaded during the survey
        self.sv_t = 0.0           # ... when the gain last moved
        self.sv_log_t = 0.0
        self.pass_images = 0     # pictures that came out while the pass was running
        self.job_gain = None      # RF gain chosen for the satellite pass being recorded (None = the knob's value)
        self.pass_meter = None    # measures the signal during a satellite pass
        self.hunt = None          # the weather balloon hunter, while a "sondehunt" job runs
        self._hunt_t = 0.0
        self.freq_check = None    # ...and whether the receiver is really on the frequency the orbit says
        self.pass_el = None       # ts -> (elevation, range km) of that satellite
        self.passlog = passlog.PassLog(os.path.join(data_dir(), "passes.jsonl"))
        self.decoders.pass_done = self._pass_images_done
        # when both receivers take the same pass, this puts the frames they each heard together
        self.merger = satmerge.Merger(self.decoders.images_dir, find_exe, self.s,
                                      log_cb=lambda t: self.decoders.log(t),
                                      done_cb=self._merged_pass_done)
        # The .cadu files of every pass already recorded are sitting in the images folder, so how much of each one
        # actually arrived can be worked out now rather than only from here on. Reading them takes a moment, so it
        # happens out of the way of starting up.
        threading.Thread(target=self._backfill_frames, daemon=True, name="framesnr-backfill").start()
        self.sq_open = False
        self.channel = None               # (bank, ch, entry) when on a memory channel
        self.classifier = SignalClassifier()
        self.signal = None                # last automatic identification
        self.auto_owned = False           # the running decoder was started by auto-identify
        self.auto_failed = set()          # decoders that could not start (program missing)
        self.kept_off = KeptOff()         # decoders you turned off by hand on a channel
        self.auto_block = {}              # (decoder, kHz) -> time until which Auto-identify must not start it there again
        self.junk_dec = None              # a picture decoder that only made junk; handled on the next audio block
        self.sstv_watch = None            # listens for SSTV headers while auto-identify is on
        self.auto_gen = 0                 # bumps on every retune so late results are ignored
        self.auto_busy = False
        self.auto_mode_prev = None        # mode before auto-identify switched it
        self.auto_mode_lock = False       # you picked a mode by hand: Auto leaves the mode alone until you retune
        self.auto_mode_vote = (None, 0)   # (mode, how many readings in a row asked for it) - see _auto_voice_mode
        self.auto_mode_t = 0.0            # when the demodulator was last changed by auto-identify
        self.auto_mode_swaps = 0          # how many times on this frequency: too many means it cannot tell, so stop
        self.pre = deque(maxlen=60)       # last ~3 s of demodulated blocks, replayed into a decoder auto-identify starts
        self.auto_q = queue.Queue(maxsize=1)
        threading.Thread(target=self._auto_worker, name="autoid", daemon=True).start()
        self.job = None                   # scheduled capture in progress
        self.job_prev = None
        self.scheduler = Scheduler(self, settings)
        from .satrx import IssRx3, PassRx3, SatRx
        self.satrx = SatRx(self)             # an optional second receiver for 137 MHz Meteor passes
        from .rx3 import Rx3
        self.rx3 = Rx3(self)                 # an optional third dongle (discone) (discone): ADS-B, VDL2, search, meteor showers, manual listening
        from .zombiesats import ZombieSats              # old 'dead' satellites that still transmit (2.2.8)
        self.zombies = ZombieSats(settings, self.scheduler.sats, self._emit, lambda: self.rx3, lambda: self)
        self.passrx3 = PassRx3(self)         # the discone dongle helping the dipole with weaker Meteor passes
        self.issrx = IssRx3(self)            # the discone dongle on an ISS picture pass (before everything else it does)
        from .lbandrx import LbandRx
        self.rx4 = LbandRx(self)             # an optional fourth dongle on the L-band patch: STD-C all the time, RSP2 free for HF
        from .adsbrx import AdsbRx
        self.rx5 = AdsbRx(self)              # an optional fifth dongle on a 1090 MHz aerial: ADS-B all the time, RSP2 free for HF
        from .receivers import ReceiverHub
        self.receivers = ReceiverHub(self)    # one common face over all three receivers (remaster stage 1)
        threading.Timer(8.0, lambda: self.rx3.restart()).start()
        threading.Timer(12.0, lambda: self.rx4.restart()).start()
        threading.Timer(14.0, lambda: self.rx5.restart()).start()
        threading.Timer(20.0, lambda: self.resume_run()).start()
        if self.rt950.cfg()["on"]:
            threading.Timer(10.0, lambda: self.rt950.start()).start()
        self.biasmon = BiasMonitor()
        self._bias_emit = 0.0
        from .meshlink import MeshLink
        self.mesh = MeshLink(settings, self._emit)   # MeshCore messaging via a companion board
        from .gps import GpsLink
        self.gps = GpsLink(settings, self._emit, self._gps_position)   # USB GPS unit -> my position

    # ------------------------------------------------------------------ plumbing
    def add_listener(self, fn):
        self.listeners.append(fn)

    def _emit(self, kind, payload):
        if kind == "image" and self.passlog.open_key:
            self.pass_images += 1
        for fn in list(self.listeners):
            try:
                fn(kind, payload)
            except Exception:
                log.exception("listener")

    def _emit_dmrdb(self, kind, payload):
        self._emit(kind, payload)
        if kind == "dmrdb" and payload.get("state") == "ready":
            try:
                self.lastheard.relookup()            # names for people heard before the list arrived
            except Exception:
                log.exception("relookup")

    def call(self, fn, *args, **kw):
        """Run a function inside the radio thread (thread-safe control)."""
        self.cmd_q.put((fn, args, kw))

    def start(self):
        self.running = True
        self.thread = threading.Thread(target=self._run, name="radio", daemon=True)
        self.thread.start()
        self.scheduler.start()
        self.mesh.autoconnect()
        self.gps.autostart()

    def _gps_position(self, lat, lon, alt):
        """A GPS fix arrived (or the unit moved): update satellite passes and the ADS-B reference position."""
        try:
            if self.scheduler.sats.set_observer(lat, lon, alt):
                self.scheduler.sats.refresh_tles()
                self.scheduler._emit()
            self.adsb.set_position(lat, lon)
        except Exception:
            log.exception("gps position")

    def stop(self):
        try:
            self.proplog.save(force=True)
            self.stationlog.save()
        except Exception:
            swallowed(log, "engine:proplog")
        try:
            self.dmrdb.stop()
        except Exception:
            swallowed(log, "engine:225")
        try:
            self.gps.stop()
        except Exception:
            swallowed(log, "engine:229")
        self.scheduler.stop()
        try:
            self.satrx.shutdown()
        except Exception:
            swallowed(log, "engine:234")
        try:
            self.passrx3.shutdown()
        except Exception:
            swallowed(log, "engine:passrx3")
        try:
            self.issrx.shutdown()
        except Exception:
            swallowed(log, "engine:issrx")
        try:
            self.rx3.shutdown()
        except Exception:
            swallowed(log, "engine:rx3")
        try:
            self.rx4.shutdown()
        except Exception:
            swallowed(log, "engine:rx4")
        try:
            self.rx5.shutdown()
        except Exception:
            swallowed(log, "engine:rx5")
        try:
            self.mesh.stop()
        except Exception:
            swallowed(log, "engine:238")
        try:
            self.rt950.shutdown()
            self.aprs.save(True)
        except Exception:
            swallowed(log, "engine:rt950")
        self.running = False
        if self.thread:
            self.thread.join(timeout=3)
        self.decoders.stop()
        self.rigctl.stop()
        self.adsb.shutdown()
        self.meshsdr.shutdown()
        from .decoders import stop_pulse
        stop_pulse()
        if self.dev:
            try:
                self.dev.close()
            except Exception:
                swallowed(log, "engine:252")
        self.s["frequency"] = self.freq
        self.s["mode"] = self.mode
        self.s.save()

    # ------------------------------------------------------------------ devices
    def refresh_devices(self):
        extra = self.s.get("rtl_tcp_servers", [])
        self.dev_list = devices.list_devices(extra)
        return [{"key": d.key, "label": d.label, "kind": d.kind} for d in self.dev_list]

    def _open_device(self, key):
        if self.dev:
            try:
                self.dev.close()
            except Exception:
                swallowed(log, "engine:268")
            self.dev = None
        if not self.dev_list:
            self.refresh_devices()
        dev = next((d for d in self.dev_list if d.key == key), None)
        self._dev_missing = None
        if dev is None:
            # saved receiver not found.  Never take a dongle the 2nd / 3rd receiver is set to use; an SDRplay that has
            # gone (another program holds it, its service hung) is waited for on the simulator, not swapped for a dongle
            spare = {self.s.get("satrx_device"), self.s.get("rx3_device"), self.s.get("rx4_device"), self.s.get("rx5_device")}
            real = [d for d in self.dev_list if d.kind != "sim" and d.key not in spare]
            if str(key).startswith("sdrplay") or not real or key == "sim":
                dev = self.dev_list[-1]
            else:
                dev = real[0]
            if key != "sim":
                self._dev_missing = key
                self._miss_seen = None
                self._health_alert("Main receiver missing",
                                   f"{key} was not found (unplugged, or another program such as SDRconnect / SDR# is "
                                   "using it). AndySDR keeps looking and switches back by itself when it is free.")
        self._fix_saved_freq(dev)
        try:
            # pick a sample rate the DSP chain divides evenly
            want = int(self.s.get("sample_rate") or 0)
            dev.sample_rate = want if (want and want in dev.sample_rates()) else 2400000
            dev.center = self._hw_center_for(self.freq, 2400000)
            dev.gain = float(self.s["rf_gain"])
            dev.agc = bool(self.s["agc"])
            dev.open()
            rates = dev.sample_rates()
            sr = want if want in rates else pick_sample_rate(rates)
            if sr != dev.sample_rate:
                dev.set_sample_rate(sr)
            dev.set_ppm(self.s["ppm"])
            if self.s["antenna"]:
                dev.set_antenna(self.s["antenna"])
            self._ant_now = self.s["antenna"] or None
            for k, v in (self.s.get("dev_switches", {}).get(dev.key, {}) or {}).items():     # bias-T / notches as you left them
                try:
                    dev.write_setting(k, v)
                except Exception:
                    log.exception("restore receiver switch %s", k)
            self.dev = dev
            self._bias_check()
            if not getattr(self, "_dev_missing", None):
                self.s["device"] = dev.key
            if getattr(dev, "kind", "") != "sim":
                self.warmup.opened(dev.key)
            log.info("main receiver: %s @ %.2f MS/s", dev.label, sr / 1e6)
            self._emit("event", {"level": "info", "text": f"Receiver: {dev.label} @ {sr / 1e6:.2f} MS/s"})
        except Exception as e:
            log.exception("open device")
            self._emit("event", {"level": "error",
                                 "text": f"Could not open {dev.label}: {e}. Using the simulator."})
            dev = devices.SimDevice()
            dev.open()
            self.dev = dev
        if isinstance(self.dev, devices.SimDevice):
            self.dev.ref_fn = self.adsb.tracker.ref
        self.rx = Receiver(self.dev.sample_rate)
        self.rx.nb_on = bool(self.s.get("noise_blanker", True))
        self.rx.notch.configure(man_on=bool(self.s.get("notch_on", False)), man_hz=float(self.s.get("notch_hz", 1000)),
                                man_q=float(self.s.get("notch_q", 20)), auto_on=bool(self.s.get("auto_notch", False)))
        self.rx.deemph_us = self.s["deemphasis_us"]
        self.rx.bw_lookup = self._remembered_bw
        self.rx.set_mode(self.mode)
        self.rx.squelch_db = float(self.s["squelch"])
        self._auto_antenna(self.freq)
        self._on_hot = False
        self._hotspot_gain(self.freq)          # started on the hotspot: its own gain straight away
        self.dev.set_center(self._hw_center_for(self.freq, self.dev.sample_rate))
        self.discard = 2
        self._emit("device", self.device_info())

    def _fix_saved_freq(self, dev):
        """A saved frequency the receiver can't tune (e.g. kHz typed as MHz in an older version) makes the RSP
        refuse to start at all, so bring it back into range before the radio is opened."""
        try:
            lo, hi = dev.freq_range()
        except Exception:
            lo, hi = 1e3, 2e9
        f = int(self.freq)
        if lo <= f <= hi:
            return
        g = f
        while g > hi and g >= 1000:
            g //= 1000                        # 131725000000 -> 131725000 (131.725 MHz)
        if not (lo <= g <= hi):
            g = int(SETTINGS_DEFAULTS["frequency"]) if lo <= SETTINGS_DEFAULTS["frequency"] <= hi else int(lo)
        log.warning("saved frequency %d Hz is outside %s's range - using %d Hz", f, dev.label, g)
        self.freq = g
        self.s["frequency"] = g
        self._emit("event", {"level": "warn", "text": f"The saved frequency was out of range - reset to {g / 1e6:,.4f} MHz"})

    def device_info(self):
        if not self.dev:
            return {}
        i = self.dev.info()
        i["sample_rate"] = self.dev.sample_rate
        i["center"] = self.dev.center
        i["antenna"] = self.s["antenna"] or getattr(self.dev, "antenna", "") or ""     # the input in use, so the GUI can show it
        i["antenna_hf"] = self.s.get("antenna_hf", "")
        i["soapy"] = devices.soapy_status()
        return i

    # ------------------------------------------------------------------ tuning
    def _hw_center_for(self, f, fs):
        if self.decoders.active == "adsb":
            return int(f)                     # ADS-B uses the whole 2 MHz around 1090 MHz
        if self.decoders.active == "ais":
            from .ais import AIS_CENTRE
            return AIS_CENTRE                 # both ship channels, 100 kHz clear of the centre
        # keep the wanted signal away from the DC spike at the centre
        return int(f + fs * 0.25)

    HF_LIMIT = 30_000_000

    def _hotspot_gain(self, f):
        """Your own hotspot sits right next to the receiver, so its signal is huge: on its frequency use the hotspot's
        own RF gain (1 dB until you pick another), and put your normal gain back when you tune away.  Done here in
        the radio, not in the screen, so it also holds straight after a restart and on every screen."""
        hf = int(self.s.get("hotspot_freq") or 0)
        on = bool(hf) and abs(int(f) - hf) < 3000 and self.job is None
        was = getattr(self, "_on_hot", False)
        if on == was:
            return
        self._on_hot = on
        if on:
            self._gain_away = float(self.s["rf_gain"])
            g = self.s.get("hotspot_gain")
            g = 1.0 if g is None else float(g)
        else:
            g = float(getattr(self, "_gain_away", self.s["rf_gain"]))
        self.s["rf_gain"] = g
        self.ag_cur = None
        if self.dev and not (self.s.get("agc") or getattr(self.dev, "agc", False)):
            self.dev.set_gain(g)
        log.info("RF gain %.1f %s", g, "for your hotspot" if on else "back from the hotspot")

    def _health_alert(self, title, text):
        log.warning("station health: %s - %s", title, text)
        self._emit("event", {"level": "warn", "text": f"{title}. {text}"})
        self._emit("health", {"title": title, "text": text})

    def _health_pass(self, rx, rec):
        """A pass has been logged: compare its background noise with that receiver's usual."""
        try:
            self.health.pass_noise(rx, rec.get("noise"), rec.get("gain"), rec.get("name", ""),
                                   float(self._nominal_freq({"sat": rec.get("sat")}) or 137.9e6) / 1e6)
        except Exception:                                  # noqa: BLE001
            log.exception("station health")

    def _health_tick(self, now):
        """Every 10 s: the main receiver's overload count and whether ADS-B hears anything."""
        if now - self._health_t < 10:
            return
        self._health_t = now
        miss = getattr(self, "_dev_missing", None)
        if miss and now - getattr(self, "_miss_t", 0) > 30 and self.job is None and not getattr(self, "_miss_busy", False):
            self._miss_t = now
            self._miss_busy = True            # a scan of every USB radio takes seconds: never on the thread that plays the sound
            threading.Thread(target=self._look_for_main, args=(miss,), name="main-rx-look", daemon=True).start()
        self._retry_receivers(now)
        dev = self.dev
        if dev is not None and getattr(dev, "kind", "") == "sdrplay":
            self.health.overloads(getattr(dev, "overloads", None))
            self._loss_tick(dev, now)
        on = getattr(self.decoders, "active", None) == "adsb"
        self.health.adsb(on, self.adsb.tracker.stats(now).get("msgs") if on else None)
        self._warmup_tick(now)
        self._lock_keeper(now)

    EXTRA_RX = (("rx3", "Discone receiver"), ("rx4", "L-band dongle receiver"), ("rx5", "ADS-B dongle receiver"))
    RETRY_FIRST_S, RETRY_S = 25.0, 60.0

    def rx_lent(self, attr):
        """The discone's dongle is out on loan (an ISS or space pass, helping the dipole, SDR++ on another PC): not running is right."""
        if attr != "rx3":
            return False
        for nm in ("issrx", "passrx3"):
            r = getattr(self, nm, None)
            if r is not None and r.busy():
                return True
        return getattr(getattr(self, "rx3", None), "share", None) is not None

    def _retry_receivers(self, now):
        """A receiver that is switched on but not running (its dongle was missing or refused to open) is started again every minute.
        This never happened until 29 Dec 2026: the timer compared "now" with "now - 50", so it never reached 60 seconds, and one
        refused open after an update left the discone off for good with nothing in the log.  A dongle on loan is left alone."""
        down = self.__dict__.setdefault("_rx_down", {})
        for attr, title in self.EXTRA_RX:
            rx = getattr(self, attr, None)
            if rx is None:
                continue
            st = down.setdefault(attr, {"since": None, "tried": 0.0, "alert": 0.0, "said": None, "up": None})
            if not rx.cfg()["enabled"] or self.rx_lent(attr):
                st.update(since=None, said=None)
                continue
            if rx.run:
                st["since"] = None
                if st["said"] is not None and not rx.error:
                    st["up"] = st["up"] or now
                    if now - st["up"] >= 15:             # really up, not just being tried
                        log.info("%s: running again", title)
                        st["said"] = None
                continue
            st["up"] = None
            if st["since"] is None:
                st["since"] = now
            why = rx.error or "it stopped"
            if why != st["said"]:                            # once per reason, not once a minute
                st["said"] = why
                log.warning("%s is not running: %s - trying again every minute", title, why)
            if now - st["since"] < self.RETRY_FIRST_S or now - st["tried"] < self.RETRY_S:
                continue
            if st["tried"] and now - st["tried"] < 600 and now - st["alert"] > 3600:      # a retry has already failed: worth telling
                st["alert"] = now
                self._health_alert(title + " not running", why + " \u2013 AndySDR tries again every minute.")
            st["tried"] = now
            threading.Thread(target=rx.restart, name=attr + "-retry", daemon=True).start()

    def _loss_tick(self, dev, now):
        """Samples the RSP lost since the last look go into the log, and on screen at most every 5 minutes.  A decoder needs an
        unbroken stream, and until 27 Dec a loss left no trace: STD-C just would not lock at 4.8 and 6 MS/s."""
        full, gap = int(getattr(dev, "lost_full", 0)), int(getattr(dev, "lost_gap", 0))
        was = getattr(self, "_loss_seen", None)
        self._loss_seen = (id(dev), full, gap)
        if was is None or was[0] != id(dev):
            was = (id(dev), 0, 0)
        d_full, d_gap = full - was[1], gap - was[2]
        if d_full <= 0 and d_gap <= 0:
            return
        fs = float(dev.sample_rate or 1)
        log.warning("%s at %.2f MS/s lost samples in the last 10 s: %.0f ms because the PC was too slow, %.0f ms on the way from "
                    "the receiver (USB)", dev.label, fs / 1e6, 1000 * d_full / fs, 1000 * d_gap / fs)
        if (d_full + d_gap) / fs > 0.02 and now - getattr(self, "_loss_told", 0) > 300:
            self._loss_told = now
            self._emit("event", {"level": "warn", "text": f"The main receiver is losing samples at {fs / 1e6:g} MS/s, which spoils "
                                                          "decoding - choose a lower Sample rate (Settings > Receivers) if it goes on"})

    def _look_for_main(self, miss):
        """Is the saved main receiver back?  The scan runs here, off the radio thread (while it ran on that thread, sound
        and waterfall froze for a few seconds every 30 s whenever the main dongle was unplugged); the switch itself
        goes back onto the radio thread."""
        try:
            if self._main_is_present(miss):
                self.call(self._main_is_back, miss)
        except Exception:                                  # noqa: BLE001
            log.exception("looking for the main receiver")
        finally:
            self._miss_busy = False

    SOAPY_LOOK_S = 300      # a saved Soapy receiver (HackRF, Airspy...) is looked for this seldom

    def _main_is_present(self, miss):
        """Is the saved main receiver plugged in again?  Done with the lightest look there is for its kind.  Until 2.3.34
        this was a full scan of every driver (SDRplay's API, every RTL dongle, then Soapy's HackRF / Airspy / Lime /
        remote / RTL modules) each 30 s, on top of the dongles that were streaming.  AndySDR crashed twice on 21 Dec
        (16:00 in the SDRplay stream, 19:08 in the discone's numpy code), each a long time into a spell with the main
        dongle unplugged and that scan running.  The cause is not proven; the scan was the one thing that touched every
        driver while all of them were busy, so it no longer does."""
        key = str(miss or "")
        kind = key.split(":", 1)[0]
        if kind in ("rtlsdr", "rtlpos"):
            n = devices.rtl_device_count()              # a count of the USB list, nothing opened
            if n is None:
                return False
            last = getattr(self, "_miss_seen", None)
            if last is not None and last[0] == key and last[1] == n:
                return False                             # nothing plugged in or out since the last look
            self._miss_seen = (key, n)
            return any(d.key == key for d in devices.list_rtl_native(with_positions=(kind == "rtlpos")))
        if kind == "sdrplay":
            from . import sdrplay
            return any(d.key == key for d in sdrplay.list_sdrplay())
        now = time.time()
        if now - getattr(self, "_miss_soapy_t", 0) < self.SOAPY_LOOK_S:
            return False
        self._miss_soapy_t = now
        return any(d.key == key for d in devices.list_devices(self.s.get("rtl_tcp_servers", [])))

    def _main_is_back(self, miss):
        if getattr(self, "_dev_missing", None) != miss or self.job is not None:     # chosen another meanwhile / a job started
            return
        self._miss_seen = None                         # if opening it fails, the next look checks again
        try:
            log.info("main receiver %s is back - switching to it", miss)
            self.refresh_devices()
            self._open_device(miss)
            if not getattr(self, "_dev_missing", None):
                self._emit("event", {"level": "info", "text": f"Main receiver is back: {self.dev.label}"})
                self.call(self.resume_run)
        except Exception:                                  # noqa: BLE001
            log.exception("looking for the main receiver")

    LOCK_KEEP_RESTART_S = 150      # STD-C / AERO unlocked this long on one frequency: restart its decoder once
    LOCK_KEEP_GAP_S = 600          # ... and not again for this long (a weak channel is not hammered)
    LOCK_AFTER_CENTRE_S = 45       # it locks within 25 s of an auto-centre, or it is stuck on the old place (28 Dec: 3 minutes of nothing)

    def _lock_keeper(self, now):
        """Keeps L-band decoding locked without ever moving you off the channel you chose. While locked it remembers the
        frequency (offered as "back to last lock" on screen). Unlocked for 2.5 minutes on a carrier that is there: the
        decoder is restarted once - a stalled decoder never relocks by itself. Frequency changes stay yours."""
        try:
            a = getattr(self.decoders, "aero", None)
            if getattr(self.decoders, "active", None) != "aero" or a is None or self.dev is None:
                self._lk = None
                return
            lk = getattr(self, "_lk", None)
            f = int(self.freq)
            if lk is None or abs(lk["f"] - f) > 5000:       # new channel (you tuned, or a scan moved it): start counting
                lk = self._lk = {"f": f, "since": now, "restarted": 0.0}
            if bool((a.stats or {}).get("lock")):
                lk["since"] = now
                last = self.s.get("aero_last_lock") or {}
                if abs((last.get("freq") or 0) - f) > 500 or now - (last.get("t") or 0) > 60:
                    self.s["aero_last_lock"] = {"freq": f, "sub": getattr(self.decoders, "sub", "") or "auto", "t": now}
                    self._learn_lock(f, now)
                return
            m = a.measurement() if hasattr(a, "measurement") else None
            snr = (m[1] if m and len(m) > 1 else None) if m else None
            moved = getattr(self, "_recentre_t", 0) or 0
            stuck = lk["since"] <= moved and lk["restarted"] < moved and now - moved > self.LOCK_AFTER_CENTRE_S
            if ((stuck or (now - lk["since"] > self.LOCK_KEEP_RESTART_S and now - lk["restarted"] > self.LOCK_KEEP_GAP_S))
                    and snr is not None and snr >= 6):          # only when a carrier is really there to lock on to
                lk["restarted"] = now
                sub = getattr(self.decoders, "sub", "") or "auto"
                log.info("lock keeper: %.4f MHz unlocked for %.0f s with a carrier %.0f dB up - restarting the %s decoder",
                         f / 1e6, now - lk["since"], snr, sub)
                self.call(lambda: self.decoders.start("aero", sub))
        except Exception:                                  # noqa: BLE001
            log.exception("lock keeper")

    @staticmethod
    def _chan5(f):
        return str(int(round(f / 5000.0)) * 5000)            # L-band channels are 5 kHz apart

    LBAND = (1.5e9, 1.7e9)

    def _learn_lock(self, f, now):
        """Where each L-band channel really is on this receiver (its crystal puts all of them off by the same small part), and
        which aerial input it came in on."""
        ant = str(getattr(self, "_ant_now", None) or self.s.get("antenna") or "")
        if ant and ant != self.s.get("antenna_lband"):
            self.s["antenna_lband"] = ant
        d = {k: v for k, v in (self.s.get("aero_locks") or {}).items() if now - v.get("t", 0) < 14 * 86400}
        d[self._chan5(f)] = {"freq": int(f), "t": now, "dev": getattr(self.dev, "key", "")}
        self.s["aero_locks"] = dict(sorted(d.items(), key=lambda kv: -kv[1]["t"])[:30])

    def _lock_start(self, f, now=None):
        """The channel button says 1537.100, this RSP2 locks on 1537.1018: start there, and the decoder locks at once instead of being
        moved while it is searching."""
        now = now or time.time()
        v = (self.s.get("aero_locks") or {}).get(self._chan5(f))
        if v is None:
            last = self.s.get("aero_last_lock") or {}
            v = dict(last, dev=getattr(self.dev, "key", "")) if last.get("freq") else None
        if not v or v.get("dev") != getattr(self.dev, "key", "") or now - v.get("t", 0) > 14 * 86400 or not 50 < abs(v["freq"] - f) <= AUTO_CENTRE_MAX:
            return None
        log.info("L-band: %.4f MHz locked on %.4f MHz last time: starting there", f / 1e6, v["freq"] / 1e6)
        return int(v["freq"])

    def _warmup_tick(self, now):
        """Cold-start drift: while AERO / STD-C is locking, keep the VFO on the carrier by itself and learn the drift."""
        if getattr(self.decoders, "active", None) != "aero" or self.dev is None:
            return
        a = self.decoders.aero
        m = a.measurement() if a else None
        if not m:
            return
        off, snr = m[0], (m[1] if len(m) > 1 else 0)
        locked = bool((a.stats or {}).get("lock"))
        key = self.dev.key
        stdc = getattr(a, "mode", "stdc") == "stdc"
        if snr is not None and snr > 6 and (locked or stdc):      # an AERO reading may be a neighbour: nothing to learn from
            self.warmup.record(key, self.freq, off if not locked else 0.0)
        if locked or snr is None or snr < 6:
            return
        # Auto-centre only for genuine cold-start drift: a small-to-moderate offset.  A large offset is almost always a
        # stronger neighbouring carrier the estimator latched onto when STD-C is weak - never auto-jump to it (the
        # manual Centre button can still make a bigger correction when the user asks for one).
        if not stdc and not self._aero_settle(off, now):
            return
        if AUTO_CENTRE_MIN < abs(off) <= AUTO_CENTRE_MAX and now - getattr(self, "_recentre_t", 0) > 18:
            self._recentre_t = now
            log.info("warm-up auto-centre: %+.0f Hz (snr %.0f)", off, snr)
            self.call(lambda: self._do_aero_centre(AUTO_CENTRE_MAX))

    AERO_AGREE_HZ, AERO_APART_S = 150.0, 4.0

    def _aero_settle(self, off, now):
        """May an AERO channel be centred by itself?  Once for the frequency you chose, and only when two readings a few seconds
        apart find the carrier in the same place.  AERO channels have neighbours a few kHz either side and some signals are much
        wider than the decoder's channel, so the reading hops about: on 1 Jan the main radio was moved nine times in four
        minutes (-1055, +2460, +1116, -1225 Hz) and never locked.  STD-C is one lone carrier and is still followed."""
        st = getattr(self, "_aero_c", None)
        if st is None or abs(self.freq - st["f"]) > 2:           # you tuned (or the decoder was started somewhere else)
            st = self._aero_c = {"f": self.freq, "done": False, "off": None, "t": 0.0}
        if st["done"] or not AUTO_CENTRE_MIN < abs(off) <= AUTO_CENTRE_MAX:
            return False
        if st["off"] is None or abs(st["off"] - off) > self.AERO_AGREE_HZ:
            st["off"], st["t"] = off, now
            return False
        if now - st["t"] < self.AERO_APART_S or now - getattr(self, "_recentre_t", 0) <= 18:
            return False
        st["done"] = True
        st["f"] = int(round(self.freq + off))                    # where it will be: the same choice of yours, not a new one
        return True

    def _do_aero_centre(self, limit=None):
        a = self.decoders.aero
        if not a or self.decoders.active != "aero":
            return
        m = a.measurement()
        if not m or abs(m[0]) < 5:
            return
        if limit is not None and abs(m[0]) > limit:    # the carrier moved out of the drift window since we scheduled this
            return
        self._stop_scan()
        self.channel = None
        self._tune(int(round(self.freq + m[0])))
        st = getattr(self, "_aero_c", None)
        if limit is not None and st and st["done"]:
            st["f"] = self.freq                       # the reading may have moved a few Hz since
        self._push_state(True)

    def _warmup_preapply(self, f):
        """When a decoder starts during warm-up, shift the tune by the learned drift so it lands on the carrier sooner."""
        try:
            if self.dev is None or not self.s.get("warmup_cal", True):
                return f
            ppm = self.warmup.predict_ppm(self.dev.key)
            if not ppm:
                return f
            shift = int(round(f * ppm / 1e6))
            if abs(shift) > 50:
                log.info("warm-up pre-apply: %+d Hz (%.2f ppm) on %s", shift, ppm, self.dev.label)
                return f + shift
        except Exception:                              # noqa: BLE001
            log.exception("warm-up pre-apply")
        return f

    def _adsb_gain(self):
        """ADS-B keeps an RF gain of its own: aircraft 50-100 miles away need far more gain than a local repeater, and
        the knob is usually left wherever the last job put it.  Starting ADS-B switches to the gain you last used for
        it (this receiver's highest until you choose one), and stopping ADS-B puts your normal gain back.  Checked
        once a second, so every way ADS-B can start or stop is covered."""
        on = getattr(getattr(self, "decoders", None), "active", None) == "adsb" and self.dev is not None
        was = getattr(self, "_on_adsb", False)
        if on == was:
            return
        self._on_adsb = on
        if on:
            self._gain_pre_adsb = float(self.s["rf_gain"])
            g = (self.s.get("adsb_gain") or {}).get(getattr(self.dev, "key", ""))
            g = float(self.dev.gain_range()[1]) if g is None else float(g)
        else:
            g = float(getattr(self, "_gain_pre_adsb", self.s["rf_gain"]))
            if getattr(self, "_on_hf", None):
                # ADS-B stopped because a job moved to HF: the HF gain is already set - keep it, and let your normal
                # gain come back when the radio leaves HF
                self._gain_pre_hf = g
                log.info("ADS-B off on HF - keeping the HF gain, %.1f comes back after", g)
                return
        self.s["rf_gain"] = g
        self.ag_cur = None
        # a scheduled capture (a satellite pass) sets its own gain: leave the receiver alone while it runs
        if self.dev and self.job is None and not (self.s.get("agc") or getattr(self.dev, "agc", False)):
            self.dev.set_gain(g)
            log.info("RF gain %.1f %s", g, "for ADS-B" if on else "back from ADS-B")
        else:
            log.info("knob gain %.1f %s - the receiver keeps the job's gain until it ends", g,
                     "for ADS-B" if on else "back from ADS-B")
        self._push_state(True)

    def _auto_antenna(self, f):
        """HF antenna: below 30 MHz use the antenna input picked for HF (e.g. the RSP2's Hi-Z port with a long wire),
        above it the normal one.  Returns True when the input was changed."""
        hf = str(self.s.get("antenna_hf") or "")
        # ADS-B on the RSP2: the input the 1090 MHz aerial is plugged into (the HF loop stays on its own port)
        ad = str(self.s.get("adsb_antenna") or "") if (f >= self.HF_LIMIT and getattr(getattr(self, "decoders", None), "active", None) == "adsb") else ""
        # L-band: the input it locked on last time (28 Dec: the box was changed on shortwave, and L-band came back on the HF loop)
        lb = str(self.s.get("antenna_lband") or "") if self.LBAND[0] <= f <= self.LBAND[1] else ""
        if not (hf or ad or lb) or not self.dev:
            return False
        want = ad or lb or (hf if f < self.HF_LIMIT else str(self.s.get("antenna") or ""))
        if not want or want == getattr(self, "_ant_now", None):
            return False
        try:
            if want not in (self.dev.antennas() or []):
                return False
        except Exception:      # noqa: BLE001
            return False
        self.dev.set_antenna(want)
        self._ant_now = want
        self._hf_gain_switch(f < self.HF_LIMIT, want)
        log.info("antenna: %s (%s 30 MHz)", want, "below" if f < self.HF_LIMIT else "above")
        self._emit("event", {"level": "info", "text": f"Antenna input: {want}"})
        return True

    def _hf_gain_switch(self, hf, ant):
        """HF keeps an RF gain of its own, per antenna input: a passive loop on one port needs far more gain than a long
        wire on Hi-Z, and both far more or less than the VHF/UHF discone.  Going below 30 MHz switches to the gain you
        last used there on that input (the knob stays as it is the first time); coming back up puts your normal gain
        back.  A capture that sets its own gain (a satellite pass) is left alone."""
        was = getattr(self, "_on_hf", None)
        self._on_hf = ant if hf else None
        if bool(hf) == bool(was) and (not hf or ant == was):
            return
        try:
            if self.s["rf_gain"] is None:
                return
        except KeyError:
            return
        if hf:
            if not was:
                self._gain_pre_hf = float(self.s["rf_gain"])
            g = (self.s.get("hf_gain") or {}).get(str(ant))
            if g is None:
                return
        else:
            g = getattr(self, "_gain_pre_hf", None)
            if g is None:
                return
        g = float(g)
        self.s["rf_gain"] = g
        self.ag_cur = None
        if self.dev and self.job_gain is None and not (self.s.get("agc") or getattr(self.dev, "agc", False)):
            self.dev.set_gain(g)
        log.info("RF gain %.1f %s", g, f"for HF on {ant}" if hf else "back from HF")
        self._push_state(True)

    def _tune(self, f, mode=None, force=False):
        f = int(f)
        if self.dev:
            lo, hi = self.dev.freq_range()
            if not (lo <= f <= hi):
                # a mistyped frequency (e.g. kHz typed as MHz) must never reach the receiver: the RSP refuses it and locks up
                log.warning("refused to tune to %d Hz - outside %s's range (%d - %d Hz)", f, self.dev.label, lo, hi)
                self._emit("event", {"level": "warn", "text": f"{f / 1e6:,.4f} MHz is outside what this receiver can tune "
                                                              f"({lo / 1e6:g} - {hi / 1e6:g} MHz) - check the frequency you typed"})
                return False
        if f != self.freq:
            self.tones.reset()                    # a new station: its tone is found afresh
            self.seltones.reset()
            self.navtex.reset()
            self.rds.reset()
            self.meteors.reset_audio()
            self.mpt.reset()
            self.tone_t = 0.0
        if self.decoders.active in ("goes", "metop") and abs(f - self.freq) > 1000000:
            self.decoders.stop()              # moved off the GOES channel
        if self.decoders.active == "aero" and abs(f - self.freq) > 1000000:
            self.decoders.stop()              # moved off the Inmarsat L-band channels
        if self.decoders.active == "meshsdr" and abs(f - self.freq) > 100000:
            self.decoders.stop()              # tuned away from the MeshCore channel
        if self.decoders.active == "ism" and abs(f - self.freq) > 1000000:
            self.decoders.stop()              # moved off the sensor band: rtl_433 would only be listening to nothing
        if self.decoders.active == "adsb" and abs(f - ADSB_FREQ) > 1000000:
            self.decoders.stop()              # tuned away from 1090 MHz: the aircraft decoder is no use here
        if self.decoders.active == "ais" and abs(f - 162000000) > 1000000:
            self.decoders.stop()              # tuned away from the ship channels
        if (self.decoders.active == "hfdl" and not getattr(self, "_hfdl_own", False) and self.decoders.hfdl
                and abs(f - self.decoders.hfdl.center) > 20000):
            self.decoders.stop()              # moved off the HFDL window by hand: its channels are no longer in the samples
            self._hfdl_hop = None
        if abs(f - self.freq) > 1000:
            self._auto_reset()
        fs = self.dev.sample_rate if self.dev else 2400000
        if mode and mode in MODES and mode != self.mode:
            self.mode = mode
            if self.rx:
                self.rx.set_mode(mode)
        self.freq = f
        if self.dev:
            try:
                self._hotspot_gain(f)
            except Exception:      # noqa: BLE001
                swallowed(log, "engine:hotspot_gain")
            if self._auto_antenna(f):
                force = True
            off = f - self.dev.center
            if force or abs(off) > fs * 0.42 or (abs(off) < 15000 and self.decoders.active != "adsb"):
                self.dev.set_center(self._hw_center_for(f, fs))
                self.discard = 2
                self.spec_fresh = False
                return True
        return False

    # ------------------------------------------------------------------ auto-identify
    def _auto_reset(self):
        self.classifier.reset(forget=True)
        self.classifier.history.clear()
        self.auto_gen += 1
        self.sstv_watch = None
        self.auto_mode_lock = False
        self.auto_mode_vote = (None, 0)
        self.auto_mode_t = 0.0
        self.auto_mode_swaps = 0
        if self.auto_mode_prev:              # put back the mode auto-identify changed
            if self.rx and self.auto_mode_prev != self.mode:
                self.mode = self.auto_mode_prev
                self.rx.set_mode(self.mode)
            self.auto_mode_prev = None
        if self.signal is not None:
            self.signal = None
            self._emit("signal", None)
        if self.auto_owned and self.decoders.active:
            self.decoders.stop()
        self.auto_owned = False

    def set_auto_identify(self, on):
        def do():
            self.s["auto_identify"] = bool(on)
            self.s.save()
            if not on:
                self._auto_reset()
            self._push_state(True)
        self.call(do)

    def _decoder_junk(self, dec):
        """Called from the audio thread by a picture decoder that made junk three times in a row (static or a data
        signal that looks a little like fax). Only noted here; _auto_feed acts on it."""
        self.junk_dec = dec

    def _handle_junk(self):
        jd = self.junk_dec
        if not jd:
            return
        self.junk_dec = None
        if self.auto_owned and self.decoders.active == jd:
            # Auto-identify started it, so Auto-identify stops it (a scheduled capture or a memory channel you
            # chose keeps listening - it only drops the junk pictures). It will not start there again for 10 minutes.
            self.decoders.stop()
            self.auto_owned = False
            self.auto_block[(jd, int(self.freq // 1000))] = time.time() + 600
            self._emit("event", {"level": "info", "text": "Auto: this is not really weather fax (static or a data "
                                                          "signal) - decoder stopped, no picture saved"})
            self._push_state(True)

    def _auto_feed(self, out):
        self._handle_junk()
        if self.decoders.active in ("adsb", "ft8", "wspr", "rtty", "goes", "metop", "meshsdr", "ism", "aero", "hfdl", "ais", "funcube", "satpkt"):
            return
        # a WSPR dial frequency in USB: start the WSPR decoder (WSPR signals are often too weak to open the squelch)
        if (self.s.get("auto_identify", True) and self.decoders.active in (None, "") and not self.job
                and self.mode == "USB" and "wspr" not in self.auto_failed and self.scan["state"] in ("manual", "hold")):
            from . import wspr as _wspr
            band = _wspr.match_dial(self.freq, 300)
            if band:
                if self.decoders.start("wspr", "auto"):
                    self.auto_owned = True
                    self._emit("event", {"level": "info", "text": f"Auto: WSPR {band} dial frequency – WSPR decoder started"})
                    self._push_state(True)
                else:
                    self.auto_failed.add("wspr")
                return
        # band plan says FT8 / FT4 here and something is on the air: start that decoder
        if (self.s.get("auto_identify", True) and self.decoders.active in (None, "") and not self.job
                and self.sq_open and "ft8" not in self.auto_failed and self.scan["state"] in ("manual", "hold")):
            m = ft8.match_freq(self.freq, self.mode)
            if m:
                ok = self.decoders.start("ft8", m[0])
                if ok:
                    self.auto_owned = True
                    self._set_signal({"kind": m[0].upper(), "label": f"{m[0].upper()} channel (band plan) – decoding",
                                      "decoder": "ft8", "stable": True, "conf": 1.0})
                    self._emit("event", {"level": "info", "text": f"Auto: {m[0].upper()} channel {m[1] / 1e6:.4f} MHz – decoder started"})
                    self._push_state(True)
                else:
                    self.auto_failed.add("ft8")
                    self._emit("event", {"level": "warn", "text": "Auto: FT8 channel found, but its decoder program "
                                                                  "(decode_ft8) is missing – see Help › Decoders"})
                return
        if not self.s.get("auto_identify", True) or self.job or self.scan["state"] not in ("manual", "hold"):
            return
        if not self.sq_open:
            self.classifier.reset()
            self.pre.clear()
            return
        if self.decoders.active in (None, ""):
            self.pre.append(out)
        # SSTV pictures start with a VIS header – watch for it continuously so none are missed
        recording_sound = self.rec is not None or bool(self.job and self.job.get("action") == "record")
        if self.decoders.active in (None, "") or (self.auto_owned and self.decoders.active != "sstv"):
            if self.mode != "WFM" and not recording_sound:        # a sound recording makes sound only - no pictures
                if self.sstv_watch is None:
                    self.sstv_watch = SstvDecoder(self.decoders.images_dir, watch_only=True)
                self.sstv_watch.process(out["audio_ungated"])
                if self.sstv_watch.state == "found":
                    mode = self.sstv_watch.vis_found
                    self.decoders.adopt_sstv(self.sstv_watch)
                    self.sstv_watch = None
                    self.auto_owned = True
                    self._set_signal({"kind": "SSTV", "label": f"SSTV picture – {mode}", "decoder": "sstv",
                                      "stable": True, "conf": 1.0})
                    self._emit("event", {"level": "info", "text": f"Auto: SSTV {mode} picture – decoding"})
                    self._push_state(True)
                    return
        got = self.classifier.collect(out)
        if got and not self.auto_busy:
            try:
                self.auto_q.put_nowait((got, self.mode, self.freq, self.auto_gen))
                self.auto_busy = True
            except queue.Full:
                pass

    def _auto_worker(self):
        """Runs the (fairly heavy) analysis off the radio thread so samples are never dropped."""
        while True:
            (iq, audio), mode, freq, gen = self.auto_q.get()
            try:
                res = self.classifier.classify(iq, audio, mode, freq)
            except Exception:
                log.exception("classify")
                res = None
            self.call(self._auto_result, res, gen)

    def _auto_result(self, res, gen):
        self.auto_busy = False
        if gen != self.auto_gen or not self.s.get("auto_identify", True) or self.job:
            return
        r = self.classifier.decide(res)
        if r and r.get("kind") == UNSETTLED and self.decoders.active == "dsd" and self.decoders.dsd_recent_sync(30):
            # the classifier cannot name it, but DSD-FME is really locked onto a digital voice signal (a steady run of
            # clean frames): the decoder's lock is the better evidence, so say that instead of "Unidentified"
            r = dict(r, kind="Digital voice", label="Digital voice – decoder locked", decoder="dsd",
                     sub=self.decoders.sub or "auto", conf=0.9)
        if r:
            key = (r.get("kind"), bool(r.get("stable")), r.get("decoder"), r.get("sub"))
            if key != getattr(self, "_auto_logged", None):       # one line per change, so a diagnostics file shows why Auto chose what it did
                self._auto_logged = key
                log.info("auto-identify: %s%s -> %s/%s  (%.4f MHz, snr %s dB, bw %s kHz, duty %s, cv %s, baud %s, line %s, dev %s, levels %s)",
                         r.get("kind"), "" if r.get("stable") else " (not yet stable)", r.get("decoder") or "-", r.get("sub") or "-",
                         self.freq / 1e6, r.get("snr"), r.get("bw"), r.get("duty"), r.get("cv"),
                         r.get("baud", "-"), r.get("line", "-"), r.get("dev", "-"), r.get("levels", "-"))
            self._auto_apply(r)

    def _set_signal(self, r):
        self.signal = r
        self._emit("signal", r)

    def _auto_apply(self, r):
        self._set_signal(r)
        if not r.get("stable"):
            return
        dec, sub = r.get("decoder") or "", r.get("sub") or "auto"
        active = self.decoders.active
        if active and not self.auto_owned:
            return                               # the user (or the memory channel) chose a decoder
        if dec and dec in self.auto_failed:
            return
        kept = getattr(self, "kept_off", None)
        if dec and kept is not None and kept.has(dec, self.freq):
            return                               # you turned it off here
        if dec and self.auto_block.get((dec, int(self.freq // 1000)), 0) > time.time():
            return
        if dec:
            if dec == "sstv" and active == "sstv":
                return
            if active == dec and (dec != "dsd" or self.decoders.sub == sub):
                return
            if active == "dsd":
                # A digital decoder that is really locked (a steady run of clean frames) is not swapped or restarted
                # because one second of the classifier looks different (DMR <-> generic 4FSK, TETRA ...).  Tuning to
                # another channel resets auto-identify, so a new signal still gets a fresh decision.
                if self.decoders.dsd_recent_sync(30):
                    return
                # a specific type (DMR, NXDN ...) is not downgraded to the generic "try everything" Auto in the first seconds
                if (dec == "dsd" and sub == "auto" and self.decoders.sub != "auto"
                        and time.time() - getattr(self.decoders, "dsd_t0", 0.0) < 20):
                    return
            mode_before = self.mode
            if r.get("mode") and r["mode"] != self.mode and r["mode"] in MODES:
                self.mode = r["mode"]
                self.rx.set_mode(self.mode)
            ok = self.decoders.start(dec, sub)
            if not ok:
                self.auto_failed.add(dec)
                if self.mode != mode_before:          # nothing to decode with – keep the user's mode
                    self.mode = mode_before
                    self.rx.set_mode(self.mode)
                self._emit("event", {"level": "warn", "text": f"Auto: {r['label']} found, but its decoder "
                                                              "program is missing – see Help › Decoders"})
                return
            self.auto_owned = True
            if dec in ("dsd", "pager", "data", "tetra", "tetrapol"):
                for past in list(self.pre):          # hand over what was heard while the signal was being identified
                    self.decoders.feed(past)
            self.pre.clear()
            if self.mode != mode_before and not self.auto_mode_prev:
                self.auto_mode_prev = mode_before
            self._emit("event", {"level": "info", "text": f"Auto: {r['label']} – decoder started"})
            self._push_state(True)
        elif active and self.auto_owned and r["kind"] in ("FM voice", "AM voice", "SSB voice"):
            # back to plain voice: stop what auto-identify started (an SSTV picture in progress is kept)
            if active == "dsd" and self.decoders.dsd_recent_sync(30):
                return                          # it locked a moment ago: a fading call can look like voice - do not drop the decoder
            if not (active == "sstv" and self.decoders.sstv and self.decoders.sstv.state == "image"):
                self.decoders.stop()
                self.auto_owned = False
                if self.auto_mode_prev and self.auto_mode_prev != self.mode:
                    self.mode = self.auto_mode_prev
                    self.rx.set_mode(self.mode)
                self.auto_mode_prev = None
                self._push_state(True)

        elif not active and r["kind"] in ("FM voice", "AM voice", "SSB voice"):
            self._auto_voice_mode(r)

    def _auto_voice_mode(self, r):
        """Plain analogue voice and no decoder: make sure the demodulator matches what is on the air.

        The hard part is not naming the mode, it is knowing when to act on the name. A bursty signal - ACARS is the
        obvious one - is silence most of the time, and the classifier goes on reading between the bursts, where
        there is nothing to read. Those readings are noise, and noise is as likely to look like FM as AM, so a
        simple "two readings in a row" vote flips the demodulator back and forth about once a second. Demodulating
        an AM signal as FM sounds exactly like bad distortion, which is how this was found.

        So: only readings taken while there is actually a signal get a vote, a run of them is needed, and there is a
        quiet period after each change. And if it still ends up changing its mind repeatedly on one frequency, it
        stops trying until you retune - a classifier that cannot decide is worse than no classifier, because it is
        corrupting the audio every time it swaps.
        """
        want = r.get("mode")
        if not want and r["kind"] == "FM voice" and self.mode in ("DIG", "DIG25"):
            want = "NFM"                     # not digital after all, but a digital demodulator is still selected
        cur = self.mode
        if (not want or getattr(self, "auto_mode_lock", False) or cur in ("WFM", "CW") or want == cur
                or (want == "NFM" and cur == "FM")):
            self.auto_mode_vote = (None, 0)
            return
        if getattr(self, "auto_mode_swaps", 0) >= AUTO_MODE_MAX_SWAPS:
            return                           # it has changed its mind too often here: leave the mode alone
        if not self._auto_on_signal(r):
            return                           # between bursts: no evidence either way, so the vote is left as it was
        now = time.time()
        if now - getattr(self, "auto_mode_t", 0.0) < AUTO_MODE_HOLD_S:
            return                           # one change at a time: give it a chance to be heard before the next
        vm, vn = getattr(self, "auto_mode_vote", (None, 0))
        vn = vn + 1 if vm == want else 1
        self.auto_mode_vote = (want, vn)
        if vn < AUTO_MODE_VOTES:
            return
        self.auto_mode_vote = (None, 0)
        self.auto_mode_t = now
        self.auto_mode_swaps = getattr(self, "auto_mode_swaps", 0) + 1
        self.mode = want
        self.rx.set_mode(want)
        what = {"NFM": "analogue FM voice", "AM": "AM voice", "USB": "upper-sideband voice", "LSB": "lower-sideband voice"}.get(want, r["kind"])
        self._emit("event", {"level": "info", "text": f"Auto: {what} – switched to {want}"})
        if self.auto_mode_swaps >= AUTO_MODE_MAX_SWAPS:
            self._emit("event", {"level": "warn", "text": "Auto: this signal keeps looking like more than one mode, "
                                                          "so the demodulator is being left alone until you retune. "
                                                          "Set the mode by hand if Auto has it wrong."})
        self._push_state(True)

    def _auto_on_signal(self, r):
        """Is there really a signal to judge, or is this the quiet between bursts?

        The squelch is the honest answer where it is set; where it is wide open, fall back on the classifier's own
        signal-to-noise figure. Either way the point is the same: do not let silence cast a vote.
        """
        if self.sq_open:
            return True
        if float(self.s.get("squelch", -119)) > -115:
            return False                     # a squelch is set and it is shut: nothing is being received
        snr = r.get("snr")
        return snr is None or float(snr) >= AUTO_MODE_MIN_SNR

    # ------------------------------------------------------------------ scheduled captures
    def begin_job(self, job):
        def do():
            if self.job is None:
                self.job_prev = {"freq": self.freq, "mode": self.mode, "decoder": self.decoders.active,
                                 "sub": self.decoders.sub, "scan": self.scan["state"],
                                 "recording": self.rec is not None,
                                 "survey": self.survey, "search_mode": self.s.get("search_mode")}
                if self.survey and self.survey.get("tag") == "hf":
                    self._hf_stash = self.survey              # the daily HF survey waits for the job and carries on after it
                self.survey = None            # a band survey is paused for the pass, not ended: no report yet
            self._stop_scan()
            self._auto_reset()
            self.channel = None
            self.job = job
            self.pass_meter, self.pass_images, self.job_gain = None, 0, None
            self.passlog.open_key = None
            if job.get("sat") and not job.get("geo"):              # a satellite pass: measure it, and use the gain picked for it
                self.pass_meter = passlog.PassMeter(self.pass_el)
                self.freq_check = freqcheck.Tracker(self._nominal_freq(job), "rx1", cur_ppm=self.s.get("ppm", 0))
                self.passlog.open_key = job["id"]
                g = job.get("gain")
                if g is not None and self.dev and not (self.s["agc"] or getattr(self.dev, "agc", False)):
                    self.job_gain = float(g)
                    self.ag_cur = None
                    self.dev.set_gain(self.job_gain)
                    log.info("pass gain %.1f (%s)", self.job_gain, job.get("gain_mode"))
            self.decoders.pass_key = job.get("id")
            self._tune(job["freq"], job.get("mode"), force=True)
            act = job.get("action")
            if act in ("wefax", "sstv", "lrpt", "goes", "metop") and self.rec:
                self.rec.close()               # picture jobs keep the picture only, not the sound
                self.rec = None
            self.decoders.pass_northbound = bool(job.get("northbound"))      # LRPT: which way the satellite is heading
            if act in ("wefax", "sstv", "lrpt", "goes", "metop", "pager", "data", "dsd", "funcube", "satpkt"):
                self.decoders.start(act, "auto")
            elif act == "record" and not self.rec:
                self.record(True)
            elif act == "sondehunt":
                self.decoders.start("sonde", "auto")
                # balloons 80-110 km away are weak: start high (the last gain that decoded one, else 80) - the hunter
                # only tests lower gains once a balloon is being decoded
                g = self.s.get("sonde_gain")
                g = 80.0 if g is None else float(g)
                g = min(sondehunt.GAIN_RANGE[1], max(sondehunt.GAIN_RANGE[0], g))
                self.hunt = SondeHunter(start_gain=g)
                if self.dev and not (self.s["agc"] or getattr(self.dev, "agc", False)):
                    self.job_gain = g
                    self.dev.set_gain(g)
                log.info("weather balloon hunt started, gain %.0f", g)
            self._push_state(True)
        self.call(do)

    def _hunt_tick(self, spec_db, fs, now):
        """The balloon hunter looks at the spectrum once a second and says where to look, what to try, what gain."""
        h = self.hunt
        if h is None or not self.job or not self.dev or now - self._hunt_t < 1.0 or self.discard:
            return
        self._hunt_t = now
        if now - getattr(self, "_sh_t", 0) > 600 and not getattr(self, "_sh_busy", False):
            lat, lon = self.s.get("adsb_lat"), self.s.get("adsb_lon")
            if lat is not None and lon is not None and self.s.get("sondehub_auto", False):   # off by default: do not poll the SondeHub API in the background (issue #3). Use the manual lookup instead.
                self._sh_t, self._sh_busy = now, True

                def get(lat=float(lat), lon=float(lon), hunt=h):
                    try:
                        hints = sondehub.fetch(lat, lon, float(self.s.get("sondehub_km", 350)))
                        if hints is not None and self.hunt is hunt:
                            new = {x["serial"] for x in hints} - {x["serial"] for x in hunt.hints}
                            hunt.set_hints(hints)
                            for x in hints:
                                if x["serial"] in new:
                                    self._emit("event", {"level": "info", "text":
                                               f"SondeHub: balloon {x['serial']} up on {x['freq'] / 1e6:.3f} MHz, "
                                               f"{x['km']:.0f} km away, {x['alt'] / 1000:.1f} km high"})
                    finally:
                        self._sh_busy = False
                threading.Thread(target=get, daemon=True, name="sondehub").start()
        son = getattr(self.decoders, "sonde", None)
        for c in h.tick(now, spec_db, self.dev.center, fs, son.frames if son else 0):
            if "center" in c:
                self.freq = int(c["center"])
                self.dev.set_center(int(c["center"]))
                self.discard = 2
                self.spec_fresh = False
            elif "tune" in c:
                self._tune(int(c["tune"]), "NFM", force=True)
            elif "gain" in c and not (self.s["agc"] or getattr(self.dev, "agc", False)):
                self.job_gain = float(c["gain"])
                self.ag_cur = None
                self.dev.set_gain(self.job_gain)
            elif "event" in c:
                log.info("balloon hunt: %s", c["event"])
                self._emit("event", {"level": "info", "text": c["event"]})
        self._push_state()

    def _pass_tick(self, spec_db, fs, now):
        m = self.pass_meter
        if m is None or not self.job or now - m._last < 1.0 or not self.dev:
            return
        half = passlog.BAND_HALF_HZ.get(self.job.get("action"), 20e3)
        snr = passlog.band_snr(spec_db, self.dev.center, fs, self.freq, half)
        m.add_noise(float(np.median(spec_db)))
        m.add(now, snr, self.job_gain if self.job_gain is not None else (None if self.s["agc"] else float(self.s["rf_gain"])))
        self._deaf_check(m, now)
        fc = self.freq_check
        if fc is not None and now - getattr(self, "_fc_t", 0.0) >= FREQ_CHECK_EVERY_S:
            self._fc_t = now
            try:
                off = freqcheck.carrier_offset(spec_db, self.dev.center, fs, self.freq, half)
                look = self.pass_el(now) if callable(getattr(self, "pass_el", None)) else None
                fc.add(now - m.t0, off, el=(look[0] if look else None),
                       doppler=(self.freq - fc.freq) if fc.freq else None)
            except Exception:                              # noqa: BLE001
                log.exception("frequency check")

    def _deaf_check(self, m, now):
        """Once, 20-40 s into a pass: if the main receiver's background noise is far below its usual at this gain, it is
        hearing only itself (seen 3 Dec 18:58, after a day of antenna switching). Restart it once rather than lose the pass."""
        if getattr(m, "_deaf_done", False) or now - m.t0 < 20 or len(m.noise) < 15:
            return
        m._deaf_done = True
        try:
            gain = self.job_gain if self.job_gain is not None else float(self.s["rf_gain"])
            noise = float(np.median(m.noise[-15:]))
            if not self.health.deaf("rx1", noise, gain):
                return
            log.warning("pass: main receiver hears only itself (noise %.0f dB at gain %.0f) - restarting it", noise, gain)
            self._emit("event", {"level": "warn", "text": "Main receiver went quiet at the start of the pass - restarting it"})
            self._reopen_req = True
        except Exception:                                  # noqa: BLE001
            log.exception("deaf check")

    def _reopen_now(self):
        """Restart the main receiver in place (from the read loop) and put the job's frequency, aerial and gain back."""
        self._reopen_req = False
        self._open_device(self.dev.key)
        self._auto_antenna(self.freq)
        if self.job_gain is not None and self.dev and not (self.s["agc"] or getattr(self.dev, "agc", False)):
            self.dev.set_gain(self.job_gain)
        self._tune(self.freq, self.mode, force=True)
        self.discard = 2

    def _nominal_freq(self, job):
        """The satellite's own frequency, before any Doppler correction - what the error is measured against."""
        try:
            return float(self.scheduler.sats.cfg()[job["sat"]]["freq"])
        except Exception:                                  # noqa: BLE001
            return float(job.get("freq") or 0.0)

    def _finish_pass(self, job, why):
        meter, self.pass_meter = self.pass_meter, None
        fc, self.freq_check = self.freq_check, None
        self.passlog.open_key = None
        had_gain, self.job_gain = self.job_gain, None
        if had_gain is not None and self.dev:                       # the knob's gain comes back
            self.ag_cur = None
            self.dev.set_gain(float(self.s["rf_gain"]))
        if not job or meter is None:
            return
        sm = meter.summary()
        rec = {"key": job["id"], "sat": job["sat"], "name": str(job["name"]).split(" pass")[0], "action": job.get("action"),
               "start": int(meter.t0), "end": int(time.time()), "max_el": job.get("max_el"), "gain_mode": job.get("gain_mode"),
               "stopped": why, "images": self.pass_images, **sm}
        fres = fc.result() if fc is not None else None
        if fres:
            rec["freq_check"] = {k: fres[k] for k in ("median", "ppm", "spread", "n", "verdict")}
            log.info("%s", freqcheck.sentence(fres))
            if fres["verdict"] in ("oscillator", "orbit"):
                self._emit("event", {"level": "warn", "text": freqcheck.sentence(fres)})
        elif fc is not None:
            log.info("frequency check: no reading – %d usable readings, need %d", len(fc.rows), freqcheck.MIN_READINGS)
        rec.update(passlog.pass_tags(job.get("max_el"), self._nominal_freq(job), self.s.get("lrpt_filter", True)))
        if rec.get("gain") is None and had_gain is not None:
            rec["gain"] = round(had_gain, 1)
        if job.get("sat") in ("iss", "umka") and job.get("action") == "sstv" and self.pass_images:
            try:
                if self.scheduler.sats.iss_event_seen(sid=job["sat"]) and job["sat"] == "iss":
                    log.info("ISS SSTV: pictures received - an ARISS event is on, every pass for the next days")
                    self._emit("event", {"level": "info", "text": "ISS SSTV event is on! A picture came down on this pass - "
                                                                 "AndySDR now takes every ISS pass for the next 3 days."})
            except Exception:                                  # noqa: BLE001
                log.exception("ISS event")
        self.pass_images = 0
        self.passlog.add(rec)
        self._health_pass("rx1", rec)
        log.info("pass report: %s peak %s deg, gain %s, SNR peak %s / typical %s dB (score %s, %d samples), %s",
                 rec["name"], rec.get("max_el"), rec.get("gain"), rec.get("snr_peak"), rec.get("snr_med"), rec.get("score"),
                 rec.get("samples", 0), self.passlog.result(rec))

    def _backfill_frames(self):
        try:
            time.sleep(8)                                # let the radio get going first
            framesnr.backfill(self.passlog, self.decoders.images_dir)
        except Exception:                                # noqa: BLE001
            log.exception("frame coverage backfill")

    def _pass_images_done(self, key, shown, total, note="", out_dir=None, fill=None):
        """SatDump finished working on a recorded pass: say how many pictures came out."""
        self.passlog.set_images(key, shown, total, note, fill)
        try:                                                # what level was actually producing frames, from the .cadu
            framesnr.for_pass(self.passlog, key, out_dir)
        except Exception:                                   # noqa: BLE001
            log.exception("frame measurement")
        self.merger.report(key, out_dir, "rx1")             # if the second receiver took this pass too, merge them
        rec = self.passlog.find(key)
        if rec:
            log.info("pass report: %s - %s", rec.get("name"), self.passlog.result(rec))
            self._emit("pass_done", {"name": rec.get("name"), "rx": "", "images": rec.get("images", 0), "fill": rec.get("fill"),
                                     "max_el": rec.get("max_el"), "poor": bool(rec.get("poor"))})
        self._emit("schedule", self.scheduler.status())

    def _merged_pass_done(self, key, rep, images):
        """The merged frames from both receivers have been turned into pictures."""
        try:
            self.passlog.set_merged(key, rep, images)
            rec = self.passlog.find(key) or {}
            mf = (rec.get("merged") or {}).get("fill")
            if mf is not None:
                self._emit("pass_done", {"name": rec.get("name"), "rx": "", "merged_fill": mf, "fill": rec.get("fill"), "images": images})
        except Exception:                                   # noqa: BLE001
            log.exception("merged pass report")
        self._emit("schedule", self.scheduler.status())

    def retune_job(self, f):
        """Nudge the frequency during a satellite pass (Doppler) without restarting anything."""
        def do():
            if not self.job:
                return
            f2 = int(f)
            if f2 == self.freq:
                return
            self.freq = f2
            fs = self.dev.sample_rate if self.dev else 2400000
            if self.dev and self._auto_antenna(f2):   # Doppler steps rarely cross 30 MHz, but never on the wrong input
                self.dev.set_center(self._hw_center_for(f2, fs))
                self.discard = 2
            elif self.dev and abs(f2 - self.dev.center) > fs * 0.42:
                self.dev.set_center(self._hw_center_for(f2, fs))
                self.discard = 2
            self._push_state()
        self.call(do)

    def end_job(self, why=None):
        def do():
            job, prev = self.job, self.job_prev or {}
            self.job, self.job_prev = None, None
            if job and job.get("action") in ("wefax", "sstv", "lrpt", "goes", "metop", "pager", "data", "dsd", "sondehunt", "funcube", "satpkt"):
                self.decoders.stop()
            if self.hunt is not None and self.hunt.found:          # a balloon was decoded: start there next time
                self.s["sonde_gain"] = round(float(self.hunt.gain), 1)
            self.hunt = None
            self.decoders.pass_northbound = False
            self._finish_pass(job, why)
            self.decoders.pass_key = None
            if job and job.get("action") == "record" and self.rec and not prev.get("recording"):
                self.rec.close()
                self.rec = None
            idle = time.time() - float(getattr(self, "last_user", 0) or 0) > float(self.s.get("adsb_idle_min", 60)) * 60
            after = str(self.s.get("after_job") or ("adsb" if self.s.get("adsb_when_idle", True) else "previous"))
            if after in ("adsb", "park", "ft8") and idle and not self.scheduler_busy():
                # nobody has touched the radio for an hour: after a job it goes to ADS-B, FT8, or parks on a quiet frequency
                if after == "ft8":
                    band, f, _mode = self.ft8hop.start(time.gmtime().tm_hour, time.time())
                    self._ft8hop_from = time.time()
                    prev = {"freq": f, "mode": "USB", "decoder": "ft8", "sub": "ft8"}
                    log.info("job over and the radio is idle - FT8 on %s", band)
                elif after == "adsb":
                    self._begin_adsb()
                    log.info("job over and the radio is idle - back to ADS-B")
                    prev = {}
                else:
                    self.decoders.stop()
                    prev = {"freq": int(float(self.s.get("park_freq") or 350e6)), "mode": "NFM"}
                    log.info("job over and the radio is idle - parked on %.3f MHz", prev["freq"] / 1e6)
            if prev:
                self._tune(prev["freq"], prev["mode"], force=True)
                if prev.get("decoder"):
                    self.decoders.start(prev["decoder"], prev.get("sub") or "auto")
                if prev.get("scan") == "scan":
                    self.start_scan()
                elif prev.get("scan") == "search":
                    sv = prev.get("survey")
                    if sv:                      # carry on with the same band survey after the pass
                        self.start_search(sv["lo"], sv["hi"], sv["step"], sv["mode"], "log")
                        self.call(lambda: setattr(self, "survey", sv))
                        self._emit("event", {"level": "info", "text": "Pass over – band survey carries on"})
                    else:
                        self.start_search(search_mode=prev.get("search_mode"))
            self._push_state(True)
        self.call(do)

    def _ft8hop_tick(self, now):
        """Once a minute while the idle FT8 hopper runs: stop it if you or a job took the radio, else maybe change band."""
        h = self.ft8hop
        if not h.on or now - self._ft8hop_t < 60:
            return
        self._ft8hop_t = now
        if self.job is not None or float(getattr(self, "last_user", 0) or 0) > getattr(self, "_ft8hop_from", now):
            h.stop()
            log.info("FT8 band-hopping stopped (the radio is being used)")
            return
        nxt = h.tick(time.gmtime(now).tm_hour, now)
        if nxt:
            band, f, mode = nxt
            log.info("idle listening: %s on %s", mode.upper(), band)
            self._tune(f, "USB", force=True)
            if self.decoders.active != mode:
                self.decoders.start(mode, "ft8" if mode == "ft8" else "auto")
            self._push_state(True)

    def scheduler_busy(self):
        """True if another capture is about to take the receiver anyway."""
        sch = getattr(self, "scheduler", None)
        try:
            return bool(sch and sch.running)
        except Exception:      # noqa: BLE001
            return False

    def offset(self):
        return self.freq - (self.dev.center if self.dev else self.freq)

    def aero_centre(self):
        """AERO: move the VFO onto the carrier the carrier finder measured (fine tuning, a few Hz)."""
        def do():
            a = self.decoders.aero
            if not a or self.decoders.active != "aero":
                self._emit("event", {"level": "warn", "text": "Start the AERO decoder first"})
                return
            m = a.measurement()
            if not m:
                self._emit("event", {"level": "warn", "text": "AERO: no carrier found yet – tune close to a narrow carrier and wait a few seconds"})
                return
            off = m[0]
            if abs(off) < 5:
                self._emit("event", {"level": "info", "text": "AERO: already centred on the carrier"})
                return
            self._stop_scan()
            self.channel = None
            self._tune(int(round(self.freq + off)))
            self._push_state(True)
            self._emit("event", {"level": "info", "text": f"AERO: moved {off:+.0f} Hz onto the carrier ({(self.freq) / 1e6:.6f} MHz)"})
        self.call(do)

    def centre_signal(self):
        """The Centre button: move the tuning onto the nearest signal, on any band (see centre.py)."""
        def moved(off, db, freq):
            def do():
                lvl, text = centre.words(off, db, freq)
                if off is not None and abs(off) >= 5:
                    if self.freq != freq:
                        return                                     # tuned by hand meanwhile: leave it there
                    self._stop_scan()
                    self.channel = None
                    self._tune(int(round(freq + off)))
                    self._push_state(True)
                self._emit("event", {"level": lvl, "text": text})
            self.call(do)

        def start():
            if self.decoders.active == "aero":
                self.aero_centre()                                 # it already measures its own carrier all the time
                return
            if self.decoders.active in centre.FIXED:
                self._emit("event", {"level": "warn", "text": "Centre: the decoder that is running needs this exact frequency – stop it first"})
                return
            self._centre_job = centre.Job(self.freq, self.mode, self.rx.bandwidth(), -self.offset(), moved)
        self.call(start)

    # ------------------------------------------------------------------ public controls
    def set_frequency(self, f, mode=None):
        def do():
            self._stop_scan()
            self.channel = None
            self._tune(f, mode)
            self._push_state(True)
        self.call(do)

    def step(self, direction):
        def do():
            if self.scan["state"] in ("scan", "search", "hold"):
                # in scan mode the arrows change direction / skip
                self.scan["dir"] = 1 if direction > 0 else -1
                self.scan["resume_at"] = 0
                if self.scan["state"] == "hold":
                    self.scan["state"] = self.scan.get("prev", "scan")
                return
            self.channel = None
            st = exact_step(self.s["step"])
            self._tune(on_grid(self.freq + direction * st, st) if st != float(self.s["step"]) else self.freq + direction * int(self.s["step"]))
            self._push_state(True)
        self.call(do)

    def set_mode(self, mode):
        def do():
            if mode in MODES:
                self.auto_mode_lock = True          # a mode chosen by hand is respected until the next retune
                self.mode = mode
                self.rx.set_mode(mode)
                self._push_state(True)
        self.call(do)

    def _remembered_bw(self, mode):
        """Width a mode starts with: the one chosen by hand for it (not in Auto - then the screens suggest one)."""
        if self.s.get("bw_auto", True):
            return 0
        return int((self.s.get("bw_modes") or {}).get(mode, 0) or 0)

    def set_bandwidth(self, hz, auto=False):
        """hz = channel filter width in Hz (0 = mode default).  auto=True: the screens are following the
        suggested width (not remembered); auto=False: chosen by hand, remembered per mode."""
        def do():
            h = int(hz or 0)
            self.s["bw_auto"] = bool(auto)
            if not auto:
                m = dict(self.s.get("bw_modes") or {})
                if h:
                    m[self.mode] = h
                else:
                    m.pop(self.mode, None)
                self.s["bw_modes"] = m
            if self.rx:
                self.rx.set_bandwidth(h)
            self._push_state(True)
        self.call(do)

    def set_gain_with_squelch(self, g, was):
        """Change the RF gain and carry the squelch with it.

        Squelch is a level in dBFS, so it only means anything against a particular gain: drop the gain by 30 dB and
        every signal drops 30 dB with it, leaving a squelch that nothing can open.  Moving the two together keeps the
        radio behaving exactly as it did, with the same signals opening it.  -120 means wide open, so leave that alone.
        """
        try:
            shift = float(g) - float(was)
        except (TypeError, ValueError):
            shift = 0.0
        sq = float(self.s["squelch"])
        moved = None
        if abs(shift) >= 0.5 and sq > -119:
            moved = max(-119.0, min(0.0, sq + shift))
            self.set_squelch(moved)
        self.set_gain(float(g))
        return moved

    def set_gain(self, g):
        def do():
            self.s["rf_gain"] = float(g)
            if getattr(self, "_on_hot", False):
                self.s["hotspot_gain"] = float(g)       # the gain you use on your hotspot is kept for next time
            if (getattr(self, "_on_adsb", False) and getattr(self.decoders, "active", None) == "adsb"   # not in the second after ADS-B stops
                    and self.dev is not None):
                ag = dict(self.s.get("adsb_gain") or {})  # ...and so is the one you use for ADS-B, per receiver
                ag[str(getattr(self.dev, "key", ""))] = float(g)
                self.s["adsb_gain"] = ag
            if getattr(self, "_on_hf", None):
                hg = dict(self.s.get("hf_gain") or {})    # ...and the one you use on HF, per antenna input
                hg[str(self._on_hf)] = float(g)
                self.s["hf_gain"] = hg
            self.ag_cur = None
            if self.dev:
                self.dev.set_gain(float(g))
            self._push_state(True)
        self.call(do)

    def _knob(self):
        """The RF gain that applies now: the knob, or the gain picked for a satellite pass."""
        return float(self.job_gain) if self.job_gain is not None else float(self.s["rf_gain"])

    # ------------------------------------------------------------------ finding the best gain
    GCAL_STUCK = 8.0           # no readings for this long means the receiver has stopped: give up on the sweep
    GCAL_SETTLE = 0.45        # seconds to let the receiver settle after a gain change
    GCAL_READ = 0.35          # ...then this long collecting noise-floor readings

    def gaincal_start(self, band=""):
        """Sweep the RF gain and find the lowest setting at which the aerial, not the receiver, is what you hear."""
        dev = self.dev
        if dev is None:
            return False, "No receiver is open."
        if self.job is not None:
            return False, "A scheduled capture is running - try again when it has finished."
        if self.scan["state"] != "manual":
            return False, "Stop scanning or searching first: the gain test needs the radio to stay on one frequency."
        if self.s["agc"] or getattr(dev, "agc", False):
            return False, "Turn the receiver's hardware AGC off first, or it will undo the test."
        if self.gcal is not None:
            return False, "The gain test is already running."
        lo, hi = dev.gain_range()
        gains = gaincal.plan(lo, hi, getattr(dev, "gain_steps", None))
        self.gcal = {"gains": gains, "i": -1, "t": 0.0, "pts": [], "buf": [], "band": str(band or ""),
                     "freq": int(self.freq), "was": self._knob(), "ovl0": int(getattr(dev, "overloads", 0) or 0),
                     "ovl_from": None, "dev": getattr(dev, "key", "") or "", "started": time.time()}
        self.ag_cur = None                                 # forget any ease-down: the sweep sets every gain itself
        log.info("gain test: %d steps from %.1f to %.1f dB at %.4f MHz", len(gains), gains[0], gains[-1], self.freq / 1e6)
        self._gcal_next(time.time())
        return True, ""

    def gaincal_stop(self, why="stopped"):
        g, self.gcal = self.gcal, None
        self.ag_cur = None                                # the auto-ease starts again from the knob
        if g and self.dev:
            try:
                self.dev.set_gain(float(g["was"]))        # put the knob back where it was
            except Exception:                             # noqa: BLE001
                swallowed(log, "engine:949")
        if g:
            self._emit("gaincal", {"running": False, "why": why})
            self._push_state(True)

    def _gcal_next(self, now):
        g = self.gcal
        g["i"] += 1
        if g["i"] >= len(g["gains"]):
            self._gcal_finish()
            return
        g["t"] = now
        g["buf"] = []
        try:
            self.dev.set_gain(float(g["gains"][g["i"]]))
        except Exception:                                 # noqa: BLE001
            log.exception("gain test")
            self.gaincal_stop("the receiver would not change gain")
            return
        self._emit("gaincal", {"running": True, "step": g["i"] + 1, "steps": len(g["gains"]),
                               "gain": g["gains"][g["i"]]})

    def _gcal_watch(self, now):
        """Abandon a sweep that has stopped getting readings.

        The sweep only advances when a block of samples arrives. If the receiver stops delivering - another program has
        grabbed it, the USB has dropped, the driver has errored - every step after that silently never happens, and the
        gain is left wherever the test last put it. That is worse than not running the test at all, so give up and put
        the gain back.
        """
        g = self.gcal
        if g is None or g["t"] <= 0.0 or now - g["t"] < self.GCAL_STUCK:
            return
        log.warning("gain test: no spectrum for %.1f s at step %d of %d - abandoning",
                    now - g["t"], g["i"] + 1, len(g["gains"]))
        self.gaincal_stop("the receiver stopped sending samples part-way through, so the test was abandoned and the "
                          "gain put back. Worth checking no other program has the receiver open, then trying again.")

    def _gaincal_tick(self, spec_db, now):
        g = self.gcal
        if g is None or spec_db is None or self.dev is None:
            return
        if now - g["t"] < self.GCAL_SETTLE:
            return
        g["buf"].append(float(np.median(spec_db)))        # the noise floor: the middle of the spectrum, ignoring signals
        if now - g["t"] < self.GCAL_SETTLE + self.GCAL_READ:
            return
        floor = float(np.median(g["buf"])) if g["buf"] else None
        g["pts"].append((g["gains"][g["i"]], floor))
        ovl = int(getattr(self.dev, "overloads", 0) or 0)
        if ovl > g["ovl0"] and g["ovl_from"] is None:
            g["ovl_from"] = g["gains"][g["i"]]
        g["ovl0"] = ovl
        self._gcal_next(now)

    def _gcal_finish(self):
        g, self.gcal = self.gcal, None
        res = gaincal.choose(g["pts"], overload_from=g["ovl_from"], keep=g["was"])
        if not res:
            if self.dev:
                self.dev.set_gain(float(g["was"]))
            self._emit("gaincal", {"running": False, "why": "not enough readings to decide"})
            self._push_state(True)
            return
        res.update(band=g["band"], freq=g["freq"], dev=g["dev"], when=int(time.time()), was=g["was"])
        self._gcal_save(res)
        sq_was = float(self.s["squelch"])
        res["squelch_was"] = sq_was
        shift = float(res["gain"]) - float(g["was"])
        if abs(shift) >= 0.5 and sq_was > -119:
            res["squelch"] = max(-119.0, min(0.0, sq_was + shift))
            self.s["squelch"] = res["squelch"]
            if self.rx:
                self.rx.squelch_db = res["squelch"]
        self.s["rf_gain"] = float(res["gain"])
        self.s.save()
        self.ag_cur = None
        if self.dev:
            self.dev.set_gain(float(res["gain"]))
        log.info("gain test: %.1f dB chosen at %.4f MHz (%s) - %s", res["gain"], g["freq"] / 1e6, g["band"] or "no band", res["why"])
        log.info("gain test readings (gain dB -> noise floor dBFS): %s",
                 ", ".join(f"{a:.1f}->{b:.1f}" for a, b in res["points"]))
        self._emit("gaincal", dict(res, running=False, done=True))
        note = f"RF gain set to {res['gain']:.0f} dB."
        if res.get("squelch") is not None:
            note += f" Squelch moved with it, {sq_was:.0f} to {res['squelch']:.0f} dB, so the same signals still open it."
        self._emit("event", {"level": "info", "text": note + " " + res["why"]})
        self._push_state(True)

    def _gcal_save(self, res):
        """Remember the answer for this band and receiver, so it can be put back when you come here again."""
        try:
            saved = dict(self.s.get("gain_cal") or {})
        except Exception:                                 # noqa: BLE001
            saved = {}
        key = f"{res['dev']}|{res['band'] or round(res['freq'] / 1e6, 1)}"
        saved[key] = {k: res[k] for k in ("gain", "band", "freq", "dev", "when", "why", "slope")}
        if len(saved) > 60:
            for k in sorted(saved, key=lambda k: saved[k].get("when", 0))[:len(saved) - 60]:
                saved.pop(k, None)
        self.s["gain_cal"] = saved
        self.s.save()

    def gaincal_saved(self):
        try:
            return sorted((dict(v, key=k) for k, v in (self.s.get("gain_cal") or {}).items()),
                          key=lambda v: v.get("when", 0), reverse=True)
        except Exception:                                 # noqa: BLE001
            return []

    @staticmethod
    def _ag_step(span):
        """How far one automatic-gain step moves, in dB.

        A fraction of the receiver's range alone is wrong: the SDRplay's range is 0-100, so six per cent of it is a
        6 dB jump, which is audible on voice and is enough on its own to throw a decoder. Capped so a wide-range
        receiver steps as gently as a narrow one.
        """
        return max(1.0, min(AG_STEP_FRAC * span, AG_STEP_MAX_DB))

    def _survey_gain_tick(self, now):
        """The daily HF survey sweeps the whole of HF at the RF GAIN knob, and in the evening the strong shortwave broadcasters
        swamp the receiver at that gain (the RSP2 counts ADC overloads; the survey then lists false signals and the station-health
        alert fires).  So while the survey runs, every time the receiver reports an overload the gain eases down a step (3 dB, never
        more than 20 dB below the knob), and after two quiet minutes it climbs back a step.  It works whether or not Auto RF gain is
        on, only for the survey, and never goes above the knob.  The next sweep starts from the gain it had reached."""
        dev = self.dev
        ceiling = self._knob()
        ovl = int(getattr(dev, "overloads", 0) or 0)
        if self.sv_ovl_seen is None or ovl < self.sv_ovl_seen:        # first look, or the receiver was re-opened
            self.sv_ovl_seen = ovl
        new = ovl - self.sv_ovl_seen
        self.sv_ovl_seen = ovl
        if new > 0:
            self.sv_ovl_t = now
        lo, hi = dev.gain_range()
        span = max(1.0, float(hi) - float(lo))
        step = self._ag_step(span)
        floor = max(float(lo), ceiling - AG_DROP_MAX_DB)
        if self.ag_cur is None:                                       # the survey has just (re)started
            start = ceiling if self.sv_gain is None else max(floor, min(ceiling, self.sv_gain))
            self.ag_cur = start
            self.sv_t = now
            if start != ceiling:
                dev.set_gain(start)
            return
        if new > 0:
            if self.ag_cur > floor and now - self.sv_t >= SV_SETTLE_S:
                self.ag_cur = max(floor, self.ag_cur - step)
                self.sv_gain = self.ag_cur
                self.sv_t = now
                dev.set_gain(self.ag_cur)
                if now - self.sv_log_t > 10:
                    self.sv_log_t = now
                    log.info("HF survey: receiver overload - gain eased to %.1f (knob %.1f)", self.ag_cur, ceiling)
        elif self.ag_cur < ceiling and now - self.sv_ovl_t >= SV_RECOVER_S and now - self.sv_t >= SV_RECOVER_S:
            self.ag_cur = min(ceiling, self.ag_cur + step)
            self.sv_gain = self.ag_cur
            self.sv_t = now
            dev.set_gain(self.ag_cur)
        elif self.ag_cur > ceiling:                                   # the knob was turned down by hand: it wins
            self.ag_cur = ceiling
            self.sv_gain = ceiling
            dev.set_gain(ceiling)

    def _autogain_tick(self, now):
        """Auto RF gain (optional): the RF GAIN knob is the most gain you want. When a signal in the channel is so strong that it
        distorts (a digital decoder will not lock on a distorted signal), ease the gain down a step at a time; going to another
        frequency starts again from the knob's value. It never raises the gain above the knob."""
        dev = self.dev
        if dev is None:
            return
        if getattr(self, "gcal", None) is not None:
            return                                       # the gain test is stepping the gain: easing it down as well made the test read the wrong gain (20 Dec: a strong carrier at 4.6 MHz pinned the gain near 13-16 dB while the sweep thought it was at 20-49)
        sv = getattr(self, "survey", None)
        if sv is not None and sv.get("tag") == "hf" and self.scan["state"] != "manual" and self.job_gain is None \
                and not self.s["agc"] and not getattr(dev, "agc", False):
            self._survey_gain_tick(now)                  # the daily HF survey: its own gain rule (below)
            return
        self.sv_ovl_seen = None                          # (the survey's overload count starts afresh next time)
        ceiling = self._knob()
        steady = getattr(getattr(self, "decoders", None), "active", None) in AG_STEADY
        if not self.s.get("auto_gain") or self.job_gain is not None or self.s["agc"] or getattr(dev, "agc", False) \
                or self.scan["state"] != "manual" or steady:
            if self.ag_cur is not None:                  # switched off or not applicable: the knob's value comes back
                self.ag_cur = None
                dev.set_gain(ceiling)
            self.ag_over = 0
            return
        if self.ag_cur is None or self.freq != self.ag_freq:
            self.ag_freq = self.freq
            self.ag_over = 0
            if self.ag_cur is not None and self.ag_cur != ceiling:
                dev.set_gain(ceiling)
            self.ag_cur = ceiling
        self.ag_over = self.ag_over + 1 if self.level_db > AG_HIGH_DB else 0
        ovl = int(getattr(dev, "overloads", 0) or 0)
        overloaded = ovl > self.ag_ovl_seen               # the receiver's own ADC overload report: strong signals somewhere in the band
        self.ag_ovl_seen = ovl
        if overloaded:
            self.ag_ovl_t = now
        lo, hi = dev.gain_range()
        span = max(1.0, float(hi) - float(lo))
        # Climb back: once the strong signal has gone (the channel is quiet for a while) the gain returns one step at a time
        # towards the knob, so a weaker caller on the same frequency is not lost to a gain set for the strong one before it.
        if self.ag_cur < ceiling and self.level_db < AG_HIGH_DB - AG_QUIET_DB and now - self.ag_ovl_t >= AG_RECOVER_S:
            if self.ag_quiet_t is None:
                self.ag_quiet_t = now
            if now - self.ag_quiet_t >= AG_RECOVER_S and now >= self.ag_hold_t and now - self.ag_t >= AG_SETTLE_S:
                self.ag_cur = min(ceiling, self.ag_cur + self._ag_step(span))
                self.ag_t = self.ag_raised_t = now
                self.ag_quiet_t = now
                dev.set_gain(self.ag_cur)
                return
        else:
            self.ag_quiet_t = None
        if (self.ag_over < AG_BLOCKS and not overloaded) or now - self.ag_t < AG_SETTLE_S:
            return
        if now - self.ag_raised_t < 20.0:                # it was pushed down again soon after climbing: stop trying for a while
            self.ag_hold_t = now + AG_HOLD_S
        drop = min((AG_OVL_DROP if overloaded else AG_MAX_DROP) * span, AG_DROP_MAX_DB)
        floor = max(float(lo), ceiling - drop)
        if self.ag_cur <= floor:
            return
        self.ag_cur = max(floor, self.ag_cur - self._ag_step(span))
        self.ag_t = now
        self.ag_over = 0
        dev.set_gain(self.ag_cur)
        if now - self.ag_log_t > 5:
            self.ag_log_t = now
            log.info("auto RF gain: %s - gain eased to %.1f (knob %.1f)",
                     "receiver overload" if overloaded else "strong signal (%.0f dB)" % self.level_db, self.ag_cur, ceiling)

    def set_agc(self, on):
        def do():
            self.s["agc"] = bool(on)
            if self.dev:
                self.dev.set_agc(bool(on))
            self._push_state(True)
        self.call(do)

    def set_notch(self, on=None, hz=None, q=None, auto=None):
        """Audio notch filters: manual (on / pitch in Hz / sharpness Q) and the auto-notch."""
        def do():
            for key, v in (("notch_on", on), ("notch_hz", hz), ("notch_q", q), ("auto_notch", auto)):
                if v is not None:
                    self.s[key] = bool(v) if key in ("notch_on", "auto_notch") else float(v)
            if self.rx:
                self.rx.notch.configure(man_on=bool(self.s.get("notch_on", False)), man_hz=float(self.s.get("notch_hz", 1000)),
                                        man_q=float(self.s.get("notch_q", 20)), auto_on=bool(self.s.get("auto_notch", False)))
            self._push_state(True)
        self.call(do)

    HOTSPOT_MODES = ("all", "dmr", "ysf", "dstar", "freedmr", "off")

    def set_hotspot(self, name=None, freq=None, cc=None, ts=None, tg=None, mode=None):
        """Save the hotspot profile (frequency, colour code, timeslot, talkgroup, and which digital modes to decode:
        all = DMR + Fusion + D-Star together, or one of them on its own)."""
        def do():
            if mode in self.HOTSPOT_MODES:
                self.s["hotspot_mode"] = mode
            if name is not None:
                self.s["hotspot_name"] = str(name)[:30] or "My hotspot"
            if freq:
                self.s["hotspot_freq"] = int(freq)
            if cc is not None:
                self.s["hotspot_cc"] = max(0, min(15, int(cc)))
            if ts is not None:
                self.s["hotspot_ts"] = 1 if int(ts) == 1 else 2
            if tg is not None:
                self.s["hotspot_tg"] = str(tg)[:10]
            self._push_state(True)
        self.call(do)

    def set_squelch(self, db):
        def do():
            self.s["squelch"] = float(db)
            if self.rx:
                self.rx.squelch_db = float(db)
            self._push_state(True)
        self.call(do)

    def set_step(self, hz):
        self.s["step"] = int(hz)
        self.call(lambda: self._push_state(True))

    def set_device(self, key):
        self.call(self._open_device, key)

    def device_setting(self, key, value):
        def do():
            if key == "antenna_now":                         # the box on the receiver's strip: the input for the band you are on
                key_ = "antenna_hf" if self.s.get("antenna_hf") and self.freq < self.HF_LIMIT else "antenna"
                if self.LBAND[0] <= self.freq <= self.LBAND[1]:
                    self.s["antenna_lband"] = value
                self.device_setting(key_, value)
                return
            if key == "antenna":
                self.s["antenna"] = value
                if self.s.get("antenna_lband") and self.LBAND[0] <= self.freq <= self.LBAND[1]:
                    self.s["antenna_lband"] = value
                self._ant_now = None
                if not (self.s.get("antenna_hf") and self.freq < self.HF_LIMIT):
                    self.dev.set_antenna(value)
                    self._ant_now = value
                self._bias_check()
            elif key == "antenna_hf":
                self.s["antenna_hf"] = value              # "" = the same input on every band
                self._ant_now = None
                self._auto_antenna(self.freq) or self.dev.set_antenna(self.s["antenna"] or value)
                self._bias_check()
            elif key == "ppm":
                self.s["ppm"] = int(value)
                self.dev.set_ppm(int(value))
            elif key == "sample_rate":
                self.s["sample_rate"] = int(value)
                self._open_device(self.dev.key)
                return
            else:
                self.dev.write_setting(key, value)
                if key in ("bias_t", "fm_notch", "dab_notch", "biastee"):        # remember it for the next start
                    sw = dict(self.s.get("dev_switches", {}) or {})
                    sw[self.dev.key] = {**sw.get(self.dev.key, {}), key: str(value).lower() in ("1", "true", "on", "yes")}
                    self.s["dev_switches"] = sw
                    self.s.save()
                    self._bias_check()
            self._emit("device", self.device_info())
        self.call(do)

    BIAS_KEYS = ("bias_t", "biastee")

    def _bias_state(self):
        """(on, can_reach_antenna) for the open receiver; on is None if it has no bias-T switch."""
        d = self.dev
        if d is None:
            return None, False
        fl = getattr(d, "flags", None)
        if isinstance(fl, dict) and "bias_t" in fl:
            on = bool(fl["bias_t"])
            eff = True
            if getattr(d, "hw", None) in (2, 4, 7):
                eff = (getattr(d, "antenna", "") or "Antenna A") == "Antenna B"
            return on, eff
        if hasattr(d, "bias") and hasattr(d, "write_setting"):
            return bool(d.bias), True
        return None, False

    def _bias_tick(self, spec_db, now):
        on, eff = self._bias_state()
        if on is None:
            return
        d = self.dev
        key = (d.center, round(float(self.s["rf_gain"]), 1), getattr(d, "antenna", ""), d.sample_rate, on)
        self.biasmon.update(float(np.median(spec_db)), key, now, getattr(d, "overloads", 0))
        if now - self._bias_emit >= 1.0:
            self._bias_emit = now
            self._emit("bias", self.bias_snapshot())

    def bias_snapshot(self):
        on, eff = self._bias_state()
        d = self.dev
        return self.biasmon.snapshot(on, eff, getattr(d, "antenna", "") or ("Antenna A" if getattr(d, "hw", None) == 2 else ""),
                                     getattr(d, "overloads", 0))

    def bias_test(self):
        """Switch the bias-T off for a few seconds, then back on, and compare the noise floor (a real working check)."""
        on, eff = self._bias_state()
        m = self.biasmon
        if on is None or m.testing:
            return
        if not on:
            self._emit("event", {"level": "warn", "text": "Bias-T check: switch bias-T on first (it compares power on and off)."})
            return
        if self.s["agc"] or getattr(self.dev, "agc", False):
            m.result = {"state": "blocked", "text": "Power check not run: Hardware AGC is on, and it turns the gain down when an LNA lifts the signal, "
                                                    "so the change would be hidden. Untick Hardware AGC (Settings › Receivers), set a fixed RF gain, then run it again."}
            self._emit("event", {"level": "warn", "text": "Bias-T check: untick Hardware AGC first (it hides the change)."})
            self._emit("bias", self.bias_snapshot())
            return
        if self.job is not None:
            self._emit("event", {"level": "warn", "text": "Bias-T check: wait until the scheduled capture has finished (power is cut for a few seconds)."})
            return
        dev = self.dev
        key = "bias_t" if isinstance(getattr(dev, "flags", None), dict) else "biastee"
        m.testing = True
        m.result = {"state": "running", "text": "Testing: bias-T off for 6 s, then on for 8 s ..."}

        def run():
            try:
                self.call(lambda: dev.write_setting(key, "false"))
                time.sleep(6.0)
                off_db = m.recent(3)
                self.call(lambda: dev.write_setting(key, "true"))
                time.sleep(8.0)
                on_db = m.recent(3)
                if on_db is None or off_db is None:
                    m.result = {"state": "none", "text": "Not enough signal data to compare - try again."}
                else:
                    v, text = judge(on_db, off_db)
                    m.result = {"state": v, "text": text, "on_db": round(on_db, 1), "off_db": round(off_db, 1)}
            finally:
                self.call(lambda: dev.write_setting(key, "true"))      # always leave it as it was (on)
                m.testing = False
                m.baseline = None
            self._emit("bias", self.bias_snapshot())
        threading.Thread(target=run, name="bias-test", daemon=True).start()

    def _bias_check(self):
        """SDRplay RSP2 / RSPdx only put bias-T power on Antenna B: say so if it is on but another input is selected."""
        d = self.dev
        flags = getattr(d, "flags", None)
        if not flags or not flags.get("bias_t") or getattr(d, "hw", None) not in (2, 4, 7):
            return
        ant = getattr(d, "antenna", "") or "Antenna A"
        if getattr(self, "freq", 0) < 30e6:
            return                                   # an HF job uses Antenna A (Hi-Z / loop); the patch isn't wanted there, so bias-T on B is irrelevant
        if ant != "Antenna B":
            self._emit("event", {"level": "warn", "text": f"Bias-T is ON but {ant} is selected - the RSP only powers an antenna or LNA "
                                                          "through Antenna B. Choose Antenna B in Settings › Receivers."})

    RESUME = ("aero",)          # long-running listening you start yourself and want back after a restart / update

    def remember_run(self, dec_id, sub):
        """You started or stopped a decoder by hand: keep (or forget) it so it starts again after a restart."""
        try:
            if dec_id in self.RESUME:
                self.s["resume_run"] = {"decoder": dec_id, "sub": sub, "freq": int(self.freq), "mode": self.mode,
                                        "antenna": self.s.get("antenna")}
            else:
                self.s["resume_run"] = None
            self.s.save()
        except Exception:
            swallowed(log, "engine:remember_run")

    def _adsb_boot(self):
        """ADS-B set to the RSP2 only (19 Dec): the discone no longer watches aircraft, so after a restart the RSP2 goes
        back to it - when nothing else is running and the main receiver really is the RSP2."""
        try:
            if not adsb_on_rsp2_only(self.s) or self.job is not None or self.decoders.active or self.dev is None:
                return False
            if not str(getattr(self.dev, "key", "")).startswith("sdrplay"):
                return False
            log.info("ADS-B is set to the RSP2 only - starting it after the restart")
            self.adsb_on_rsp2(True, str(self.s.get("adsb_antenna") or ""))
            return True
        except Exception:                                   # noqa: BLE001
            swallowed(log, "engine:adsb_boot")
            return False

    def resume_run(self):
        """At start-up: put back the long-running decoder that was running when AndySDR closed (e.g. STD-C)."""
        r = self.s.get("resume_run")
        if not r and self._adsb_boot():
            return
        if not r or self.job is not None or self.decoders.active:
            return
        log.info("resuming %s on %.4f MHz after a restart", r["decoder"], r["freq"] / 1e6)
        if r.get("antenna"):
            self.device_setting("antenna", r["antenna"])
        self.set_frequency(int(r["freq"]), r.get("mode"))
        self.set_decoder(r["decoder"], r.get("sub") or "auto")
        self._emit("event", {"level": "info", "text": f"Started again after the restart: {r['decoder'].upper()} ({r.get('sub')}) on {r['freq'] / 1e6:.3f} MHz"})

    # decoders for VHF / UHF signals: with only the HF loop on the RSP2 they belong on the discone
    VHF_DECODERS = ("dsd", "tetra", "tetrapol", "pager", "data", "acars", "sonde")

    def set_decoder(self, dec_id, sub="auto"):
        if dec_id in self.VHF_DECODERS and self.s.get("rsp2_hf_only", False) and self.freq < 30e6:
            # the RSP2 ran a DMR decoder on 9 MHz (13 Dec) - nothing to decode, and a second DSD-FME next to the discone's
            log.info("decoder %s asked of the HF-only RSP2: started on the discone instead", dec_id)
            try:
                if not self.rx3.decoder_active():        # (a restart's resume must not replace what the discone runs)
                    self.rx3.decoder_start(dec_id, sub)
            except Exception as e:                       # noqa: BLE001
                log.warning("could not start %s on the discone: %s", dec_id, e)
            if self.decoders.active in self.VHF_DECODERS:
                self.call(lambda: self.decoders.stop())
            return
        def do():
            if dec_id:
                self.kept_off.on(dec_id, self.freq)
            else:
                self.kept_off.off(self.decoders.active, self.freq)
            if dec_id == "adsb":
                self._begin_adsb()
            elif dec_id == "ais":
                self._begin_ais()
            elif dec_id == "meshsdr":
                self.start_meshsdr()
            elif dec_id == "hfdl":
                self._begin_hfdl(sub)
            elif dec_id == "ism":
                self.start_ism()
            elif dec_id in ("goes", "metop"):
                self._stop_scan()
                self.channel = None
                self._tune(1694100000 if dec_id == "goes" else 1701300000, "DIG25", force=True)
                self.decoders.start(dec_id, sub)
            elif dec_id == "aero":
                self._stop_scan()
                self.channel = None
                lo, hi = aero.BAND_MHZ
                f = self.freq if lo * 1e6 <= self.freq <= hi * 1e6 else int(aero.CHANNELS[0]["mhz"] * 1e6)
                f = self._lock_start(f) or self._warmup_preapply(f)   # where it locked last time; else a cold start: shift by the learned drift
                self._tune(f, "DIG25", force=True)            # IQ decoder: the receiver is re-centred, the VFO stays on the channel
                self.decoders.start(dec_id, sub)
            else:
                if dec_id == "acars" and self.mode != "AM":
                    self.mode = "AM"                      # ACARS is AM audio
                    self.rx.set_mode("AM")
                elif dec_id == "tetrapol" and self.mode not in ("DIG", "DIG25"):
                    self.mode = "DIG"                     # a 12.5 kHz wide digital channel (the decoder reads the IQ itself)
                    self.rx.set_mode("DIG")
                elif dec_id == "vdl2" and self.mode != "DIG25":
                    self.mode = "DIG25"                   # a 25 kHz wide digital channel (the decoder reads the IQ itself)
                    self.rx.set_mode("DIG25")
                elif dec_id == "sonde" and (self.mode != "NFM" or self.rx.bandwidth() < 14000):
                    self.mode = "NFM"                     # the sonde's FSK needs a wider channel than a voice radio
                    self.rx.set_mode("NFM")
                    self.rx.set_bandwidth(16000)
                if dec_id in ("wefax", "sstv", "lrpt") and self.rec:
                    self.rec.close()           # picture decoders keep the picture only, not the sound
                    self.rec = None
                    self._emit("event", {"level": "info", "text": "Sound recording stopped – picture decoders save the picture only"})
                was_adsb = self.decoders.active == "adsb"
                self.decoders.start(dec_id, sub)
                if was_adsb:
                    self._tune(self.freq, force=True)       # back to the normal off-centre tuning
            self._push_state(True)
        self.call(do)

    # ------------------------------------------------------------------ HFDL (HF aircraft data link)
    HFDL_DWELL_S = 50          # how long one band is listened to before moving on (a ground station sends a squitter every ~32 s)
    HFDL_DWELL_BUSY_S = 120    # ... and how long it stays when frames are decoding
    HFDL_HOP_BANDS = 8         # AUTO cycles through the best 8 band groups for the time of day

    def _hfdl_groups(self):
        from . import hfdl as _h
        return _h.band_groups()

    def _begin_hfdl(self, sub="auto"):
        """Tune the loop to the middle of an HFDL band group and start reading every ground-station channel in it.

        sub is "auto" (follow the time of day and hop between bands) or a group centre in kHz (stay on that band)."""
        from . import hfdl as _h
        self._stop_scan()
        self._auto_reset()
        self.channel = None
        groups = self._hfdl_groups()
        auto = not str(sub).isdigit()
        if auto:
            order = _h.group_order(groups, time.gmtime().tm_hour)[:self.HFDL_HOP_BANDS]
        else:
            want = int(sub) * 1000
            order = [min(range(len(groups)), key=lambda i: abs(groups[i]["center_hz"] - want))]
        if self.dev and self.dev.sample_rate < 250000:
            self.s["sample_rate"] = 2400000
            self._open_device(self.dev.key)
        if not self.decoders.start("hfdl"):
            return
        self._hfdl_hop = {"groups": groups, "order": order, "i": 0, "auto": auto, "t": time.time()}
        self._hfdl_go(0)
        self._emit("event", {"level": "info", "text": "HFDL: listening%s - HF aircraft data link needs the loop antenna (USB, 3-22 MHz)"
                             % (" and hopping between the best bands for this time of day" if auto else "")})

    def _hfdl_go(self, i):
        """Move the receiver to the i-th group of the current hop list."""
        h = self._hfdl_hop
        g = h["groups"][h["order"][i % len(h["order"])]]
        h["i"], h["t"], h["group"] = i % len(h["order"]), time.time(), g
        self._hfdl_own = True
        try:
            self._tune(g["center_hz"], "USB", force=True)
        finally:
            self._hfdl_own = False
        d = self.decoders.hfdl
        if d:
            d.set_channels(g["center_hz"], g["freqs"])
        self.discard = 3
        self.spec_fresh = False
        self._emit("hfdl_band", {"label": g["label"], "center": g["center_hz"], "channels": len(g["freqs"]), "auto": h["auto"]})
        self._push_state(True)

    def _hfdl_tick(self, now):
        h = getattr(self, "_hfdl_hop", None)
        if not h:
            return
        if self.decoders.active != "hfdl" or not self.decoders.hfdl:
            self._hfdl_hop = None
            return
        if not h["auto"] or len(h["order"]) < 2:
            return
        busy = any(c.last and now - c.last < 45 for c in self.decoders.hfdl.ch.values())
        if now - h["t"] >= (self.HFDL_DWELL_BUSY_S if busy else self.HFDL_DWELL_S):
            self._hfdl_go(h["i"] + 1)

    # ------------------------------------------------------------------ ADS-B
    def _begin_adsb(self):
        """Tune to 1090 MHz, centre the hardware exactly on it and start the aircraft decoder."""
        r5 = getattr(self, "rx5", None)
        if adsb_on_dongle(self.s) and r5 is not None and r5.run:
            self._emit("event", {"level": "info", "text": "ADS-B runs on its own dongle (Receiver 5) - the RSP2 stays free"})
            return
        self._stop_scan()
        self._auto_reset()
        self.channel = None
        if self.dev and self.dev.sample_rate < 2000000:
            self.s["sample_rate"] = 2400000
            self._open_device(self.dev.key)
        if not self.decoders.start("adsb"):
            return
        self.freq = ADSB_FREQ
        self._auto_antenna(ADSB_FREQ)             # coming from HF: back off the Hi-Z input before 1090 MHz
        self.dev.set_center(ADSB_FREQ)
        self.discard = 3
        self.spec_fresh = False
        self._emit("event", {"level": "info", "text": "ADS-B: tuned to 1090 MHz"})
        self._emit("device", self.device_info())

    # ------------------------------------------------------------------ MeshCore over SDR (receive only)
    def start_meshsdr(self):
        def do():
            self._stop_scan()
            self._auto_reset()
            self.channel = None
            cfg = self.meshsdr.cfg()
            if self.dev and self.dev.sample_rate < 250000:
                self.s["sample_rate"] = 2400000
                self._open_device(self.dev.key)
            r3 = getattr(self, "rx3", None)
            if r3 is not None and r3.decoder_active() == "meshsdr":
                r3.decoder_stop()                        # one listener: it moves here from the discone
            self.meshsdr.watch = False
            self._tune(cfg["freq"], "DIG", force=True)
            if not self.decoders.start("meshsdr"):
                return
            self.discard = 3
            self._emit("event", {"level": "info", "text": "MeshCore: listening on %.3f MHz (SF%d, %.1f kHz) – receive only"
                                 % (cfg["freq"] / 1e6, cfg["sf"], cfg["bw"] / 1e3)})
            self._push_state(True)
        self.call(do)

    def stop_meshsdr(self):
        def do():
            if self.decoders.active == "meshsdr":
                self.decoders.stop()
            self._push_state(True)
        self.call(do)

    # ------------------------------------------------------------------ ISM sensors (rtl_433)
    def start_ism(self, freq=None):
        """Tune to an ISM sensor frequency (433.92 MHz unless told otherwise) and start rtl_433 on the receiver."""
        def do():
            f = int(freq or 0)
            if not 100e6 < f < 1.1e9:
                f = 433920000
            self._stop_scan()
            self._auto_reset()
            self.channel = None
            if self.dev and self.dev.sample_rate < 250000:
                self.s["sample_rate"] = 2400000
                self._open_device(self.dev.key)
            self.decoders.stop()
            self._tune(f, "DIG", force=True)
            if not self.decoders.start("ism"):
                return
            self.discard = 3
            self._emit("event", {"level": "info", "text": "Sensors: listening on %.4f MHz with rtl_433" % (f / 1e6)})
            self._push_state(True)
        self.call(do)

    def stop_ism(self):
        def do():
            if self.decoders.active == "ism":
                self.decoders.stop()
            self._push_state(True)
        self.call(do)

    def _begin_ais(self):
        """AIS ships on the RSP2: centre the hardware on the two ship channels (161.975 + 162.025 MHz) and start the
        ship decoder.  Uses the antenna input picked for VHF (the discone)."""
        from .ais import AIS_CENTRE, MID, FS_MID
        self._stop_scan()
        self._auto_reset()
        self.channel = None
        if self.dev and (self.dev.sample_rate % FS_MID or self.dev.sample_rate < 960000):
            self.s["sample_rate"] = 2400000            # the ship decoder needs a multiple of 240 kS/s
            self._open_device(self.dev.key)
        if not self.decoders.start("ais"):
            return
        self.freq = MID
        self._auto_antenna(MID)                         # coming from HF: back off the Hi-Z input
        self.dev.set_center(AIS_CENTRE)
        self.discard = 3
        self.spec_fresh = False
        self._emit("event", {"level": "info", "text": "AIS: RSP2 tuned to the ship channels (161.975 + 162.025 MHz)"})
        self._emit("device", self.device_info())

    def start_ais(self):
        self.call(lambda: (self._begin_ais(), self._push_state(True)))

    def stop_ais(self):
        def do():
            if self.decoders.active == "ais":
                self.decoders.stop()
                self._tune(self.freq, force=True)
            self._push_state(True)
        self.call(do)

    def start_adsb(self):
        self.call(lambda: (self._begin_adsb(), self._push_state(True)))

    def adsb_on_rsp2(self, on, antenna=""):
        """ADS-B on the RSP2 itself (a 1090 MHz aerial on one of its inputs).  The discone and the RSP2 feed ONE shared
        ADS-B decoder, so the discone steps aside (manual mode) while the RSP2 runs it, and takes ADS-B back afterwards."""
        def work():
            try:
                if on:
                    if antenna in ("Antenna A", "Antenna B"):
                        self.s["adsb_antenna"] = antenna
                        self.s.save()
                    self._ant_before_adsb = str(self.s.get("antenna") or "")
                    if not discone_skips_adsb(self.s):
                        self.rx3.manual_on(True)          # leaves the discone's ADS-B job and hands the decoder back
                    # (RSP2-only: the discone is not on ADS-B and keeps its own job)
                    for _ in range(30):                   # ...wait until it really has (it runs on its own thread)
                        if (self.rx3.status() or {}).get("mode") != "adsb":
                            break
                        time.sleep(0.1)
                    self.start_adsb()
                else:
                    self.stop_adsb()
                    if not discone_skips_adsb(self.s):
                        self.rx3.manual_on(False)         # the discone goes back to its ADS-B watch
                    prev = getattr(self, "_ant_before_adsb", "")
                    if prev and not self.s.get("antenna_hf"):
                        def back():
                            try:
                                if prev in (self.dev.antennas() or []):
                                    self.dev.set_antenna(prev)
                                    self._ant_now = prev
                            except Exception:             # noqa: BLE001
                                log.exception("restoring the antenna input after ADS-B")
                        self.call(back)
            except Exception as e:                        # noqa: BLE001
                log.exception("adsb_on_rsp2")
                self._emit("event", {"level": "warn", "text": f"ADS-B on the RSP2: {e}"})
        threading.Thread(target=work, daemon=True, name="adsb-rsp2").start()

    def stop_adsb(self):
        def do():
            if self.decoders.active == "adsb":
                self.decoders.stop()
                self._tune(self.freq, force=True)
            self._push_state(True)
        self.call(do)

    def recall(self, bank, ch):
        def do():
            c = self.memory.all()["banks"][str(int(bank))]["channels"].get(str(int(ch)))
            if not c:
                self._emit("event", {"level": "warn", "text": f"Bank {bank} channel {ch} is empty"})
                return
            self._stop_scan()
            self._go_channel(int(bank), int(ch), c)
            self._push_state(True)
        self.call(do)

    def _go_channel(self, bank, ch, c):
        self.channel = (bank, ch, c)
        self._tune(c["freq"], c.get("mode"))
        dec = c.get("decoder", "")
        if dec == "adsb":
            # only when the user recalled the channel – a scan must not be cancelled by a 1090 MHz memory
            if self.s.get("auto_decoder", True) and self.scan["state"] == "manual" and self.decoders.active != "adsb":
                self._begin_adsb()
        elif dec and self.s.get("auto_decoder", True) and (dec != self.decoders.active or (c.get("sub") and c["sub"] != self.decoders.sub)):
            self.decoders.start(dec, c.get("sub") or "auto")      # an L-band channel comes back at the speed it was stored with

    def store(self, bank, ch=None, name="", freq=None, mode=None, decoder=None):
        """Store the main radio's frequency - or, with freq / mode given, another receiver's (the screen sends the
        frequency of the receiver being viewed: PGM on the discone used to store the RSP2's, 12 Dec)."""
        def do():
            slot = ch if ch is not None else self.memory.free_slot(bank)
            if slot is None:
                self._emit("event", {"level": "warn", "text": f"Bank {bank} is full"})
                return
            other = freq is not None
            f = int(freq) if other else self.freq
            rate, title = self._aero_rate() if not other else ("", "")
            e = self.memory.store(bank, slot, {"freq": f, "mode": (mode or "NFM") if other else self.mode, "name": name or title,
                                               "decoder": (decoder or "") if other else (self.decoders.active or ""),
                                               "sub": rate, "tag": (aero.MODES[rate]["name"][:32] if rate else "")})
            self._emit("memory", self.memory.all())
            self._emit("event", {"level": "info",
                                 "text": f"Stored {f / 1e6:.4f} MHz in bank {bank} ch {slot}"})
            if not other:
                self.channel = (int(bank), slot, e)
            self._push_state(True)
        self.call(do)

    def _aero_rate(self):
        """(rate, name) to keep with an L-band channel being stored: the speed it is locked at - AUTO may have found it - else
        the one you picked.  ("", "") for anything else, and for AUTO that has not locked: then the channel is stored with AUTO."""
        if self.decoders.active != "aero":
            return "", ""
        a, sub = self.decoders.aero, self.decoders.sub or "auto"
        if a is not None and (a.stats or {}).get("lock"):
            sub = a.mode
        if sub not in aero.MODES:
            return "", "AERO"
        return sub, "STD-C" if sub == "stdc" else f"AERO {aero.MODES[sub]['bps']}"

    def store_repeater(self, bank, freq_hz, mode, name, tone="", decoder=""):
        """Put one repeater (its output frequency) into the first free slot of a bank."""
        def do():
            slot = self.memory.free_slot(int(bank))
            if slot is None:
                self._emit("event", {"level": "warn", "text": f"Bank {bank} is full"})
                return
            self.memory.store(int(bank), slot, {"freq": int(freq_hz), "mode": mode, "name": name,
                                                "decoder": decoder, "tone": tone})
            self._emit("memory", self.memory.all())
            self._emit("event", {"level": "info", "text": f"Stored {name} ({freq_hz / 1e6:.4f} MHz) in bank {bank} ch {slot}"})
        self.call(do)

    def store_repeaters(self, bank, channels, replace=False, bank_name=None, scan=False):
        def do():
            added, overflow = self.memory.import_channels(int(bank), channels, replace=replace, bank_name=bank_name,
                                                          max_banks=1)
            self._emit("memory", self.memory.all())
            txt = f"Stored {added} repeaters in bank {bank}"
            if overflow:
                txt += f" - {overflow} did not fit (a bank holds 100; empty another bank or narrow the list)"
            self._emit("event", {"level": "info" if not overflow else "warn", "text": txt})
            if scan and added:
                self._begin_scan(only_bank=int(bank))
        self.call(do)

    def lockout(self):
        """L/O button: lock out current memory channel, or current search frequency."""
        def do():
            if self.scan["state"] in ("hold", "search") or self.scan.get("prev") == "search":
                self.search_lockouts.add(self.freq)
                self._emit("event", {"level": "info", "text": f"Search lockout {self.freq / 1e6:.4f} MHz"})
                if self.scan["state"] == "hold":
                    self.scan["state"] = self.scan.get("prev", "search")
            elif self.channel:
                b, ch, c = self.channel
                c = self.memory.update(b, ch, {"lockout": not c.get("lockout")})
                self.channel = (b, ch, c)
                self._emit("memory", self.memory.all())
                if self.scan["state"] == "hold":
                    self.scan["state"] = "scan"
            self._push_state(True)
        self.call(do)

    SEARCH_SKIP_S = 20

    def skip(self):
        """SKIP key: leave whatever the scanner is stopped on (or waiting on) and carry straight on to the next memory
        channel / search frequency.  Nothing is locked out - it will be visited again on the next pass."""
        def do():
            sc = self.scan
            st = sc["state"]
            if st not in ("scan", "search", "hold"):
                self._emit("event", {"level": "info", "text": "SKIP works while scanning or searching - press SCAN or SRCH first"})
                return
            base = sc.get("prev", "scan") if st == "hold" else st
            on_hit = st == "hold" or sc.get("phase") == "check"
            sc["state"] = base
            sc["phase"] = "hop" if base == "search" else "next"
            sc["resume_at"] = 0
            note = ""
            if base == "search" and on_hit:
                # a search re-listens to the same span at once and would stop on the same signal again, so a
                # signal that is skipped is ignored for a short while (memory scanning simply moves to the next channel)
                self.temp_lock[("f", int(self.freq))] = (time.time() + self.SEARCH_SKIP_S, f"{self.freq / 1e6:.4f} MHz")
                note = f" (ignored for {self.SEARCH_SKIP_S} s)"
            self._emit("event", {"level": "info", "text": f"Skipped {self.freq / 1e6:.4f} MHz{note} - scanning on"})
            self._push_state(True)
        self.call(do)

    # ------------------------------------------------------------------ temporary lockout (skip for a while)
    def _temp_locked(self, key, now):
        v = self.temp_lock.get(key)
        if v is None:
            return False
        if v[0] <= now:
            del self.temp_lock[key]
            return False
        return True

    def _temp_locked_freq(self, f, now, tol):
        for k in list(self.temp_lock):
            if k[0] == "f" and abs(k[1] - f) <= tol and self._temp_locked(k, now):
                return True
        return False

    def lockout_temp(self, minutes=30):
        """SKIP button: ignore what the scanner is stopped on (or the current channel/frequency) for a while.
        minutes = 0 means until AndySDR is closed or the skips are cleared."""
        def do():
            now = time.time()
            exp = now + float(minutes) * 60 if minutes and float(minutes) > 0 else float("inf")
            sc = self.scan
            on_search = sc["state"] == "search" or (sc["state"] == "hold" and sc.get("prev") == "search")
            if self.channel and not on_search:
                b, ch, c = self.channel
                key, label = ("m", b, ch), (c.get("name") or f"{self.freq / 1e6:.4f} MHz")
            else:
                key, label = ("f", int(self.freq)), f"{self.freq / 1e6:.4f} MHz"
            self.temp_lock[key] = (exp, label)
            when = "this session" if exp == float("inf") else f"{int(float(minutes))} min"
            self._emit("event", {"level": "info", "text": f"Skipping {label} for {when}"})
            if sc["state"] == "hold":                  # carry straight on to the next channel / frequency
                sc["state"] = sc.get("prev", "scan")
                sc["phase"] = "hop" if sc["state"] == "search" else "next"
            self._push_state(True)
        self.call(do)

    def lockout_clear(self):
        def do():
            n = len(self.temp_lock) + len(self.search_lockouts)
            self.temp_lock.clear()
            self.search_lockouts.clear()
            self._emit("event", {"level": "info", "text": f"Cleared {n} skipped channel(s) – scanning them again" if n else "Nothing was being skipped"})
            self._push_state(True)
        self.call(do)

    def lockout_info(self):
        now = time.time()
        for k in list(self.temp_lock):
            self._temp_locked(k, now)                  # drop the expired ones
        items = []
        for k, (exp, label) in self.temp_lock.items():
            left = "session" if exp == float("inf") else f"{max(1, int((exp - now) / 60 + 0.5))} min"
            items.append(f"{label} ({left})")
        items += [f"{f / 1e6:.4f} MHz (search)" for f in sorted(self.search_lockouts)]
        cur = False
        if self.channel:
            cur = ("m", self.channel[0], self.channel[1]) in self.temp_lock
        return {"count": len(items), "list": items[:25], "current": cur}

    def set_priority(self, bank=None, ch=None):
        def do():
            self.priority = None if bank is None else (int(bank), int(ch))
            self._push_state(True)
        self.call(do)

    def replay_pcm(self, secs):
        """Sound heard in the last `secs` seconds (silences squeezed out), as (pcm bytes, freq, mode) or None."""
        secs = max(5, min(REPLAY_MAX_S, float(secs or 30)))
        t_from = time.time() - secs
        parts, last_t, freq, mode = [], None, 0, ""
        gap = b"\0\0" * int(AUDIO_RATE * 0.5)
        for t, pcm, f, m in list(self.replay):
            if t < t_from:
                continue
            if last_t is not None and t - last_t > 0.4:
                parts.append(gap)                          # a pause between two transmissions
            parts.append(pcm)
            last_t, freq, mode = t, f, m
        return (b"".join(parts), freq, mode) if parts else None

    def replay_wav(self, secs):
        got = self.replay_pcm(secs)
        if not got:
            return None
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(AUDIO_RATE)
            w.writeframes(got[0])
        return buf.getvalue()

    def replay_save(self, secs):
        """Keep the replay buffer as a normal recording. Returns the file name or None."""
        got = self.replay_pcm(secs)
        if not got:
            return None
        pcm, freq, mode = got
        name = time.strftime("audio_%Y%m%d_%H%M%S_") + f"{freq / 1e6:.4f}MHz.wav"
        path = os.path.join(data_dir(), "recordings", name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with wave.open(path, "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(AUDIO_RATE)
            w.writeframes(pcm)
        capturemeta.note("record", freq, f"Replay of the last {int(secs)} s", mode)
        return name

    def record(self, on):
        def do():
            if on and not self.rec:
                if self.decoders.active in ("wefax", "sstv", "lrpt"):
                    self._emit("event", {"level": "info", "text": "A picture decoder is running – it saves the picture only, so no sound is recorded"})
                    return
                path = os.path.join(data_dir(), "recordings",
                                    time.strftime("audio_%Y%m%d_%H%M%S_") + f"{self.freq / 1e6:.4f}MHz.wav")
                # what is it? scheduled job name, else the memory channel name, else Auto ID's label
                what = ((self.job or {}).get("name")
                        or (self.channel[2].get("name", "") if self.channel else "")
                        or ((self.signal or {}).get("label", "") if self.s.get("auto_identify", True) else ""))
                capturemeta.note("record", self.freq, what, self.mode)
                self.rec = wave.open(path, "wb")
                self.rec.setnchannels(1)
                self.rec.setsampwidth(2)
                self.rec.setframerate(AUDIO_RATE)
                self._emit("event", {"level": "info", "text": f"Recording to {path}"})
            elif not on and self.rec:
                self.rec.close()
                self.rec = None
                self._emit("event", {"level": "info", "text": "Recording stopped"})
            self._push_state(True)
        self.call(do)

    # ------------------------------------------------------------------ scanner
    def start_scan(self):
        self.call(self._begin_scan)

    def _begin_scan(self, only_bank=None):
        """On the radio thread.  only_bank scans just that one bank."""
        lst = self.memory.scan_list(only_bank)
        if not lst:
            self._emit("event", {"level": "warn", "text": "No memory channels to scan – store or import some first"})
            return
        if self.s["squelch"] <= -119:
            self._emit("event", {"level": "warn", "text": "Turn SQUELCH up – scanning needs the squelch closed on noise"})
        self.scan = {"state": "scan", "list": lst, "idx": -1, "dir": 1, "phase": "next",
                     "t": 0, "resume_at": 0}
        self._push_state(True)

    def start_search(self, start=None, stop=None, step=None, mode=None, search_mode=None, duration=None, tag=None, resume=None):
        def do():
            if start:
                self.s["search_start"] = int(start)
            if stop:
                self.s["search_stop"] = int(stop)
            if step:
                self.s["search_step"] = int(step)
            if search_mode:
                self.s["search_mode"] = search_mode
            if mode:
                self.mode = mode
                self.rx.set_mode(mode)
            a, b = sorted((int(self.s["search_start"]), int(self.s["search_stop"])))
            fs = self.dev.sample_rate
            span = fs * 0.8
            hops = []
            c = a + span / 2
            while True:
                hops.append(int(c))
                if c + span / 2 >= b:
                    break
                c += span
            self.scan = {"state": "search", "lo": a, "hi": b, "hops": hops, "hop": -1,
                         "phase": "hop", "spec_n": 0, "acc": None, "resume_at": 0, "dir": 1}
            if self.s["search_mode"] == "log":         # Sweep & log = a band survey: a report when it stops
                self.survey = {"t0": time.time(), "lo": a, "hi": b, "step": int(self.s["search_step"]), "mode": self.mode,
                               "sweeps": 0, "visits": 0, "rows": {}, "hops": list(hops),
                               "until": time.time() + float(duration) if duration else None,
                               "gain": float(self.s["rf_gain"]), "auto_gain": bool(self.s.get("auto_gain")),
                               "thr": float(self.s["search_threshold_db"]), "antenna": getattr(self, "_ant_now", None) or self.s.get("antenna", "")}
                if tag:
                    self.survey["tag"] = tag              # "hf" = the daily HF survey (see _hf_clock)
                if resume:                                # carry on with a survey that was set aside: same rows, same start time
                    resume["hops"] = list(hops)
                    resume["antenna"] = self.survey["antenna"]
                    self.survey = resume
            else:
                self.survey = None
            self._push_state(True)
        self.call(do)

    def plan_survey(self, plan):
        """A band survey that starts by itself at a time (HH:MM, local), runs for 'dur' seconds and can repeat
        every day.  plan = None cancels it.  Kept in the settings, so it survives a restart."""
        def do():
            if not plan:
                self.s["survey_plan"] = None
            else:
                hh, mm = [int(x) for x in str(plan["at"]).split(":")[:2]]
                lt = time.localtime()
                nxt = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, hh, mm, 0, 0, 0, -1))
                if nxt <= time.time() + 5:
                    nxt += 86400
                self.s["survey_plan"] = {"at": f"{hh:02d}:{mm:02d}", "next": nxt, "dur": int(plan.get("dur") or 3600),
                                         "lo": int(plan["lo"]), "hi": int(plan["hi"]), "step": int(plan["step"]),
                                         "mode": plan.get("mode") or "AM", "thr": plan.get("thr"),
                                         "daily": bool(plan.get("daily"))}
            self.s.save()
            self._push_state(True)
        self.call(do)

    def _survey_clock(self, now):
        """Once a second: end a timed survey, start a planned one."""
        self._hf_clock(now)
        try:
            self._navtex_clock(now)
        except Exception:      # noqa: BLE001
            swallowed(log, "engine:navtex_clock")
            self._nvx = None
        sv = self.survey
        if sv and sv.get("until") and now >= sv["until"] and self.job is None:
            self._stop_scan()
            self._emit("event", {"level": "info", "text": "Band survey finished – its time was up"})
            self._push_state(True)
        p = self.s.get("survey_plan")
        if p and now >= p.get("next", 0) and self.job is None:
            if p.get("thr") is not None:
                self.s["search_threshold_db"] = float(p["thr"])
            if p.get("daily"):
                p["next"] = p["next"] + 86400 * max(1, int((now - p["next"]) // 86400) + 1)
                self.s["survey_plan"] = p
            else:
                self.s["survey_plan"] = None
            self.s.save()
            if self.survey:
                self._stop_scan()
            self._emit("event", {"level": "info", "text": f"Planned band survey starting: {p['lo'] / 1e6:g}–{p['hi'] / 1e6:g} MHz"})
            self.start_search(p["lo"], p["hi"], p["step"], p.get("mode"), "log", p.get("dur"))

    # ------------------------------------------------------------------ NAVTEX listening (2.3.7)
    NAVTEX_MAX_SECS = 12 * 60        # a station's slot is 10 minutes long
    NAVTEX_FIND_SECS = 60            # no tones this long after tuning: it was a false alarm
    NAVTEX_QUIET_SECS = 75           # tones gone this long: the transmission is over
    NAVTEX_COOL_MISS = 30 * 60       # after a false alarm the survey leaves that channel alone this long
    NAVTEX_COOL_HIT = 6 * 60         # after a real broadcast, this long

    def _navtex_emit(self, m):
        """One finished NAVTEX message: tell the screen, the message history and the log."""
        self._emit("navtex", {"who": m["id"], "to": m["subject"], "text": m["text"], "freq": int(self.freq)})
        self._emit("event", {"level": "info", "text": f"NAVTEX {m['id']}: {m['subject']}"})
        if self._nvx:
            self._nvx["msgs"] += 1

    def set_navtex_auto(self, on):
        def do():
            self.s["navtex_auto"] = bool(on)
            self.s.save()
            self._push_state(True)
        self.call(do)

    def _navtex_heard(self, now):
        """The NAVTEX channel the running HF survey has just heard a signal on (and may listen to), or None."""
        sv = self.survey
        if not (sv and sv.get("tag") == "hf"):
            return None
        for f, r in list(sv["rows"].items()):
            ch = navtex.channel_for(f)
            if ch and r["last"] >= now - 90 and now >= self._nvx_cool.get(ch["id"], 0):
                return ch
        return None

    def _navtex_free(self, now):
        """True when nothing else wants the radio for the next few minutes."""
        if self.job is not None or self.decoders.active or self.ft8hop.on or self.rec is not None:
            return False
        if self.scheduler_busy() or getattr(self, "_hfdl_hop", None):
            return False
        return now - float(getattr(self, "last_user", 0) or 0) >= 120

    def _navtex_clock(self, now):
        """Once a second: start a listen when the HF survey hears NAVTEX, and end it when the broadcast is over."""
        if not self.dev:
            return
        nv = self._nvx
        if nv is None:
            if self.s.get("navtex_auto", True) and self.scan["state"] != "manual":
                ch = self._navtex_heard(now) if self._navtex_free(now) else None
                if ch:
                    self._navtex_begin(ch, now)
            return
        taken = (self.job is not None or self.decoders.active or self.rec is not None or self.survey is not None
                 or float(getattr(self, "last_user", 0) or 0) > nv["t0"] or abs(self.freq - nv["freq"]) > 100)
        if taken:
            self._navtex_end(now, "someone else is using the radio", 0)
            return
        age = now - nv["t0"]
        if age > self.NAVTEX_MAX_SECS:
            self._navtex_end(now, "time is up", self.NAVTEX_COOL_HIT)
        elif not self.navtex.last_tones:
            if age > self.NAVTEX_FIND_SECS:
                self._navtex_end(now, "no NAVTEX tones, so it was not NAVTEX", self.NAVTEX_COOL_MISS)
        elif now - self.navtex.last_tones > self.NAVTEX_QUIET_SECS:
            self._navtex_end(now, "the broadcast is over", self.NAVTEX_COOL_HIT)

    def _navtex_begin(self, ch, now):
        """Take the radio from the HF survey, tune the NAVTEX channel and listen.  The survey is set aside, not ended."""
        self._stop_scan()                                    # an HF survey is stashed here and carries on afterwards
        self.channel = None
        self._tune(ch["freq"], "USB", force=True)
        self.navtex.reset()
        self._nvx = {"id": ch["id"], "name": ch["name"], "freq": int(ch["freq"]), "t0": now, "msgs": 0}
        self._emit("event", {"level": "info", "text": f"The survey heard something on {ch['short']}: listening for NAVTEX messages"})
        self._push_state(True)

    def _navtex_end(self, now, why, cool):
        nv, self._nvx = self._nvx, None
        part = self.navtex.partial()
        if part:
            self._navtex_emit(dict(part))
        self._nvx_cool[nv["id"]] = now + cool
        n = nv["msgs"] + (1 if part else 0)
        self._emit("event", {"level": "info", "text": f"NAVTEX listen finished ({why}): {n} message{'' if n == 1 else 's'}. "
                                                      "The HF survey carries on."})
        self._push_state(True)

    # ------------------------------------------------------------------ daily HF survey (2.3.0)
    def _hf_cfg(self):
        c = dict(HF_DAILY_DEFAULTS)
        c.update(self.s.get("hf_daily") or {})
        return c

    def set_hf_daily(self, cfg):
        """Switch the daily HF survey on or off and set its report time, range and step."""
        def do():
            c = self._hf_cfg()
            for k in ("on", "at", "lo", "hi", "step", "mode", "idle_min", "push"):
                if k in (cfg or {}):
                    c[k] = cfg[k]
            c["on"] = bool(c["on"])
            hh, mm = [int(x) for x in str(c["at"]).split(":")[:2]]
            c["at"] = f"{hh % 24:02d}:{mm % 60:02d}"
            if "stop_at" in (cfg or {}):                      # a one-off time to switch the survey off by itself
                c["stop_at"], c["stop_next"] = self._hf_stop_time(cfg.get("stop_at"))
            self.s["hf_daily"] = c
            self._hf_next = 0.0
            if not c["on"]:
                c["stop_at"], c["stop_next"] = "", 0          # switched off by hand: a stop time no longer means anything
                self._hf_stop_survey()                        # report what there is so far
            self.s.save()
            self._push_state(True)
        self.call(do)

    @staticmethod
    def _hf_stop_time(text, now=None):
        """('HH:MM', next time that clock time comes round) for the one-off stop time, or ('', 0) for none."""
        text = str(text or "").strip()
        if not text:
            return "", 0
        try:
            hh, mm = [int(x) for x in text.split(":")[:2]]
        except ValueError:
            return "", 0
        now = time.time() if now is None else now
        lt = time.localtime(now)
        t = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, hh % 24, mm % 60, 0, 0, 0, -1))
        return f"{hh % 24:02d}:{mm % 60:02d}", (t if t > now + 5 else t + 86400)

    def _hf_stop_survey(self):
        """Stop the HF survey (running or set aside) and report what it has heard so far."""
        sv = getattr(self, "survey", None)
        mine = sv if sv and sv.get("tag") == "hf" else getattr(self, "_hf_stash", None)
        self._hf_stash = None
        if not mine:
            return
        self._hf_closing = True
        try:
            if mine.get("sweeps"):
                self.hf_report(mine, final=True)
            if sv is mine:
                self._stop_scan()
        finally:
            self._hf_closing = False

    def _hf_next_report(self, now):
        c = self._hf_cfg()
        hh, mm = [int(x) for x in c["at"].split(":")[:2]]
        lt = time.localtime(now)
        t = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, hh, mm, 0, 0, 0, -1))
        return t if t > now + 5 else t + 86400

    def _hf_idle(self, now):
        """True when nobody is using the radio and nothing else owns it: the survey may take it."""
        c = self._hf_cfg()
        if self.job is not None or self.scan["state"] != "manual" or self.decoders.active or self.ft8hop.on or self.rec is not None:
            return False
        if self.scheduler_busy() or getattr(self, "_hfdl_hop", None) or getattr(self, "_nvx", None):
            return False                                     # (a NAVTEX listen has the radio for a few minutes)
        return now - float(getattr(self, "last_user", 0) or 0) >= float(c["idle_min"]) * 60

    def _hf_clock(self, now):
        """Once a second: finish the day's HF survey at the report time and start the next, or (re)start it when idle."""
        c = self._hf_cfg()
        if not c["on"] or not self.dev:
            return
        if c.get("stop_next") and now >= c["stop_next"]:      # the one-off stop time has come: switch the survey off
            at = c.get("stop_at") or ""
            c["on"], c["stop_at"], c["stop_next"] = False, "", 0
            self.s["hf_daily"] = c
            self._hf_stop_survey()
            self.s.save()
            self._emit("event", {"level": "info", "text": f"Daily HF survey switched off at {at} as you asked"})
            self._push_state(True)
            return
        if not getattr(self, "_hf_next", 0):
            self._hf_next = self._hf_next_report(now)
        sv = getattr(self, "survey", None)
        if sv is not None and sv is getattr(self, "_hf_stash", None):
            self._hf_stash = None                            # it is running again: no longer set aside
        mine = sv if sv and sv.get("tag") == "hf" else getattr(self, "_hf_stash", None)
        if now >= self._hf_next:
            self._hf_next = self._hf_next_report(now)
            if mine:
                self.hf_report(mine, final=True)
                self._hf_stash = None
                if sv is mine:                           # still sweeping: begin the next day's survey straight away
                    self._hf_closing = True
                    try:
                        self._stop_scan()
                    finally:
                        self._hf_closing = False
                    self._hf_start(c, None)
                return
        if sv is None and self._hf_idle(now) and now - getattr(self, "_hf_try", 0) > 20:
            self._hf_try = now
            stash, self._hf_stash = getattr(self, "_hf_stash", None), None
            self._hf_start(c, stash)

    def _hf_start(self, c, resume):
        self.s["search_threshold_db"] = float(self.s.get("search_threshold_db", 8))
        self.start_search(int(c["lo"]), int(c["hi"]), int(c["step"]), c["mode"], "log", None, tag="hf", resume=resume)
        self._emit("event", {"level": "info", "text": "Daily HF survey " + ("carrying on" if resume else "started") +
                             f": {c['lo'] / 1e6:g}-{c['hi'] / 1e6:g} MHz, report at {c['at']}"})

    def hf_report(self, sv=None, final=False):
        """The HF survey so far as one line per station.  final=True saves it (HTML + CSV) and sends it to the phone."""
        sv = sv or getattr(self, "survey", None) or getattr(self, "_hf_stash", None)
        if not sv:
            return {"stations": [], "sweeps": 0, "running": False}
        now = time.time()
        names = {}
        for b, c, e in self.memory.scan_list():
            names.setdefault(int(round(e["freq"] / 1000)), e.get("name", ""))
        rows = [{"freq": f, "count": r["count"], "peak": r["peak"], "first": r["first"], "last": r["last"],
                 "hours": list(r["hours"]), "off": r.get("off")} for f, r in list(sv["rows"].items())]
        hop = int(sv["hops"][1] - sv["hops"][0]) if len(sv.get("hops") or []) > 1 else 0
        spurs = find_spurs([dict(r, off=r.get("off") or 0) for r in rows], hop, sv["step"]) if hop else set()
        rep = hfreport.build(rows, sv["sweeps"], sv["step"], sv["t0"], now, sv["lo"], sv["hi"], spurs, names,
                             {"gain": sv.get("gain"), "thr": sv.get("thr"), "antenna": " + ".join(sv.get("ants") or []) or sv.get("antenna")})
        rep["running"] = not final
        if final:
            try:
                folder = os.path.join(data_dir(), "surveys", "hf")
                os.makedirs(folder, exist_ok=True)
                base = time.strftime("hf_report_%Y%m%d_%H%M", time.localtime(now))
                with open(os.path.join(folder, base + ".html"), "w", encoding="utf-8") as fh:
                    fh.write(hfreport.to_html(rep))
                with open(os.path.join(folder, base + ".csv"), "w", encoding="utf-8-sig", newline="") as fh:
                    fh.write(hfreport.to_csv(rep))
                rep["file"] = base
            except OSError:
                swallowed(log, "engine:hf_report_files")
            self.s["hf_last_report"] = {"file": rep.get("file"), "t": now, "stations": len(rep["stations"]),
                                        "text": hfreport.summary_text(rep)}
            self.s.save()
            self._emit("hf_report", rep)
            self._emit("event", {"level": "info", "text": "HF report ready: " + hfreport.summary_text(rep)})
        return rep

    def stop_scan(self):
        self.call(lambda: (self._stop_scan(), self._push_state(True)))

    def _stop_scan(self):
        if self.scan["state"] != "manual":
            self.scan = {"state": "manual"}
        sv = getattr(self, "survey", None)
        if sv and sv.get("tag") == "hf":
            self.survey = None
            if not getattr(self, "_hf_closing", False):
                self._hf_stash = sv                       # you took the radio: the day's HF survey waits and carries on later
            return                                        # (its report is the daily one, not the pop-up survey report)
        if sv:
            self.survey = None
            rep = self.survey_report(sv, final=True)
            if rep["sweeps"] or rep["rows"]:
                self._emit("survey_report", rep)

    def survey_report(self, sv=None, final=False):
        """The band survey so far: every channel heard, busiest first, with how often it was active."""
        sv = sv or getattr(self, "survey", None)
        if not sv:
            return {"sweeps": 0, "rows": [], "running": False}
        now = time.time()
        sweeps = max(1, sv["sweeps"])
        names = {}
        for b, c, e in self.memory.scan_list():
            names.setdefault(int(round(e["freq"] / 1000)), e.get("name", ""))
        rows = []
        for f, r in list(sv["rows"].items()):
            busiest = max(range(24), key=lambda h: r["hours"][h])
            rows.append({"off": r.get("off"), "freq": f, "count": r["count"], "pct": round(min(100.0, 100.0 * r["count"] / sweeps), 1),
                         "peak": round(r["peak"], 1), "first": r["first"], "last": r["last"],
                         "hour": busiest if r["hours"][busiest] else None,
                         "name": names.get(int(round(f / 1000)), "")})
        hop = 0
        if len(sv.get("hops") or []) > 1:
            hop = int(sv["hops"][1] - sv["hops"][0])
        rows, summary = survey_audit(rows, sv["step"], sv["sweeps"], hop)
        rep = {"lo": sv["lo"], "hi": sv["hi"], "step": sv["step"], "mode": sv["mode"], "t0": sv["t0"], "t1": now,
               "sweeps": sv["sweeps"], "rows": rows, "summary": summary, "running": not final,
               "gain": sv.get("gain"), "auto_gain": sv.get("auto_gain"), "thr": sv.get("thr"), "antenna": " + ".join(sv.get("ants") or []) or sv.get("antenna")}
        if final and rows:
            try:
                folder = os.path.join(data_dir(), "surveys")
                os.makedirs(folder, exist_ok=True)
                name = time.strftime("survey_%Y%m%d_%H%M_", time.localtime(sv["t0"])) + f"{sv['lo'] / 1e6:.3f}-{sv['hi'] / 1e6:.3f}MHz.csv"
                with open(os.path.join(folder, name), "w", encoding="utf-8-sig", newline="") as fh:
                    w = csv.writer(fh)
                    w.writerow([f"# settings: RF gain {sv.get('gain')} dB{' (auto)' if sv.get('auto_gain') else ''}, "
                                f"sensitivity {sv.get('thr')} dB, step {sv['step'] / 1000:g} kHz, {sv['mode']}, "
                                f"antenna {' + '.join(sv.get('ants') or []) or sv.get('antenna') or 'default'}, {sv['sweeps']} sweeps"])
                    w.writerow(["frequency MHz", "covers MHz", "what it looks like", "memory name", "times heard",
                                "% of sweeps active", "peak dB", "first heard", "last heard", "busiest hour"])
                    for x in rows:
                        cov = f"{x['lo'] / 1e6:.4f}-{x['hi'] / 1e6:.4f}" if x["hi"] - x["lo"] > sv["step"] else ""
                        w.writerow([f"{x['freq'] / 1e6:.5f}", cov, x["kind"], x["name"], x["count"], x["pct"], x["peak"],
                                    time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(x["first"])),
                                    time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(x["last"])),
                                    "" if x["hour"] is None else f"{x['hour']:02d}:00"])
                rep["file"] = name
            except OSError:
                swallowed(log, "engine:survey_csv")
        return rep

    def clear_activity(self):
        self.call(lambda: (self.activity.clear(), self._emit("activity", [])))

    def _scan_tick(self, spec_db):
        """Called each block while scanning. Returns True if audio should be produced."""
        sc = self.scan
        now = time.time()
        st = sc["state"]
        if st == "hold":
            if self.sq_open:
                sc["resume_at"] = now + (self.s["scan_delay"] if sc.get("delay", True) else 0.2)
                return True
            if now < sc.get("resume_at", 0):
                return True
            sc["state"] = sc.get("prev", "scan")
            st = sc["state"]
        if st == "scan":
            return self._scan_memory(spec_db, now)
        if st == "search":
            return self._scan_search(spec_db, now)
        return True

    def _scan_memory(self, spec_db, now):
        sc = self.scan
        lst = sc["list"]
        if sc["phase"] == "dwell":
            if self.discard > 0:
                return False
            if self.sq_open:
                b, ch, c = lst[sc["idx"]]
                sc.update(state="hold", prev="scan", delay=c.get("delay", True),
                          resume_at=now + self.s["scan_delay"])
                self._log_hit(self.freq, self.level_db, c.get("name", ""))
                return True
            if now < sc["t"]:
                return False
            sc["phase"] = "next"
        # choose next channel; skip quickly over ones the spectrum shows are silent
        fs = self.dev.sample_rate
        for _ in range(min(len(lst), 64)):
            sc["idx"] = (sc["idx"] + sc.get("dir", 1)) % len(lst)
            b, ch, c = lst[sc["idx"]]
            if self.temp_lock and self._temp_locked(("m", b, ch), now):
                continue          # skipped for a while (SKIP button)
            off = c["freq"] - self.dev.center
            in_span = abs(off) < fs * 0.42 and abs(off) > 15000
            if in_span and self.spec_fresh and spec_db is not None:
                n = len(spec_db)
                i = int(n / 2 + off / fs * n)
                floor = float(np.median(spec_db))
                lvl = float(np.max(spec_db[max(0, i - 2): i + 3]))
                if lvl < floor + 6:
                    continue          # nothing there – no need to dwell
            self._go_channel(b, ch, c)
            self.discard = max(self.discard, 1)
            sc["phase"] = "dwell"
            sc["t"] = now + float(self.s["scan_dwell"])
            self._push_state(True)
            return False
        return False

    def _scan_search(self, spec_db, now):
        sc = self.scan
        if sc["phase"] == "check":
            # we stopped on a hit – confirm with the real squelch
            if self.discard > 0:
                return False
            if self.sq_open:
                sc.update(state="hold", prev="search", delay=True, resume_at=now + self.s["scan_delay"],
                          phase="hop")
                return True
            if now < sc["t"]:
                return False
            sc["phase"] = "hop"
        if sc["phase"] == "hop":
            sc["hop"] = (sc["hop"] + 1) % len(sc["hops"])
            sv = getattr(self, "survey", None)
            if sv and sc["hop"] == 0:
                if sv["visits"]:
                    sv["sweeps"] += 1             # one more full pass over the band
                sv["visits"] += 1
            c = sc["hops"][sc["hop"]]
            self._auto_antenna(c)                 # a sweep across 30 MHz switches to the HF input too
            if sv is not None and getattr(self, "_ant_now", None) and self._ant_now not in sv.setdefault("ants", []):
                sv["ants"].append(self._ant_now)  # the report says which inputs the sweep really used
            if self.dev.center != c:
                self.dev.set_center(c)
                self.discard = 2
            sc["phase"] = "listen"
            sc["spec_n"] = 0
            sc["acc"] = None
            return False
        if sc["phase"] == "listen":
            if self.discard > 0 or spec_db is None:
                return False
            sc["acc"] = spec_db if sc["acc"] is None else np.maximum(sc["acc"], spec_db)
            sc["spec_n"] += 1
            if sc["spec_n"] < 2:
                return False
            fs = self.dev.sample_rate
            peaks = find_peaks_db(sc["acc"], fs, self.dev.center, float(self.s["search_threshold_db"]),
                                  min_sep_hz=max(int(self.s["search_step"]), 5000))
            step = max(1, int(self.s["search_step"]))
            hits = []
            for f, lvl in peaks:
                f = on_grid(f, step)                     # exact 8.33 kHz grid (25000/3), not multiples of 8330
                if sc["lo"] <= f <= sc["hi"] and f not in self.search_lockouts and \
                        not (self.temp_lock and self._temp_locked_freq(f, now, max(2500, step // 2))):
                    hits.append((f, lvl))
                    self._log_hit(f, lvl, "")
                    sv = getattr(self, "survey", None)
                    if sv:
                        r = sv["rows"].get(f)
                        if r is None:
                            r = sv["rows"][f] = {"count": 0, "peak": lvl, "first": now, "last": now, "hours": [0] * 24,
                                                 "off": int(f - sc["hops"][sc["hop"]])}   # where in the hop it sits
                        r["count"] += 1
                        r["peak"] = max(r["peak"], lvl)
                        r["last"] = now
                        r["hours"][time.localtime(now).tm_hour] += 1
            if hits and self.s["search_mode"] == "stop":
                f, lvl = max(hits, key=lambda h: h[1])
                self.freq = f      # keep hardware centre, just move the channel
                if abs(self.offset()) < 15000:
                    self._tune(f, force=True)
                sc["phase"] = "check"
                sc["t"] = now + 0.25
                self._push_state(True)
                return False
            sc["phase"] = "hop"
            return False
        return False

    def _log_hit(self, f, lvl, name):
        a = self.activity.get(f)
        if a:
            a["count"] += 1
            a["level"] = round(max(a["level"], lvl), 1)
            a["last"] = time.strftime("%H:%M:%S")
        else:
            ch = next(((b, c, e) for b, c, e in self.memory.scan_list() if abs(e["freq"] - f) < 3000), None)
            self.activity[f] = {"freq": f, "level": round(lvl, 1), "count": 1,
                                "first": time.strftime("%H:%M:%S"), "last": time.strftime("%H:%M:%S"),
                                "name": name or (ch[2]["name"] if ch else ""), "mode": self.mode}
        self._emit("activity", sorted(self.activity.values(), key=lambda x: -x["count"])[:300])

    # ------------------------------------------------------------------ state
    def state(self):
        ch = None
        if self.channel:
            b, c, e = self.channel
            ch = {"bank": b, "ch": c, "name": e.get("name", ""), "lockout": e.get("lockout", False),
                  "tag": e.get("tag", "")}
        sc = self.scan["state"]
        return {
            "freq": self.freq, "mode": self.mode, "step": int(self.s["step"]),
            "gain": float(self.s["rf_gain"]), "agc": bool(self.s["agc"]),
            "gain_eff": (round(self.job_gain, 1) if self.job_gain is not None and self.job_gain != float(self.s["rf_gain"]) else round(self.ag_cur, 1) if self.ag_cur is not None and self.ag_cur != float(self.s["rf_gain"]) else None),
            "auto_gain": bool(self.s.get("auto_gain")),
            "squelch": float(self.s["squelch"]), "level": round(self.level_db, 1),
            "sq_open": bool(self.sq_open), "ctcss": self.tones.tone if time.time() - self.tone_t < 8 else None, "dcs": self.tones.dcs if time.time() - self.tone_t < 8 else None, "rds": self.rds.info() if self.mode == "WFM" else None, "aero_last_lock": self.s.get("aero_last_lock"), "meteors": self.meteors.counts() if meteorscatter.active(self.freq, self.mode) else None, "navtex": self.navtex.status() if navtex.active(self.freq, self.mode) else None, "mpt": self.mpt.status() if self.mode in ("NFM", "FM") else None, "ant_now": getattr(self, "_ant_now", None), "hunt": self.hunt.status() if self.hunt else None, "scan": sc, "scan_prev": self.scan.get("prev"),
            "channel": ch, "decoder": self.decoders.active, "decoder_sub": self.decoders.sub,
            "recording": self.rec is not None,
            "center": self.dev.center if self.dev else self.freq,
            "fs": self.dev.sample_rate if self.dev else 2400000,
            "device": self.dev.label if self.dev else "",
            "search": {"start": self.s["search_start"], "stop": self.s["search_stop"],
                       "step": self.s["search_step"], "mode": self.s["search_mode"],
                       "threshold": self.s["search_threshold_db"],
                       "until": (self.survey or {}).get("until"), "plan": self.s.get("survey_plan")},
            "navtex_auto": bool(self.s.get("navtex_auto", True)),
            "navtex_listen": ({"id": self._nvx["id"], "name": self._nvx["name"], "since": self._nvx["t0"], "msgs": self._nvx["msgs"]}
                              if self._nvx else None),
            "hf_daily": dict(self._hf_cfg(), running=bool((self.survey or {}).get("tag") == "hf"),
                             waiting=bool(getattr(self, "_hf_stash", None)), next=getattr(self, "_hf_next", 0) or None,
                             sweeps=((self.survey or getattr(self, "_hf_stash", None)) or {}).get("sweeps", 0),
                             last=self.s.get("hf_last_report")),
            "priority": self.priority,
            "lockouts": self.lockout_info(),
            "auto_identify": bool(self.s.get("auto_identify", True)),
            "hf_only": bool(self.s.get("rsp2_hf_only", False)),   # the RSP2 has only an HF aerial: VHF/UHF goes to the discone
            "mute_digital_audio": bool(self.s.get("mute_digital_audio", True)),
            "dsd_audio_via_andysdr": bool(self.s.get("dsd_audio_via_andysdr", True)),
            "dsd_gate": bool(self.s.get("dsd_gate", False)),
            "bw": self.rx.bandwidth() if self.rx else 0, "bw_auto": bool(self.s.get("bw_auto", True)),
            "auto_owned": self.auto_owned,
            "hotspot": {"mode": self.s.get("hotspot_mode", "all") if self.s.get("hotspot_mode") in self.HOTSPOT_MODES else "all",
                        "name": str(self.s.get("hotspot_name", "My hotspot")), "freq": int(self.s.get("hotspot_freq", 435000000)),
                        "cc": int(self.s.get("hotspot_cc", 1)), "ts": int(self.s.get("hotspot_ts", 2)), "tg": str(self.s.get("hotspot_tg", ""))},
            "notch": {"on": bool(self.s.get("notch_on", False)), "hz": float(self.s.get("notch_hz", 1000)),
                      "q": float(self.s.get("notch_q", 20)), "auto": bool(self.s.get("auto_notch", False)),
                      "found": list(self.rx.notch.active) if self.rx else []},
            "signal": self.signal,
            "job": {"name": self.job["name"], "action": self.job.get("action")} if self.job else None,
        }

    def _push_state(self, force=False):
        now = time.time()
        if force or now - self._last_state > 0.2:
            self._last_state = now
            self._emit("state", self.state())

    # ------------------------------------------------------------------ main loop
    def _run(self):
        self.refresh_devices()
        self._open_device(self.s["device"])
        pending = np.zeros(0, np.complex64)
        last_pri = 0
        while self.running:
            # control commands
            try:
                while True:
                    fn, a, kw = self.cmd_q.get_nowait()
                    try:
                        fn(*a, **kw)
                    except Exception as e:
                        log.exception("command")
                        self._emit("event", {"level": "error", "text": str(e)})
            except queue.Empty:
                pass
            self._gcal_watch(time.time())     # runs even when no samples arrive, which is the case it is there for
            self._ft8hop_tick(time.time())
            self._hfdl_tick(time.time())
            if getattr(self, "_reopen_req", False):
                try:
                    self._reopen_now()
                except Exception:                          # noqa: BLE001
                    log.exception("receiver restart")
                pending = np.zeros(0, np.complex64)
            fs = self.dev.sample_rate
            block = int(fs * BLOCK_SECONDS)
            try:
                x = self.dev.read(block - len(pending))
            except Exception as e:
                log.exception("read")
                self._emit("event", {"level": "error", "text": f"Receiver error: {e}"})
                time.sleep(1)
                try:
                    self._open_device(self.dev.key)
                except Exception:
                    swallowed(log, "engine:1915")
                pending = np.zeros(0, np.complex64)
                continue
            pending = np.concatenate((pending, x)) if len(pending) else x
            if len(pending) < block:
                continue
            iq, pending = pending[:block], pending[block:]
            tnow = time.time()
            if tnow - getattr(self, "_sv_clock_t", 0) >= 1.0:       # band survey timer / planned start, once a second
                self._sv_clock_t = tnow
                try:
                    self._survey_clock(tnow)
                except Exception:      # noqa: BLE001
                    swallowed(log, "engine:survey_clock")
                try:
                    self._adsb_gain()
                    self._health_tick(tnow)
                except Exception:      # noqa: BLE001
                    swallowed(log, "engine:adsb_gain")
            if self.discard > 0:
                self.discard -= 1
                self.spec_fresh = False
                if self.scan["state"] != "manual":
                    self._scan_tick(None)
                continue

            spec_db = self.spec.process(iq, alpha=0.6 if self.scan["state"] == "manual" else 1.0)
            self.spec_fresh = True
            if self.pass_meter is not None:
                self._pass_tick(spec_db, fs, time.time())
            if self.hunt is not None:
                self._hunt_tick(spec_db, fs, time.time())
            self._bias_tick(spec_db, time.time())
            self._gaincal_tick(spec_db, time.time())
            q = np.clip((spec_db - SPEC_MIN_DB) / (SPEC_MAX_DB - SPEC_MIN_DB) * 255, 0, 255).astype(np.uint8)
            out = {"center": self.dev.center, "fs": fs, "freq": self.freq,
                   "data": q.tobytes(), "min": SPEC_MIN_DB, "max": SPEC_MAX_DB}
            if "lband" in self.fine_views:
                fine = self.dspec.process(iq, getattr(self.spec, "dc_fill", True))
                if fine is not None:
                    out["fine"] = display_bytes(fine, SPEC_MIN_DB, SPEC_MAX_DB)
            self._emit("spectrum", out)

            zs = getattr(self, "zombies", None)
            if zs is not None and zs.session is not None and zs.session.get("via") == "rsp2":
                try:
                    zs.probe(spec_db, self.dev.center, fs, zs.session["freq"])     # looking for the zombie's carrier
                except Exception:      # noqa: BLE001
                    swallowed(log, "engine:zombie_probe")

            out = self.rx.process(iq, self.offset())
            self.level_db = out["level_db"]
            self.sq_open = out["squelch_open"]
            cj = getattr(self, "_centre_job", None)
            if cj is not None and cj.feed(out["iq240"], self.freq, (spec_db, self.dev.center, fs)):
                self._centre_job = None
            self._autogain_tick(time.time())

            produce = True
            if self.scan["state"] != "manual":
                produce = self._scan_tick(spec_db)

            # priority channel check (Pro-2045 style: every 2 s, only if in view)
            if self.priority and time.time() - last_pri > 2 and self.scan["state"] in ("manual", "scan"):
                last_pri = time.time()
                self._priority_check(spec_db)

            if self.decoders.active in ("adsb", "goes", "metop", "meshsdr", "ism", "aero", "ais"):
                self.decoders.feed_iq(iq, fs, self.offset())    # these decoders work on the raw samples; no audio
            elif produce:
                try:
                    self._auto_feed(out)
                except Exception:
                    log.exception("auto-identify")
                self.decoders.feed(out)
                audio = out["audio"]
                voice = False
                if self.decoders.active in MUTE_WHEN_DECODING and self.s.get("mute_digital_audio", True):
                    audio = np.zeros_like(audio)         # no coded noise while a digital decoder runs
                da = self.decoders.dsd_audio
                if self.decoders.active == "dsd" and da is not None:
                    v = da.take(len(audio))              # the decoded voice from DSD-FME, so VOLUME and remote work
                    if v is not None:
                        audio = v * float(self.s.get("dsd_voice_gain", 1.0)) + (0 if self.s.get("mute_digital_audio", True) else audio)
                        voice = True
                pcm = np.clip(audio * 32767, -32767, 32767).astype("<i2").tobytes()
                self._emit("audio", pcm)
                if self.rec:
                    self.rec.writeframes(pcm)
                now = time.time()
                if np.any(audio):
                    self.replay.append((now, pcm, self.freq, self.mode))
                    if not voice:                        # digital calls are saved one file per call by DSD-FME
                        self.tm.add(now, pcm, self.freq, self.mode)
                if meteorscatter.active(self.freq, self.mode) and out.get("audio_ungated") is not None:
                    for p in self.meteors.feed(out["audio_ungated"], self.freq):
                        self._emit("meteor", {"who": "Meteor ping", "to": f"{p['secs']} s",
                                              "text": f"{p['snr']} dB, Doppler {p['doppler']:+d} Hz", "freq": int(self.freq)})
                if navtex.active(self.freq, self.mode) and out.get("audio_ungated") is not None:
                    for m in self.navtex.feed(out["audio_ungated"]):
                        self._navtex_emit(m)
                if self.mode == "WFM" and out.get("mpx") is not None and self.rds.feed(out["mpx"]):
                    inf = self.rds.info()
                    if inf and inf["ps"] and (inf["pi"], inf["ps"]) != self._rds_logged:
                        self._rds_logged = (inf["pi"], inf["ps"])
                        self._emit("rds", {"who": inf["ps"], "to": inf["pty"], "text": inf["rt"] or f"PI {inf['pi']}",
                                           "freq": int(self.freq), "key": f"rds:{inf['pi']}:{inf['ps']}"})
                if self.mode in ("NFM", "FM") and self.sq_open and out.get("disc") is not None:
                    if self.tones.feed(out["disc"]) is not None:
                        self.tone_t = now
                    if out.get("audio_ungated") is not None:
                        for m in self.mpt.feed(out["audio_ungated"]):
                            who, to, text = mpt1327.describe(m)
                            self._emit("mpt1327", {"who": who, "to": to, "text": text, "freq": int(self.freq), "msg": m["msg"]})
                            if m["msg"] == "GTC":
                                self._emit("event", {"level": "info", "text": f"MPT1327: {who} calling {to}, channel {m['chan']}"})
                        for hit in self.seltones.feed(out["audio_ungated"]):
                            hit.update(freq=int(self.freq), t=now)
                            self._emit("seltone", hit)
                            self._emit("event", {"level": "info", "text": f"{hit['type']}: {hit['text']} on {self.freq / 1e6:.4f} MHz"})
                if now - self._tm_t > 1.0:
                    self._tm_t = now
                    self.tm.tick(now)

                    if int(now) % 600 == 0:
                        self.tm.prune(now)
                    if self.msgdb is not None and int(now) % 10 == 0:
                        self.msgdb.flush()
            self._push_state()

    def _priority_check(self, spec_db):
        b, ch = self.priority
        c = self.memory.all()["banks"][str(b)]["channels"].get(str(ch))
        if not c or spec_db is None:
            return
        fs = self.dev.sample_rate
        off = c["freq"] - self.dev.center
        if abs(off) > fs * 0.42:
            return
        n = len(spec_db)
        i = int(n / 2 + off / fs * n)
        if spec_db[max(0, i - 2): i + 3].max() > np.median(spec_db) + 10 and self.freq != c["freq"]:
            self._emit("event", {"level": "info", "text": f"Priority channel active: {c['name']}"})
            if self.scan["state"] == "scan":
                self.scan.update(state="hold", prev="scan", resume_at=time.time() + self.s["scan_delay"])
            self._go_channel(b, ch, c)
