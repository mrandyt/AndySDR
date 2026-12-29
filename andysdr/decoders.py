"""Decoder manager.

Built in:   WEFAX weather fax images, SSTV pictures (Martin, Scottie, Robot, PD modes).
External (free programs, put them in the 'decoders' folder next to AndySDR.exe):
  * DSD-FME     – DMR, P25 Phase 1/2, NXDN, dPMR, YSF, M17, ProVoice, EDACS, X2-TDMA (voice + data)
  * multimon-ng – POCSAG 512/1200/2400, FLEX, APRS/AFSK1200, DTMF, ZVEI, EAS, Morse, Hapn ...
  * SatDump     – Meteor-M LRPT weather satellite images (137.1 / 137.9 MHz)
  * ADS-B       – built in: 1090 MHz Mode S / ADS-B aircraft tracking (see adsb.py)
  * TETRA       – complex baseband is streamed over UDP for an external TETRA demodulator.
    UK emergency-service TETRA (Airwave) is encrypted: only unencrypted networks can be decoded.

AndySDR feeds DSD-FME exactly like SDR++'s network audio sink (TCP, 48 kHz, 16-bit mono),
so `dsd-fme -i tcp:127.0.0.1:7355` works unchanged.
"""
from collections import deque
import glob
import logging
import math
import json
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import wave

import numpy as np
from scipy import signal

from .config import app_dir, data_dir
from .iqbridge import IqBridge
from . import aero as aero_mod
from . import lrptfilter
from .ft8 import Ft8Decoder, match_freq
from .morse import MorseDecoder
from .acars import AcarsDecoder
from .vdl2 import Vdl2Decoder
from .hfdl import HfdlBand
from .radiosonde import RadiosondeDecoder
from . import capturemeta, childjob, imgcheck
from .sstv import SstvDecoder
from .wefax import WefaxDecoder
from .tetrademod import TetraDemod
from .tetrapol import TetrapolDemod

log = logging.getLogger("andysdr.decoders")
from .quietlog import swallowed  # noqa: E402
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
# the last few hundred lines of decoder output, kept in memory so CHECK MY SYSTEM can include them in the diagnostics zip
# (digital voice prints a line per frame, so it has a list of its own and cannot push a satellite pass or a pager out of the other one)
RECENT = deque(maxlen=400)          # every decoder except DSD-FME
RECENT_DSD = deque(maxlen=400)      # DSD-FME (DMR, P25, NXDN, ...)

ISM_RATE = 250000          # rtl_433's usual sample rate; fine for the 433 / 868 / 315 / 915 MHz sensors
ISM_AGC = 12.0             # keep the background noise at about this many 8-bit steps (a dongle at normal gain gives 5-15)

DSD_MODES = {
    "auto": ["-ft"], "dmr": ["-fs"], "p25p1": ["-f1"], "p25p2": ["-f2"],
    "nxdn48": ["-fi"], "nxdn96": ["-fn"], "dpmr": ["-fm"], "ysf": ["-fy"], "m17": ["-fz"],
    "provoice": ["-fp"], "x2tdma": ["-fx"],
    "dstar": ["-fd"],                                   # D-STAR voice
    "hotspot": ["-fa"],                                 # your own hotspot: DMR + YSF (Fusion) + D-STAR at once
    "dmr_inv": ["-fs", "-xr"], "dpmr_inv": ["-fm", "-xd"],
    "bm": ["-fs"],                                      # BrandMeister over the internet (andysdr.netdmr): no radio needed   # inverted-polarity DMR / dPMR (some radios and RTL dongles)
}

# Trunk following. These sub-modes add DSD-FME's -T, which makes it read the control channel and chase each call
# onto the channel it has been given. It needs something to retune, and that something is AndySDR's own rigctl
# server (see andysdr.rigctl): -U is the port it connects to. The channel map, where the system needs one, is added
# at launch because its path is only known then.
DSD_TRUNK = {"dmr_trunk": ["-fs"], "p25_trunk": ["-f1"], "p25p2_trunk": ["-f2"], "nxdn48_trunk": ["-fi"]}
TRUNK_NAMES = {"dmr_trunk": "DMR trunked (Tier III, Capacity+, Connect+)", "p25_trunk": "P25 trunked",
               "p25p2_trunk": "P25 Phase 2 trunked", "nxdn48_trunk": "NXDN trunked"}

DECODERS = {
    "dsd":    {"name": "Digital voice (DSD-FME)", "exe": "dsd-fme",
               "help": "DMR, P25, NXDN, dPMR, YSF, M17, D-STAR. Pick the sub-mode or Auto. Use the Inverted entries if a DMR/dPMR signal shows sync but garbage."},
    "pager":  {"name": "Pagers POCSAG/FLEX (multimon-ng)", "exe": "multimon-ng",
               "help": "Shows pager address and message text."},
    "data":   {"name": "APRS / DTMF / ZVEI / EAS (multimon-ng)", "exe": "multimon-ng",
               "help": "Packet radio (AFSK1200), touch-tones, selcall, EAS alerts."},
    "wefax":  {"name": "WEFAX weather fax (built in)", "exe": None,
               "help": "HF fax charts e.g. Northwood 2618.5/4610/8040/11086.5 kHz USB."},
    "sstv":   {"name": "SSTV pictures (built in)", "exe": None,
               "help": "Slow-scan TV: ISS 437.550 NFM (older events 145.800), 2 m 144.500 NFM, 20 m 14.230 USB. Mode found from the VIS header."},
    "lrpt":   {"name": "Meteor-M LRPT satellite (SatDump)", "exe": "satdump",
               "help": "Records the pass, then SatDump makes the images. 137.9 MHz, DIG25 mode."},
    "funcube": {"name": "AO-73 FUNcube-1 satellite telemetry (built in)", "exe": None,
               "help": "145.935 MHz, while the satellite is up. Reads the temperatures, battery and solar panels of a small British satellite in orbit. See the SPACE DATA tab; tick AO-73 in the satellite list to record every pass by itself."},
    "satpkt": {"name": "CANVAS satellite packets, 9600 baud (built in)", "exe": None,
               "help": "437.250 MHz, while the satellite is up. Reads the packets of CANVAS, a small American satellite that studies lightning. See the SPACE DATA tab; tick CANVAS in the satellite list to record every pass by itself."},
    "ft8":    {"name": "FT8 / FT4 weak-signal digital (ft8_lib)", "exe": "decode_ft8",
               "help": "Decodes FT8 (15 s) or FT4 (7.5 s) in USB mode – tune the dial frequency (e.g. 14.074 MHz). Starts by itself on FT8/FT4 channels from the band plan."},
    "rtty":   {"name": "RTTY / DWD weather teletype (built in)", "exe": None,
               "help": "Radioteletype, 50 baud 450 Hz shift (DWD Pinneberg weather texts: sea forecasts, gale warnings, station reports). Tune USB about 1.5 kHz below the listed frequency, e.g. 145.8 kHz for DDH47 on 147.3 kHz, 4581.5 for 4583 kHz, 10099.3 for 10100.8 kHz. The tones are found by themselves and either polarity works; text appears line by line in the decoder log."},
    "wspr":   {"name": "WSPR propagation beacons (rtlsdr-wsprd)", "exe": "wspr_decode",
               "help": "Decodes WSPR beacons in 2-minute slots on the even UTC minute, in USB mode – tune a WSPR dial frequency (e.g. 14.0956 MHz). Spots appear on the FT8 page list and map (mode WSPR) with power and distance, and count towards the Propagation chart."},
    "morse":  {"name": "Morse code / CW (built in)", "exe": None,
               "help": "Reads Morse from the audio: finds the tone, follows the speed (5-50 WPM) and prints the text on a ticker tape. Use CW mode on the HF bands. Press the MORSE key to open it."},
    "goes":   {"name": "GOES HRIT weather satellite (SatDump)", "exe": "satdump",
               "help": "1694.1 MHz GOES-East/West images and EMWIN. Needs a dish + L-band LNA; the receiver is shared with SatDump over a local rtl_tcp link."},
    "metop":  {"name": "Metop AHRPT weather satellite (SatDump)", "exe": "satdump",
               "help": "1701.3 MHz Metop-B / Metop-C direct broadcast (AVHRR pictures and more). Needs a dish + L-band LNA and the 6 or 10 MS/s sample rate; the receiver is shared with SatDump over a local rtl_tcp link."},
    "aero":   {"name": "Inmarsat AERO aircraft satellite messages (SatDump)", "exe": "satdump",
               "help": "1545 MHz L-band (Alphasat 25E from the UK). Reads the aircraft ACARS text the Inmarsat satellite sends to aircraft (600, 1200 and 10500 bit/s) and lists it in AIRCRAFT TEXT. Needs an L-band patch or helix antenna with an LNA (bias-T); the receiver is shared with SatDump over a local rtl_tcp link. Voice is not decoded."},
    "acars":  {"name": "ACARS aircraft text messages (built in)", "exe": None,
               "help": "AM, 131.xxx MHz (UK: 131.525, 131.725, 131.825). Reads the airline text messages: registration, flight, label and message. See the AIRCRAFT TEXT tab."},
    "vdl2":   {"name": "VDL Mode 2 aircraft data link (built in)", "exe": None,
               "help": "136.xxx MHz (UK: 136.975 is the busiest, then 136.725-136.925). Reads the digital aircraft data link (D8PSK, 10.5 kbaud) and lists the ACARS messages inside it in the AIRCRAFT TEXT tab."},
    "hfdl":   {"name": "HFDL aircraft data link on HF (built in)", "exe": None,
               "help": "HF 2.9-22 MHz (USB). Reads the long-range aircraft data link that ocean-crossing airliners use: logons, position and performance reports and ACARS text, from every ground station channel in the band at once. AUTO follows the time of day (lower bands at night, higher by day); or pick a band. Works with the loop on the RSP2. ACARS messages are listed in AIRCRAFT TEXT."},
    "sonde":  {"name": "Radiosondes / weather balloons RS41 (built in)", "exe": None,
               "help": "Narrow FM, 400-406 MHz. Reads the Vaisala RS41 balloons the Met Office launches: position, height, speed and serial. See the SONDES tab."},
    "adsb":   {"name": "ADS-B aircraft 1090 MHz (built in)", "exe": None,
               "help": "Tunes to 1090 MHz and tracks aircraft (callsign, position, altitude, speed). See the ADS-B tab."},
    "ais":    {"name": "AIS ships 161.975 / 162.025 MHz (built in)", "exe": None,
               "help": "Marine VHF. Reads the position beacons ships broadcast (name, type, speed, course, position) and plots them in the AIS SHIPS tab. Needs an aerial with a view of the sea or a river; range is about line of sight."},
    "meshsdr": {"name": "MeshCore with just an SDR (built in, receive only)", "exe": None,
               "help": "Decodes MeshCore LoRa packets straight from the SDR: lists repeaters, room servers and other nodes from their adverts and reads public / #hashtag channel messages. No LoRa board needed. See the MESHCORE tab."},
    "ism":    {"name": "ISM sensors: weather stations, thermometers, TPMS, doorbells (rtl_433)", "exe": "rtl_433",
               "help": "433.92 / 868.3 / 315 / 915 MHz. Runs the free rtl_433 program on your receiver and lists every sensor it recognises "
                       "(several hundred kinds) with its latest readings. See the SENSORS tab."},
    "tetra":  {"name": "TETRA (built-in demodulator + osmo-tetra)", "exe": "tetra-rx",
               "help": "Decodes the TETRA downlink (25 kHz, DIG25 mode, tune to the carrier centre): network codes (MCC/MNC), "
                       "cell and call set-up and text messages. Encrypted traffic (UK Airwave) shows signalling only, no speech."},
    "tetrapol": {"name": "TETRAPOL (built-in demodulator + Tetrapol-kit)", "exe": "tetrapol_dump",
               "help": "Decodes the TETRAPOL control channel (GMSK 8 kbit/s, 12.5 kHz, DIG mode, tune to the carrier centre): cell and network "
                       "codes, call set-ups and short messages. There is no free speech decoder for TETRAPOL, so you get signalling, not speech. "
                       "TETRAPOL is not used in the UK (France, Spain, Switzerland, Czech Republic and others)."},
}


def find_exe(base, overrides=None):
    if overrides and overrides.get(base) and os.path.exists(overrides[base]):
        return overrides[base]
    exe = base + (".exe" if sys.platform.startswith("win") else "")
    roots = [os.path.join(app_dir(), "decoders"), os.path.join(data_dir(), "decoders"), app_dir()]
    for r in roots:
        hits = glob.glob(os.path.join(r, "**", exe), recursive=True)
        # top-most copy first (DSD-FME zips also contain patched variants in sub-folders)
        hits.sort(key=lambda h: (h.count(os.sep), len(h)))
        if hits:
            return hits[0]
    return shutil.which(base)


_PULSE = {"proc": None}


def _ensure_pulse(dsd_exe, log):
    """DSD-FME's Windows release is a Cygwin build that plays voice through PulseAudio.
    If the release ships pulseaudio.exe, start it (once) so decoded voice is heard."""
    if not sys.platform.startswith("win"):
        return
    p = _PULSE["proc"]
    if p and p.poll() is None:
        return
    root = os.path.dirname(dsd_exe)
    dec_root = os.path.normcase(os.path.join(app_dir(), "decoders"))
    for _ in range(3):  # look in the exe folder and up to two parents inside decoders/
        hits = sorted(glob.glob(os.path.join(root, "**", "pulseaudio.exe"), recursive=True),
                      key=lambda h: h.count(os.sep))
        if hits:
            try:
                _PULSE["proc"] = _popen([hits[0], "--exit-idle-time=-1"],
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                        stdin=subprocess.DEVNULL)
                time.sleep(1.5)
                log("Started DSD-FME's PulseAudio for voice output")
            except OSError as e:
                log(f"PulseAudio did not start ({e}) – DSD-FME will decode without sound")
            return
        parent = os.path.dirname(root)
        if parent == root or not os.path.normcase(parent).startswith(dec_root):
            return
        root = parent


def stop_pulse():
    p = _PULSE["proc"]
    if p and p.poll() is None:
        try:
            p.terminate()
        except OSError:
            pass
    _PULSE["proc"] = None


def _popen(args, **kw):
    flags = 0
    if sys.platform.startswith("win"):
        flags = 0x08000000  # CREATE_NO_WINDOW
    proc = subprocess.Popen(args, creationflags=flags, cwd=os.path.dirname(args[0]) or None, **kw)
    childjob.adopt(proc)           # ends with AndySDR, however AndySDR ends (see childjob.py)
    return proc


class _Reader(threading.Thread):
    """Reads a decoder's text output and passes cleaned lines on."""

    def __init__(self, stream, cb, filt=None):
        super().__init__(daemon=True)
        self.stream, self.cb, self.filt = stream, cb, filt

    def run(self):
        for raw in iter(self.stream.readline, b""):
            line = ANSI.sub("", raw.decode("utf-8", "replace")).strip()
            if line and (self.filt is None or self.filt(line)):
                self.cb(line)


class DiscConditioner:
    """Cleans the FM-discriminator audio before DSD-FME sees it.

    A 4FSK signal (DMR, P25, NXDN, dPMR, M17, YSF) has symbols spread evenly either side of zero, so
    any steady offset in the discriminator output is purely tuning error (a few ppm of an RTL
    dongle's crystal at 450 MHz is already ~1 kHz, about half the DMR outer-symbol deviation).
    A slow, signal-gated average of that offset is subtracted so the decoder gets a centred eye.
    No filtering is applied (DSD-FME wants unfiltered discriminator audio)."""

    def __init__(self, fs=48000, tau=1.0):
        self.alpha = 1.0 - math.exp(-1.0 / (fs * tau))
        self.dc = 0.0

    def process(self, d, signal_present=True):
        if len(d) == 0:
            return d
        if signal_present:
            m = float(np.mean(d))
            # block mean folded into the running estimate (block = 50 ms ~ 2400 samples)
            k = 1.0 - (1.0 - self.alpha) ** len(d)
            self.dc += k * (m - self.dc)
        return d - np.float32(self.dc)


class TcpAudioServer(threading.Thread):
    """SDR++ style network sink: any client connecting gets 48 kHz s16le mono."""

    def __init__(self, port):
        super().__init__(daemon=True)
        self.port = port
        self.clients = []
        self.backlog = []            # audio that arrived before the decoder connected (its start-up takes a second or two)
        # Each decoder manager gets a port of its OWN. Both receivers (RSP2 and discone) bound 7355 with SO_REUSEADDR,
        # which Windows allows twice over - so a decoder could connect to the other receiver's audio: the discone's
        # DMR decoder fed the RSP2's HF noise, voice "every now and again" (13 Dec). 7355 is kept when it is free
        # (so dsd-fme -i tcp:127.0.0.1:7355 by hand still works); otherwise Windows picks a free one.
        self.srv = None
        for p in ([port, 0] if port else [0]):
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                srv.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            try:
                srv.bind(("127.0.0.1", p))
            except OSError:
                srv.close()
                continue
            self.srv = srv
            break
        if self.srv is None:
            raise OSError("no free port for the decoder's audio")
        self.port = self.srv.getsockname()[1]
        self.srv.listen(4)
        self.running = True

    def run(self):
        while self.running:
            try:
                c, _ = self.srv.accept()
                c.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                for b in self.backlog:
                    c.sendall(b)
                self.backlog = []
                self.clients.append(c)
            except OSError:
                break

    def send(self, pcm):
        if not self.clients:
            self.backlog = (self.backlog + [pcm])[-100:]     # at most ~5 s
            return
        for c in list(self.clients):
            try:
                c.sendall(pcm)
            except OSError:
                self.clients.remove(c)

    def stop(self):
        self.running = False
        try:
            self.srv.close()
        except OSError:
            pass
        for c in self.clients:
            try:
                c.close()
            except OSError:
                pass


LRPT_RETRY_BELOW_BYTES = 2_000_000   # ~30 s of 72k LRPT frames: less than this, also try the 80k pipeline
LRPT_GOOD_BYTES = 8_000_000          # ~2 min of frames: a pass worth keeping only as pictures
LRPT_KEEP_RECORDINGS = 6             # newest raw 137 MHz recordings kept (each is 0.2-0.5 GB)


def use_satdump_filled(out):
    """SatDump writes "MSU-MR (Filled)" beside "MSU-MR" when asked to fill missing data. Keep only the filled pictures,
    under the usual MSU-MR name (the gallery, north-up turning and checks all look there), and return the fill figure
    of the unmended ones so the pass report still says how the signal was. None when there is no filled set."""
    plain = os.path.join(out, "MSU-MR")
    filled = os.path.join(out, "MSU-MR (Filled)")
    if not os.path.isdir(filled) or not glob.glob(os.path.join(filled, "*.png")):
        return None
    before = None
    try:
        before = imgcheck.folder_fill(plain) if os.path.isdir(plain) else None
    except Exception:                                    # noqa: BLE001
        swallowed(log, "decoders:satdump_fill")
    try:
        shutil.rmtree(plain, ignore_errors=True)
        os.replace(filled, plain)
    except OSError:
        swallowed(log, "decoders:satdump_fill_move")
        return None
    return before or {}


def _prune_lrpt_recordings(folder, keep=LRPT_KEEP_RECORDINGS):
    """Only the newest few raw LRPT recordings stay, so keeping poor passes cannot fill the disk."""
    try:
        fs = sorted(glob.glob(os.path.join(folder, "lrpt_*.wav")), key=os.path.getmtime, reverse=True)
        for f in fs[keep:]:
            try:
                os.remove(f)
            except OSError:
                pass
    except OSError:
        pass


class DecoderManager:
    def __init__(self, settings, emit, tag=""):
        self.settings = settings
        self.emit = emit           # emit(kind, payload) -> GUI
        self.tag = tag             # which receiver this belongs to ("" main, "rx2" second): keeps their files apart
                                   # when both record the same pass
        self.pass_key = None       # satellite pass being recorded (for the pass report)
        self.pass_done = None      # callback(key, pictures, total, note) when SatDump has finished a pass
        self.active = None
        self.sub = "auto"
        self.proc = None
        self.feed_q = None
        self.wefax = None
        self.junk_hook = None               # engine: called with the decoder id when a picture decoder is only making junk
        self.dsd_audio = None             # dsdaudio.DsdAudio: DSD-FME's voice, back through AndySDR
        self.sstv = None
        self.tcp = None
        self.udp = None
        self.tetra_demod = None
        self.tetra_state = {}
        self.tetrapol_demod = None
        self.tetrapol_state = {}
        self.rec = None
        self.rec_path = None
        self._lrpt_filter = lrptfilter.LrptFilter(240000)   # applied to 137 MHz Meteor passes only
        self.resample_state = None
        self.images_dir = os.path.join(data_dir(), "images")
        self.status = "off"
        self.on_pager = None       # set by the radio: on_pager(line) -> Pager Messages tab
        self.on_dsd_line = None    # set by the radio: on_dsd_line(line) -> the Last heard list
        self.ft8 = None
        self.wspr = None
        self.rtty = None
        self._rtty_line = ""
        self.freq_fn = None        # set by the radio: () -> tuned frequency (Hz)
        self.job_fn = None         # set by the radio: () -> running scheduled job (dict) or None
        self.dial_fn = None        # set by the radio: () -> FT8 dial frequency of the tuned channel (Hz)
        self.ft8_history = []
        self.acars = None
        self.sonde = None
        self.vdl2 = None
        self.hfdl = None
        self.funcube = None        # FuncubeDecoder (AO-73 telemetry) while it runs
        self.fc_rec = None         # funcube.PassRecording of an AO-73 pass, kept when nothing could be read
        self.space = None          # set by the radio: funcube.SpaceLog, where its readings are kept
        self.fc_frames = 0         # frames (AO-73) or packets (CANVAS) since it started
        self.satpkt = None         # ax25sat.PacketDecoder (CANVAS) while it runs
        self.packets = None        # set by the radio: ax25sat.PacketLog, where its packets are kept
        self.aprs = None           # set by the radio: aprs.AprsTable, the stations and their map
        self._aprs_lines = None
        self.hfdl_status = {}
        self.hfdl_log = []         # newest non-ACARS HFDL messages (squitters, logons, position reports)
        self.rtty_log = []         # newest RTTY lines (DWD weather text): kept so a reloaded page or another screen shows them too
        self.rtty_status = {}
        self.datalink = None       # set by the radio: the ACARS / radiosonde message store
        self.acars_status = {}
        self.sonde_status = {}
        self.vdl2_status = {}
        self.aero = None           # AeroRunner (Inmarsat AERO) while that decoder runs
        self.aero_status = {}
        self.morse = None
        self.morse_text = ""
        self.morse_status = {}
        self.bridge = None         # IqBridge (rtl_tcp server) while the GOES decoder runs
        self.rate_fn = lambda: 2400000   # set by the radio: current receiver sample rate
        self._watch_stop = True
        self.adsb = None           # set by the radio: the ADS-B engine (takes IQ, not audio)
        self.rigctl = None         # set by the radio: the tuning server a trunking decoder drives
        self.netdmr = None         # BrandMeister listener while the "bm" sub-mode is on
        self.meshsdr = None        # set by the radio: the SDR-only MeshCore receiver (takes IQ)
        self.ism = None            # set by the radio: the ISM sensor table (IsmSensors) that rtl_433's output fills
        self.ais_table = None      # set by the radio: the ship table (AisTable) the AIS decoder fills
        self.aisdec = None         # AisDecoder while the AIS decoder runs on this receiver's IQ
        self._ais_t = 0.0
        self.ais_msgs = 0

    # ------------------------------------------------------------------
    def available(self):
        ov = self.settings.get("decoder_paths", {})
        out = []
        for k, d in DECODERS.items():
            path = find_exe(d["exe"], ov) if d["exe"] else "built-in"
            out.append({"id": k, "name": d["name"], "help": d["help"], "path": path or "",
                        "ready": bool(path)})
        return out

    def download_missing(self, done=None):
        """Fetch DSD-FME / multimon-ng / SatDump from GitHub into %APPDATA%\\AndySDR\\decoders."""
        if getattr(self, "_fetching", False):
            self.log("Decoder download already running")
            return
        self._fetching = True

        def run():
            from . import fetchdecoders
            dest = os.path.join(data_dir(), "decoders")
            try:
                for prog in fetchdecoders.PROGRAMS:
                    base = fetchdecoders.PROGRAMS[prog]["exe"]
                    if find_exe(base, self.settings.get("decoder_paths", {})):
                        self.log(f"{prog}: already installed")
                        continue
                    fetchdecoders.fetch(prog, dest, log=self.log)
                fetchdecoders.write_licences(dest)
                self.log("Decoder download finished")
            except Exception as e:  # noqa: BLE001
                self.log(f"Decoder download failed: {e}", "error")
            finally:
                self._fetching = False
                if done:
                    done()
        threading.Thread(target=run, daemon=True).start()

    def log(self, text, kind="decoder"):
        self.emit(kind, {"t": time.strftime("%H:%M:%S"), "text": text, "decoder": self.active, "rx": getattr(self, "tag", "")})
        if kind == "decoder":
            (RECENT_DSD if self.active == "dsd" else RECENT).append(
                time.strftime("%Y-%m-%d %H:%M:%S ") + "[" + str(self.active or "-") + "] " + str(text)[:300])

    # ------------------------------------------------------------------
    def _acars_msg(self, m):
        f = self.freq_fn() if self.freq_fn else 0
        who = m["reg"] + (" " + m["flight"] if m.get("flight") else "")
        self.log(f"{m.get('via') or 'ACARS'} {who} [{m['label']}] {m['text'][:80]}".replace("\n", " "))
        if self.datalink:
            self.datalink.add_acars(m, f)

    def _acars_status(self, st):
        self.acars_status = st
        self.emit("datalink_status", {"acars": st})

    def _vdl2_status(self, st):
        self.vdl2_status = st
        self.emit("datalink_status", {"vdl2": st})

    def _hfdl_status(self, st):
        self.hfdl_status = st
        self.emit("datalink_status", {"hfdl": st})

    def _hfdl_msgs(self, msgs):
        """Messages from the HFDL decoder: ACARS text goes to AIRCRAFT TEXT, everything is logged and sent to the HFDL list."""
        from .hfdl_msg import summary
        for m in msgs:
            a = m.get("acars")
            line = f"HFDL {m['freq']} kHz {m.get('bps', '')} bps: {summary(m)}"
            self.log(line.replace("\n", " "))
            row = {"t": time.strftime("%H:%M:%S"), "freq": int(m["freq"]) * 1000, "bps": m.get("bps"), "snr": m.get("snr"),
                   "dir": m["dir"], "src": m["src"], "dst": m["dst"], "type": m["type"], "text": " | ".join(m["lines"])[:400],
                   "flight": m.get("flight") or ""}
            self.hfdl_log = (self.hfdl_log + [row])[-200:]
            self.emit("hfdl_msg", row)
            if a and self.datalink:
                who = m["src"] if m["dir"] == "down" else m["dst"]
                icao = who[who.find("(") + 1:who.find(")")] if "(" in who else ""
                self.datalink.add_acars(dict(a, via="HFDL", icao=icao), int(m["freq"]) * 1000)

    def _stdc_msg(self, m, freq=None):
        """An Inmarsat-C safety broadcast (EGC): into HISTORY, the decoder log and the event list.  `freq` comes from
        Receiver 4 (the L-band dongle); messages from the main receiver use its own frequency."""
        now = time.time()
        key = (m.get("text") or "")[:200]
        seen = getattr(self, "_stdc_seen", {})
        self._stdc_seen = {k: t for k, t in seen.items() if now - t < 600}
        if key and key in self._stdc_seen:
            return                                       # the same message heard on both receivers: show it once
        self._stdc_seen[key] = now
        self.stdc_history = (getattr(self, "stdc_history", []) + [m])[-200:]
        head = " · ".join(x for x in (m.get("priority"), m.get("service"), m.get("area")) if x) or m.get("kind", "STD-C")
        self.log(f"STD-C {head}: {m['text'][:120]}".replace("\n", " "))
        rec = {"who": m.get("les") or "Inmarsat-C", "to": head, "text": m["text"], "t": time.time(),
               "freq": int(freq if freq is not None else (self.freq_fn() if self.freq_fn else 0)), "sat": m.get("sat") or "",
               "net": m.get("net") or "other", "service": m.get("service") or ""}
        # kept so a screen that connects later (a phone, another PC, a reloaded page) shows the same list as the
        # one that was open all along - until now each screen only had what arrived while it was connected
        self.stdc_recent = (getattr(self, "stdc_recent", []) + [rec])[-1000:]
        self.emit("stdc", rec)

    def _aero_status(self, st):
        self.aero_status = st
        self.emit("datalink_status", {"aero": st})

    def _sonde_rec(self, r):
        f = self.freq_fn() if self.freq_fn else 0
        self.log(f"Sonde {r['id']} {r['lat']:.4f}, {r['lon']:.4f}  {r['alt']:.0f} m  {r['vh']:.0f} m/s")
        if self.datalink:
            self.datalink.add_sonde(r, f)

    def _sonde_status(self, st):
        self.sonde_status = st
        self.emit("datalink_status", {"sonde": st})

    def _rtty_text(self, t):
        """Whole lines go to the decoder log (and the message history); a very long line is broken at 80 characters."""
        self._rtty_line += t
        while "\n" in self._rtty_line or len(self._rtty_line) > 80:
            if "\n" in self._rtty_line:
                line, self._rtty_line = self._rtty_line.split("\n", 1)
            else:
                line, self._rtty_line = self._rtty_line[:80], self._rtty_line[80:]
            if line.strip():
                self.log("RTTY: " + line.strip())
                row = {"t": time.strftime("%H:%M:%S"), "freq": int(self.freq_fn() if self.freq_fn else 0), "line": line.strip()}
                self.rtty_log = (self.rtty_log + [row])[-300:]
                self.emit("rtty", row)

    def _rtty_status(self, st):
        self.rtty_status = st
        self.emit("rtty", {"status": st})

    def _morse_text(self, t):
        self.morse_text = (self.morse_text + t)[-4000:]
        self.emit("morse", {"text": t})
        try:
            from .cwinfo import CwLog
            cw = self.__dict__.get("cwlog")
            if cw is None:
                def home():
                    lat, lon = self.settings.get("adsb_lat"), self.settings.get("adsb_lon")
                    return (float(lat), float(lon)) if lat is not None and lon is not None else None
                cw = self.cwlog = CwLog(home_fn=home)
            f = self.freq_fn() if self.freq_fn else 0
            if f and abs(f - self.__dict__.get("_cw_freq", f)) > 1000:     # another frequency: another sender
                cw.reset()
                if self.morse:
                    self.morse.reset_fist()
            self._cw_freq = f
            fist = self.morse.fist if self.morse else None
            for st in cw.feed(t, fist, f):
                self.emit("morse", {"station": st})
        except Exception:                                  # noqa: BLE001
            log.exception("Morse station details")

    def _morse_status(self, st):
        self.morse_status = st
        self.emit("morse", {"status": st})

    def _ft8_msg(self, m):
        m.setdefault("ts", round(time.time()))
        cb = self.__dict__.get("on_ft8_heard")
        if cb:
            try:
                cb()
            except Exception:                              # noqa: BLE001
                pass
        try:
            from . import hamloc
            grids = self.__dict__.setdefault("_ft8_grids", {})
            if m.get("call") and m.get("grid"):
                grids[m["call"]] = m["grid"]                       # remembered: later replies carry no grid
                if len(grids) > 5000:
                    grids.pop(next(iter(grids)))
            lat, lon = self.settings.get("adsb_lat"), self.settings.get("adsb_lon")
            home = (float(lat), float(lon)) if lat is not None and lon is not None else None
            m.update(hamloc.place(m.get("call"), m.get("grid") or grids.get(m.get("call"), ""), home))
        except Exception:      # noqa: BLE001  - a location is a nicety, never a reason to lose the message
            pass
        pl = self.__dict__.get("proplog")
        if pl is not None:
            try:
                pl.add(m)
                pl.save()                                          # at most once a minute
                sl = self.__dict__.get("stationlog")
                if sl is not None:
                    sl.add(m)
            except Exception:                                      # noqa: BLE001
                log.exception("propagation log")
        self.ft8_history = (self.ft8_history + [m])[-300:]
        self.emit("ft8", m)

    def _wefax_event(self, kind, value):
        if kind == "image":
            self._publish_image(value)
        elif kind == "junk":
            # three pictures in a row that were not charts: the signal is not fax (static, RTTY ...). The engine decides
            # what to do - it stops a decoder that Auto-identify started, and leaves a scheduled capture listening.
            if self.junk_hook:
                self.junk_hook("wefax")
        else:
            self.log(value)

    def _publish_image(self, rel):
        """Announce a new picture - unless it is blank, in which case it is deleted and nothing is shown."""
        full = os.path.join(self.images_dir, rel)
        if imgcheck.discard_if_blank(full):
            self.log(f"Skipped a blank picture ({os.path.basename(rel)}) – nothing was decoded")
            return
        self.emit("image", {"file": rel})

    def _img_event(self, k, v):
        if k == "image":
            self._publish_image(v)
        else:
            self.log(v)

    def _note_capture(self, kind):
        """Log satellite / station name + frequency for the pictures this decoder is about to make."""
        try:
            job = self.job_fn() if self.job_fn else None
            capturemeta.note(kind, self.freq_fn() if self.freq_fn else 0, (job or {}).get("name", ""),
                             (job or {}).get("mode", ""))
        except Exception:
            swallowed(log, "decoders:429")

    # AO-73 telemetry
    def _fc_frame(self, frame, fixed, t, snr):
        d = self.space.add(frame, fixed, t, self.tag, snr) if self.space is not None else None
        if d is None:
            return
        self.fc_frames += 1
        n = d["now"]
        if self.fc_frames == 1 or d.get("new_message"):
            self.log(f"AO-73 ({'in the Earth' + chr(39) + 's shadow' if n['eclipse'] else 'in sunlight'}): battery {n['battery_v']:.2f} V, solar {n['solar_ma']} mA, "
                     f"panels {min(n['panel_c'].values()):.0f} to {max(n['panel_c'].values()):.0f} °C" + (f" – message: {d['message']['text'][:120]}" if d.get("new_message") else ""))

    def _fc_status(self, st):
        if self.space is not None:
            job = (self.job_fn() if self.job_fn else None) or {}
            self.space.set_live(on=True, freq=self.freq_fn() if self.freq_fn else 0, name=job.get("name") or "", rx=self.tag, t=time.time(), **st)

    # CANVAS packets
    def _pk_frame(self, packet, fixed, t, snr):
        d = self.packets.add(packet, fixed, t, self.tag, snr) if self.packets is not None else None
        if d is None:
            return
        self.fc_frames += 1
        if self.fc_frames <= 3:
            self.log(f"Satellite packet from {d['from']}: {d['size']} bytes" + (f", type {d['type']}" if d["type"] is not None else "") + (f" \u2013 {d['text'][:100]}" if d["text"] else ""))

    def _pk_status(self, st):
        if self.packets is not None:
            job = (self.job_fn() if self.job_fn else None) or {}
            self.packets.set_live(on=True, freq=self.freq_fn() if self.freq_fn else 0, name=job.get("name") or "", rx=self.tag, t=time.time(), **st)

    def adopt_sstv(self, dec):
        """Take over an SSTV decoder that already found a VIS header (auto-detect)."""
        self.stop()
        self.active, self.sub = "sstv", "auto"
        self._note_capture("sstv")
        dec.on_event = self._img_event
        dec.promote()
        self.sstv = dec
        self.status = "on"

    def start(self, dec_id, sub="auto"):
        self.stop()
        if not dec_id:
            return True
        ov = self.settings.get("decoder_paths", {})
        self.active, self.sub = dec_id, sub
        if dec_id in ("wefax", "sstv", "lrpt", "goes", "metop"):
            self._note_capture(dec_id)
        try:
            if dec_id == "wefax":
                self.wefax = WefaxDecoder(self.images_dir, on_event=self._wefax_event)
                self.log("WEFAX decoder running – waiting for start tone (free-running meanwhile)")
            elif dec_id == "sstv":
                self.sstv = SstvDecoder(self.images_dir, on_event=self._img_event)
                self.log("SSTV decoder running – waiting for a picture (VIS header)")
            elif dec_id == "dsd":
                exe = find_exe("dsd-fme", ov)
                if not exe:
                    raise FileNotFoundError("dsd-fme.exe not found – see Help > Decoders")
                _ensure_pulse(exe, self.log)
                self.dsd_exe = exe
                self.dsd_cond = DiscConditioner()
                self.dsd_ring = deque(maxlen=100)
                self.dsd_gen = getattr(self, "dsd_gen", 0) + 1
                self.dsd_try = 0
                self.dsd_restarts = 0
                first = None
                if sub == "auto":
                    idx = self._dsd_recall()
                    if idx is not None:                 # this frequency has locked before: start with that frame type
                        self.dsd_try = idx
                        first = self.DSD_CYCLE[idx]
                        self.log("DSD-FME: this frequency locked on " + " ".join(first) + " before - trying that first")
                if sub in DSD_TRUNK and getattr(self, "rigctl", None) is not None:
                    ok, why = self.rigctl.start()       # must be listening before DSD-FME tries to connect
                    if not ok:
                        self.log("Trunking: " + why + " - calls will be decoded but not followed")
                    else:
                        self.log(TRUNK_NAMES.get(sub, "Trunked") + ": following calls from the control channel. "
                                 "Leave the radio on the control channel; AndySDR retunes itself for each call.")
                self._launch_dsd(sub, first)
                if sub == "bm" and (self.settings.get("bm_listener_enabled", False) or self.settings.get("hotspot_modem_port")):
                    from .netdmr import NetDmr
                    self.netdmr = NetDmr(self.settings, self.tcp.send, self._bm_status)
                    self.netdmr.start()
                    self.log("BrandMeister: listening over the internet (receive only). The radio's own audio is not "
                             "used while this is on.")
                if sub == "auto":
                    threading.Thread(target=self._dsd_cycle, args=(self.dsd_gen,), name="dsd-cycle", daemon=True).start()
            elif dec_id in ("pager", "data"):
                exe = find_exe("multimon-ng", ov)
                if not exe:
                    raise FileNotFoundError("multimon-ng.exe not found – see Help > Decoders")
                if dec_id == "pager":
                    modes = ["POCSAG512", "POCSAG1200", "POCSAG2400", "FLEX"]
                else:
                    modes = ["AFSK1200", "DTMF", "ZVEI1", "EEA", "EAS", "MORSE_CW"]
                args = [exe, "-t", "raw", "-f", "alpha", "--timestamp"]
                for m in modes:
                    args += ["-a", m]
                args.append("-")
                self.proc = _popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT)
                out_cb = self._pager_line if dec_id == "pager" else self._data_line
                self._aprs_lines = None
                _Reader(self.proc.stdout, out_cb,
                        lambda l: not l.startswith(("multimon-ng", "Enabled", "Available", "(C)"))).start()
                self._start_feeder()
                self.log("multimon-ng started: " + ", ".join(modes))
            elif dec_id == "lrpt":
                exe = find_exe("satdump", ov)
                ts = time.strftime("%Y%m%d_%H%M%S")
                suffix = f"_{self.tag}" if self.tag else ""
                self.rec_path = os.path.join(data_dir(), "recordings", f"lrpt_{ts}_240k{suffix}.wav")
                n = 1
                while os.path.exists(self.rec_path):               # the other receiver got there first in the same second
                    self.rec_path = os.path.join(data_dir(), "recordings", f"lrpt_{ts}_240k{suffix}_{n}.wav")
                    n += 1
                self.rec = wave.open(self.rec_path, "wb")
                self.rec.setnchannels(2)
                self.rec.setsampwidth(2)
                self.rec.setframerate(240000)
                self.log("Recording Meteor LRPT pass (240 kS/s IQ). Press the decoder OFF "
                         "when the pass ends to make the pictures." +
                         ("" if exe else " SatDump not found – recording only."))
            elif dec_id == "acars":
                self.acars = AcarsDecoder(on_message=self._acars_msg, on_status=self._acars_status)
                self.log("ACARS decoder running (AM) - messages appear in the AIRCRAFT TEXT tab")
            elif dec_id == "vdl2":
                self.vdl2 = Vdl2Decoder(on_message=self._acars_msg, on_status=self._vdl2_status)
                self.log("VDL2 decoder running (D8PSK 10.5 kbaud) - ACARS messages appear in the AIRCRAFT TEXT tab")
            elif dec_id == "hfdl":
                self.hfdl = HfdlBand(on_message=self._hfdl_msgs, on_status=self._hfdl_status)
                self.hfdl_log = []
                self.log("HFDL decoder running (HF aircraft data link, USB) - ACARS text appears in the AIRCRAFT TEXT tab")
            elif dec_id == "sonde":
                self.sonde = RadiosondeDecoder(on_sonde=self._sonde_rec, on_status=self._sonde_status)
                self.log("Radiosonde decoder running (RS41, narrow FM) - balloons appear in the SONDES tab")
            elif dec_id == "morse":
                self.morse = MorseDecoder(on_text=self._morse_text, on_status=self._morse_status)
                self.log("Morse decoder running – the text appears on the ticker tape in the MORSE box")
            elif dec_id == "ft8":
                exe = find_exe("decode_ft8", ov)
                if not exe:
                    raise FileNotFoundError("decode_ft8.exe not found – see Help > Decoders")
                proto = sub if sub in ("ft8", "ft4") else (self.freq_fn and (match_freq(self.freq_fn(), "USB") or ("ft8",))[0]) or "ft8"
                self.sub = proto
                self.ft8 = Ft8Decoder(exe, proto, on_message=self._ft8_msg, on_log=self.log, dial=self.dial_fn)
                self.log(f"{proto.upper()} decoder running – decoding at the end of each {self.ft8.slot_len:g} s UTC slot. "
                         "Keep the PC clock accurate (Windows: Settings > Time > Sync now).")
            elif dec_id == "funcube":
                from .funcube import FuncubeDecoder, PassRecording
                self.fc_frames = 0
                self.fc_rec = PassRecording(os.path.join(data_dir(), "recordings")) if self.pass_key else None
                self.funcube = FuncubeDecoder(self._fc_frame, self._fc_status)
                self._fc_status(self.funcube.status())
                self.log("AO-73 telemetry decoder running – a frame every 5 seconds while the satellite is heard. The readings are in the SPACE DATA tab.")
            elif dec_id == "satpkt":
                from .ax25sat import PacketDecoder
                self.fc_frames = 0
                self.satpkt = PacketDecoder(self._pk_frame, self._pk_status)
                self._pk_status(self.satpkt.status())
                self.log("CANVAS packet decoder running \u2013 it hears something only while the satellite is up and sending. The packets are in the SPACE DATA tab.")
            elif dec_id == "rtty":
                from .rtty import RttyDecoder
                self._rtty_line = ""
                self.rtty = RttyDecoder(on_text=self._rtty_text, on_status=self._rtty_status)
                self.log("RTTY decoder running (50 baud, 450 Hz shift – DWD weather). Text appears here line by line.")
            elif dec_id == "wspr":
                from .wspr import WsprDecoder
                exe = find_exe("wspr_decode", ov)
                if not exe:
                    raise FileNotFoundError("wspr_decode.exe not found – see Help > Decoders")
                self.wspr = WsprDecoder(exe, os.path.join(data_dir(), "wspr"), on_spot=self._ft8_msg, on_log=self.log,
                                        dial=self.dial_fn)
                self.log("WSPR decoder running – each 2-minute slot is decoded just before the next even UTC minute. "
                         "Keep the PC clock accurate (Windows: Settings > Time > Sync now).")
            elif dec_id in ("goes", "metop"):
                pipe, mhz, label = (("goes_hrit", 1694.1, "GOES HRIT") if dec_id == "goes" else ("metop_ahrpt", 1701.3, "Metop AHRPT"))
                exe = find_exe("satdump", ov)
                if not exe:
                    raise FileNotFoundError("satdump.exe not found – see Help > Decoders")
                self.bridge = IqBridge(out_rate=None)
                port = self.bridge.start()
                out = os.path.join(self.images_dir, dec_id + "_" + time.strftime("%Y%m%d_%H%M%S"))
                fs = int(self.rate_fn())
                self.bridge.out_rate = fs
                if dec_id == "metop" and fs < 5000000:
                    self.log("Metop AHRPT is about 4.5 MHz wide: choose 6 or 10 MS/s under Sample rate (Settings › Receivers) – "
                             f"the current {fs / 1e6:g} MS/s is too narrow to decode it.", "warn")
                args = [exe, "live", pipe, out, "--source", "rtltcp", "--ip_address", "127.0.0.1",
                        "--port", str(port), "--samplerate", str(fs), "--frequency", f"{mhz}e6", "--gain", "30"]
                self.proc = _popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
                _Reader(self.proc.stdout, self.log, lambda l: "(D)" not in l).start()
                self._watch_images(out)
                self.log(f"SatDump ({label}) started on {mhz} MHz – images appear in Weather images as they complete")
            elif dec_id == "aero":
                exe = find_exe("satdump", ov)
                if not exe:
                    raise FileNotFoundError("satdump.exe not found – see Help > Decoders")
                aero_mod.purge_old(self.images_dir)
                out = os.path.join(self.images_dir, "aero_" + time.strftime("%Y%m%d_%H%M%S"))
                self.aero = aero_mod.AeroRunner(exe, out, sub if sub in aero_mod.MODES else "auto", on_message=self._acars_msg,
                                                on_status=self._aero_status, on_log=self.log, popen=_popen,
                                                on_stdc=self._stdc_msg)
                self.aero.start()
                self.log("AERO decoder running – tune a narrow carrier at 1545-1547 MHz (click it on the waterfall) and watch "
                         "LOCK in the AIRCRAFT TEXT tab. Needs an L-band antenna with an LNA; on an RSP2 use Antenna B with bias-T.")
            elif dec_id == "ism":
                exe = find_exe("rtl_433", ov)
                if not exe:
                    raise FileNotFoundError("rtl_433.exe not found – press Download missing decoders in Settings › Decoders")
                if self.ism is None:
                    raise RuntimeError("ISM sensor table not available")
                f = int(self.freq_fn() if self.freq_fn else 433920000) or 433920000
                self.bridge = IqBridge(out_rate=ISM_RATE, agc_target=ISM_AGC)
                port = self.bridge.start()
                args = [exe, "-d", f"rtl_tcp:127.0.0.1:{port}", "-s", str(ISM_RATE), "-f", f"{f / 1e6:.6g}M",
                        "-F", "json", "-M", "level", "-C", "si"]
                self.proc = _popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
                self._ism_note = 0
                threading.Thread(target=self._ism_read, args=(self.proc,), name="ism-reader", daemon=True).start()
                self.ism.set_status(True, f, "")
                self.log(f"rtl_433 started on {f / 1e6:.4f} MHz – sensors appear in the SENSORS tab as they transmit "
                         "(many send only every 30-60 seconds, so give it a few minutes)")
            elif dec_id == "ais":
                if self.ais_table is None:
                    raise RuntimeError("AIS ship table not available")
                self.aisdec = None                       # built with the first block (it needs the sample rate)
                self.ais_msgs = 0
                self._ais_t = 0.0
                self.log("AIS decoder running on 161.975 + 162.025 MHz - ships appear in the AIS SHIPS tab. Ships transmit every few "
                         "seconds to a few minutes, so give it a minute or two; the signal travels in a straight line.")
            elif dec_id == "meshsdr":
                if self.meshsdr is None:
                    raise RuntimeError("MeshCore SDR receiver not available")
                self.meshsdr.start()
                self.log("MeshCore SDR receiver running – nodes and messages appear in the MESHCORE tab (receive only).")
            elif dec_id == "adsb":
                if self.adsb is None:
                    raise RuntimeError("ADS-B engine not available")
                self.adsb.start()
                self.log("ADS-B decoder running on 1090 MHz – needs a receiver running at 2 MS/s or more. "
                         "Aircraft appear in the ADS-B tab.")
            elif dec_id == "tetra":
                exe = find_exe("tetra-rx", ov)
                if exe:
                    self.tetra_demod = TetraDemod(48000.0)
                    self.tetra_state = {"t0": time.time(), "synced": False, "last": {}, "recent": {}}
                    self.proc = _popen([exe, "-i", "-a", "-"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.STDOUT)
                    _Reader(self.proc.stdout, self._tetra_line, self._tetra_keep).start()
                    self._start_feeder()
                    self.log("TETRA decoder started – tune to the centre of a 25 kHz TETRA carrier (DIG25 mode). "
                             "Encrypted networks (UK Airwave) show signalling only, not speech.")
                else:
                    self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    port = int(self.settings.get("tetra_udp_port", 42000))
                    self.log("tetra-rx not found (Help > Decoders). Streaming 48 kHz complex float32 IQ to "
                             f"UDP 127.0.0.1:{port} for an external TETRA decoder instead.")
            elif dec_id == "tetrapol":
                exe = find_exe("tetrapol_dump", ov)
                if exe:
                    f = self.freq_fn() if self.freq_fn else 0
                    band = "VHF" if 0 < f < 200e6 else "UHF"
                    self.tetrapol_demod = TetrapolDemod(48000.0)
                    self.tetrapol_state = {"t0": time.time(), "cur": None, "kv": {}, "said": {}, "count": {}}
                    self.proc = _popen([exe, "-i", "-", "-b", band, "-t", "CCH", "-d", "DOWN"], stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                    _Reader(self.proc.stdout, self._tetrapol_line).start()
                    self._start_feeder()
                    self.log(f"TETRAPOL decoder started ({band} band) - tune to the centre of a 12.5 kHz TETRAPOL control channel "
                             "(DIG mode). There is no free speech decoder: you get cell, call and message signalling.")
                else:
                    raise FileNotFoundError("tetrapol_dump not found – see Help > Decoders")
            self.status = "on"
            return True
        except Exception as e:
            self.log(f"Could not start decoder: {e}", "error")
            self.active = None
            self.status = "error"
            return False

    def _ism_read(self, proc):
        """rtl_433's output: a JSON line per sensor message; everything else is its own chatter (shown briefly, then only problems)."""
        try:
            for raw in iter(proc.stdout.readline, b""):
                line = ANSI.sub("", raw.decode("utf-8", "replace")).strip()
                if not line or self.ism is None:
                    continue
                if self.ism.feed_line(line) is None and not line.startswith("{"):
                    self._ism_note += 1
                    if self._ism_note <= 12 or re.search(r"error|fail|unable|cannot|can't|warning|lost|timeout", line, re.I):
                        self.log("rtl_433: " + line[:200])
        except (OSError, ValueError):
            pass
        if self.proc is proc and self.active == "ism":           # it stopped by itself: tell the person, not just the log
            self.log("rtl_433 stopped by itself – see the lines above; press Start again after fixing the cause", "warn")
            if self.ism:
                self.ism.set_status(False, 0, "rtl_433 stopped by itself")

    APRS_RX = {"": "RSP2", "rx2": "Dipole", "rx3": "Discone"}

    def _data_line(self, line):
        """Packet radio, tones and alerts: into the log, and APRS packets into the APRS tab as well."""
        self.log(line)
        if self.aprs is None:
            return
        try:
            if self._aprs_lines is None:
                from .aprs import MultimonLines
                self._aprs_lines = MultimonLines(lambda f: self.aprs.add(f, self.APRS_RX.get(getattr(self, "tag", "") or "", "RSP2")))
            self._aprs_lines.line(str(line))
        except Exception:                                # noqa: BLE001 - an odd packet must not stop the decoder
            swallowed(log, "decoders:aprs")

    def _pager_line(self, line):
        self.log(line)
        if self.on_pager:
            try:
                self.on_pager(line)
            except Exception as e:  # noqa: BLE001 - never let the message list stop the decoder
                log.exception("pager: %s", e)

    _TETRA_NOISE = ("BURST", "found SYNC", "####", "CRC COMP", "### AFC", "TMV-UNITDATA", "TMB-SAP", "SB1 ", "EOF")

    def _tetra_keep(self, line):
        st = self.tetra_state
        if line.startswith("TMB-SAP SYNC"):
            m = re.search(r"CC \d+\(0x([0-9a-fA-F]+)\).*?FN\s*\d+\(\s*(\d+)\).*?MCC \d+\((\d+)\) MNC \d+\((\d+)\)", line)
            if m:
                cc, fn, mcc, mnc = int(m.group(1), 16), int(m.group(2)), int(m.group(3)), int(m.group(4))
                st["last_sync"] = time.time()
                info = {"mcc": mcc, "mnc": mnc, "cc": cc}
                if info != st.get("last"):
                    st["last"] = info
                    st["synced"] = True
                    self.log(f"TETRA network found: MCC {mcc}  MNC {mnc}  colour code {cc}  (frame {fn})")
                elif not st.get("synced"):
                    st["synced"] = True
            return False
        if line.startswith(self._TETRA_NOISE):
            return False
        if not self.settings.get("tetra_verbose"):
            self._tetra_summary(line)
            return False
        # identical lines repeat every frame: show each once per 5 s
        now = time.time()
        rec = st.setdefault("recent", {})
        if now - rec.get(line, 0) < 5:
            return False
        rec[line] = now
        if len(rec) > 400:
            for k in [k for k, t in rec.items() if now - t > 5]:
                rec.pop(k, None)
        return True

    def _tetra_say(self, key, text, hold=60.0):
        """log a summary line, at most once per `hold` seconds for the same key/text"""
        rec = self.tetra_state.setdefault("said", {})
        now = time.time()
        if rec.get((key, text), 0) + hold > now:
            return
        rec[(key, text)] = now
        self.log(text)

    def _tetra_summary(self, line):
        """boil tetra-rx's very chatty decode down to the things worth reading"""
        m = re.match(r"BNCH SYSINFO \(DL (\d+) Hz, UL (\d+) Hz\).*LA:(\d+)", line)
        if m:
            dl, ul, la = int(m.group(1)) / 1e6, int(m.group(2)) / 1e6, m.group(3)
            self._tetra_say("cell", f"TETRA cell: downlink {dl:.4f} MHz, uplink {ul:.4f} MHz, location area {la}", 120)
            return
        m = re.match(r"\s*Air encryption: (\d)", line)
        if m:
            on = m.group(1) == "1"
            self._tetra_say("enc", "TETRA air-interface encryption: " + ("ON - voice and data are encrypted"
                            if on else "OFF - calls and messages are in the clear"), 120)
            return
        m = re.search(r"Addr=SSI \+ Usage Marker\((\d+)/U(\d+)\) ChanAlloc=\w+ \(TN(\d)/([\w +]+)/(\d+)Hz\)", line)
        if m:
            self._tetra_say("alloc" + m.group(1), f"TETRA channel allocation: radio {m.group(1)} -> timeslot {m.group(3)} "
                            f"on {int(m.group(5)) / 1e6:.4f} MHz ({m.group(4).strip().lower()}, usage marker {m.group(2)})", 10)
            return
        m = re.search(r"CallingSSI:(\d+)", line)
        if m:
            self._tetra_say("call" + m.group(1), f"TETRA call set-up from radio {m.group(1)}", 10)
            return
        m = re.search(r"NCI:\[cell_id:(\d+).*?carrier:\d+ (\d+)Hz LA:(\d+)", line)
        if m:
            self._tetra_say("nb" + m.group(1), f"TETRA neighbour cell {m.group(1)}: {int(m.group(2)) / 1e6:.4f} MHz, "
                            f"location area {m.group(3)}", 300)
            return
        if re.search(r"\bSDS\b|SDS-TL|TEXT|Short data", line):
            self._tetra_say("sds", "TETRA message: " + line.strip()[:200], 5)

    def _tetra_line(self, line):
        self.log(line)

    TETRA_FLIP_S = 6.0      # no sync for this long -> try the opposite symbol polarity

    def _tetra_watch(self):
        st = self.tetra_state
        now = time.time()
        if st.get("synced") and self.tetra_demod.invert and not st.get("inv_logged"):
            st["inv_logged"] = True
            self.log("TETRA: spectrum is mirrored (I/Q swapped) - polarity corrected automatically.")
        if not st.get("synced") and now - st.get("flip_t", st.get("t0", now)) > self.TETRA_FLIP_S:
            st["flip_t"] = now
            self.tetra_demod.invert = not self.tetra_demod.invert
        if st.get("synced") and now - st.get("last_sync", now) > 20 and not st.get("lost"):
            st["lost"] = True
            self.log("TETRA sync lost – signal gone or too weak.")
        elif st.get("synced") and now - st.get("last_sync", 0) <= 20:
            st["lost"] = False
        if not st.get("synced") and now - st.get("hint", st.get("t0", now)) > 20:
            st["hint"] = now
            q = int(100 * self.tetra_demod.locked_metric)
            self.log(f"TETRA: no sync yet (symbol quality {q}%, frequency error {self.tetra_demod.freq:+.0f} Hz). "
                     "Check you are on the exact carrier centre in DIG25 mode, the gain, and that the network is "
                     "a TETRA downlink.")

    # ---- TETRAPOL (Tetrapol-kit prints each decoded message as a "CODOP=0x90 (D_SYSTEM_INFO)" line followed by
    # indented KEY=value lines; those are gathered per message and boiled down to what is worth reading)
    _TP_CALLS = ("D_CALL_SETUP", "U_CALL_SETUP", "D_CALL_START", "D_CALL_CONNECT", "D_CHANNEL_INIT", "D_GROUP_ACTIVATION",
                 "D_CONNECT_DCH", "U_CALL_ANSWER", "D_CALL_ALERT", "D_RELEASE")
    _TP_DATA = ("D_DATA_MSG_DOWN", "U_DATA_MSG_UP", "D_EXPLICIT_SHORT_DATA", "D_FUNCTIONAL_SHORT_DATA")

    def _tetrapol_say(self, key, text, hold=30.0):
        st = self.tetrapol_state
        said = st.setdefault("said", {})
        now = time.time()
        if now - said.get(key, 0) >= hold:
            said[key] = now
            self.log(text)

    def _tetrapol_flush(self):
        st = self.tetrapol_state
        cur, kv = st.get("cur"), st.get("kv") or {}
        st["cur"], st["kv"] = None, {}
        if not cur:
            return
        cnt = st.setdefault("count", {})
        cnt[cur] = cnt.get(cur, 0) + 1
        if cur == "D_SYSTEM_INFO":
            self._tetrapol_say("cell", "TETRAPOL cell: country code %s, network %s, location area %s, cell %s, uplink scrambling %s" % (
                kv.get("COUNTRY_CODE", "?"), kv.get("NETWORK", "?"), kv.get("LOC_ID", "?"), kv.get("CELL_ID", "?"),
                kv.get("U_CH_SCRAMBLING", "?")), 120)
        elif cur == "D_NEIGHBOURING_CELL":
            n = kv.get("CCR_CONFIG")
            if n and n != "0":
                self._tetrapol_say("nb", f"TETRAPOL neighbour cells listed: {n}", 120)
        elif cur in self._TP_CALLS:
            extra = " ".join(f"{k}={v}" for k, v in kv.items() if k in ("ORIGIN", "ID", "KEY_TYPE", "KEY_INDEX"))
            self._tetrapol_say(cur, f"TETRAPOL call signalling {cur}" + (f" ({extra})" if extra else ""), 5)
        elif cur in self._TP_DATA:
            d = kv.get("data") or kv.get("DATA") or ""
            self._tetrapol_say(cur, f"TETRAPOL message {cur}" + (f": {d[:120]}" if d else ""), 3)
        else:
            self._tetrapol_say("o" + cur, f"TETRAPOL {cur}", 60)

    def _tetrapol_line(self, line):
        st = self.tetrapol_state
        if self.settings.get("tetrapol_verbose"):
            self.log("TETRAPOL: " + line[:200])
            return
        m = re.match(r"CODOP=0x[0-9a-fA-F]+ \((\w+)\)", line)
        if m:
            self._tetrapol_flush()
            st["cur"] = m.group(1)
            st["cur_t"] = time.time()
            return
        if st.get("cur") and "=" in line and len(st["kv"]) < 60:
            k, _, v = line.partition("=")
            k = k.strip().split(" ")[-1]
            st["kv"][k] = v.strip()

    def _tetrapol_watch(self):
        st = self.tetrapol_state
        dm = self.tetrapol_demod
        now = time.time()
        if st.get("cur") and now - st.get("cur_t", now) > 2:
            self._tetrapol_flush()
        if dm.synced and not st.get("synced"):
            st["synced"] = True
            st["last_sync"] = now
            self.log("TETRAPOL: frame sync found" + (" (spectrum is mirrored - polarity corrected automatically)" if dm.invert else ""))
        elif dm.synced:
            st["last_sync"] = now
        if st.get("synced") and not dm.synced and now - st.get("last_sync", now) > 20 and not st.get("lost"):
            st["lost"] = True
            self.log("TETRAPOL sync lost - signal gone or too weak.")
        elif dm.synced:
            st["lost"] = False
        if not st.get("synced") and now - st.get("hint", st.get("t0", now)) > 20:
            st["hint"] = now
            self.log(f"TETRAPOL: no frame sync yet (frequency error {dm.freq:+.0f} Hz). Check you are on the exact centre of a "
                     "12.5 kHz TETRAPOL control channel in DIG mode and that the gain is right. TETRAPOL is not used in the UK.")

    # Frame types tried in turn while the signal is unknown ("Auto"): -ft covers DMR + P25 (phase 1 and 2) + YSF,
    # the others cover NXDN 12.5 / 6.25 kHz and the legacy detector (dPMR, ProVoice, D-STAR ...).
    DSD_CYCLE = [["-ft"], ["-fn"], ["-fi"], ["-fa"]]
    DSD_TRY_S = 3.5

    def _launch_dsd(self, sub, args=None):
        """(Re)start DSD-FME and its audio feed; audio from the last few seconds is handed over so nothing is lost."""
        old_proc = self.proc
        if self.tcp is None:
            self.tcp = TcpAudioServer(7355)
            self.tcp.start()
        elif old_proc:                               # keep the listening socket, drop the old decoder's connection
            for c in list(self.tcp.clients):
                try:
                    c.close()
                except OSError:
                    pass
            self.tcp.clients = []
            try:
                old_proc.terminate()
                old_proc.wait(timeout=2)
            except Exception:
                swallowed(log, "decoders:861")
        self.tcp.backlog = list(self.dsd_ring)
        flags = args if args is not None else DSD_MODES.get(sub, ["-ft"])
        if args is None and sub in DSD_TRUNK:
            flags = self._trunk_flags(sub)
        argv = [self.dsd_exe, "-i", f"tcp:127.0.0.1:{self.tcp.port}"] + flags
        if self.settings.get("dsd_audio_via_andysdr", True):
            # the decoded voice comes back to AndySDR (VOLUME knob, remote listeners, mute) instead of the sound card
            if self.dsd_audio is None:
                from .dsdaudio import DsdAudio
                self.dsd_audio = DsdAudio()
            self.dsd_audio.clear()
            argv += ["-o", f"udp:127.0.0.1:{self.dsd_audio.start()}"]
        if self.settings.get("timemachine_digital", True) and not (args is None and sub in DSD_TRUNK):
            tmdir = os.path.join(data_dir(), "timemachine", "digital")   # Time machine: one file per digital call
            os.makedirs(tmdir, exist_ok=True)
            argv += ["-7", tmdir, "-P"]
        extra = self.settings.get("dsd_extra_args", "")
        if extra:
            argv += extra.split()
        self.dsd_t0 = time.time()
        self.dsd_sync_t = 0.0
        self.dsd_lock_t = 0.0
        self.dsd_keep_t = 0.0
        self.dsd_saved = False
        self.dsd_flags = list(flags)
        self.dsd_good = deque(maxlen=400)
        self.dsd_bad = deque(maxlen=400)                 # frames DSD-FME marked CRC / FEC ERR (see _dsd_clean)
        self.proc = _popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        _Reader(self.proc.stdout, self.log, self._dsd_filter).start()
        self.log("DSD-FME started: " + " ".join(os.path.basename(a) for a in argv))

    def _trunk_flags(self, sub):
        """DSD-FME's arguments for following a trunked system: the modulation, -T, and where to ask for a retune."""
        flags = list(DSD_TRUNK.get(sub, ["-fs"])) + ["-T"]
        rig = getattr(self, "rigctl", None)
        if rig is not None:
            flags += ["-U", str(rig.port)]
        chans = self.trunk_file("trunk_channels.csv")
        if chans:
            flags += ["-C", chans]
        else:
            self.log("Trunking: no channel map yet. Most DMR systems need one - Decoders > Trunking to add it. "
                     "The control channel will still be decoded meanwhile.")
        groups = self.trunk_file("trunk_groups.csv")
        if groups:
            flags += ["-G", groups]
        return flags

    def _bm_status(self, st):
        """Connection changes from the BrandMeister listener: shown in the decoder log, and to the screens."""
        net = st.get("net") or "BrandMeister"
        msg = {"connecting": f"{net}: connecting ...", "connected": f"{net}: connected - waiting for calls on "
               "your static talkgroups", "off": f"{net}: disconnected"}.get(st["state"], "")
        if st.get("error"):
            msg = f"{net}: " + st["error"]
        if msg and msg != getattr(self, "_bm_last", ""):
            self._bm_last = msg
            self.log(msg)
        try:
            self.emit("bm_status", st)
        except Exception:     # noqa: BLE001
            swallowed(log, "decoders:bm_status")

    def trunk_file(self, name):
        """The path of a trunking list, if it exists and has more than its heading line in it."""
        try:
            p = os.path.join(data_dir(), name)
            with open(p, encoding="utf-8", errors="replace") as fh:
                rows = [ln for ln in fh.read().splitlines() if ln.strip()]
            return p if len(rows) > 1 else None
        except OSError:
            return None

    DSD_MEMORY_MAX = 300

    def _dsd_key(self):
        f = self.freq_fn() if self.freq_fn else 0
        return str(int(round(f / 1000.0))) if f else ""

    DSD_GATE_HOLD_S = 1.5       # keep feeding the decoder this long after the squelch closes (call endings, brief fades)

    DSD_FLOOR_MARGIN_DB = 5.0   # a signal this far above the channel's own noise floor reaches the decoder, squelch or not
    DSD_FLOOR_RISE = 0.0003     # the floor follows a rising level this slowly (a held carrier is not mistaken for noise)

    def _dsd_above_floor(self, out):
        """True when the channel is clearly above its noise floor. The gate used the squelch alone, so a call you could
        see on the waterfall but just under a high squelch (-52 dB on the discone, 13 Dec) reached the decoder only in the
        moments it peaked over it - "it only decodes every now and again"."""
        try:
            lv = float(out.get("level_db"))
        except (TypeError, ValueError):
            return False
        if not np.isfinite(lv):
            return False
        f = getattr(self, "dsd_floor", None)
        if f is None or lv < f:
            f = lv                                       # noise between bursts pulls it straight down
        else:
            f += (lv - f) * self.DSD_FLOOR_RISE
        self.dsd_floor = f
        return lv > f + self.DSD_FLOOR_MARGIN_DB

    def _dsd_gate_pass(self, squelch_open, now):
        """Optional (setting dsd_gate): False when the squelch has been closed for a while, i.e. there is only noise."""
        if not self.settings.get("dsd_gate", False):
            return True
        if squelch_open:
            self.dsd_open_t = now
            return True
        return now - getattr(self, "dsd_open_t", 0.0) < self.DSD_GATE_HOLD_S

    # Measured on 167.925 MHz, 12 Dec (RSP2, same signal): the right frame type (DMR) gave 82 clean frames and 5 failed
    # in one burst of traffic; NXDN tried on it gave 26 clean and 14 failed in 36 s - a trickle, a third of it bad.
    DSD_LOCK_FRAMES = 20        # this many clean frames ...
    DSD_LOCK_WINDOW_S = 10.0    # ... within this time (and DSD_KEEP_CLEAN of all frames) make a lock worth remembering
    DSD_STAY_FRAMES = 12        # ... and this many (DSD_STAY_CLEAN of all frames) earn the stay between calls
    DSD_HOLD_FRAMES = 3         # ... and this many within DSD_HOLD_WINDOW_S are a real lock (a single stray "sync" on noise is not)
    DSD_HOLD_WINDOW_S = 6.0
    DSD_STAY_S = 120.0          # after a real lock Auto stays on that frame type this long without hearing it again

    # A real lock is nearly all clean frames (167.925 MHz DMR, 12 Dec: 1 error line in 711).  The wrong frame type on a
    # real signal still "syncs" now and then - NXDN's sync word is short - but most of its frames fail their checks
    # (same signal, NXDN tried on DMR: 23-40 % error lines).  Counting clean frames alone let such a false lock be held,
    # then REMEMBERED for the frequency, so every later call there started on the wrong system: garbled voice.
    DSD_HOLD_CLEAN = 0.80       # at least this share of the frames must be clean for a lock to be held ...
    DSD_STAY_CLEAN = 0.85       # ... this share to stay on the frame type between calls ...
    DSD_KEEP_CLEAN = 0.90       # ... and this share before the frame type is remembered for the frequency

    def _dsd_clean(self, now, window):
        """-> (clean frames, frames marked ERR) within the last `window` seconds."""
        g = sum(1 for x in getattr(self, "dsd_good", ()) if now - x <= window)
        b = sum(1 for x in getattr(self, "dsd_bad", ()) if now - x <= window)
        return g, b

    def _dsd_sustained(self, now=None):
        now = now or time.time()
        g, b = self._dsd_clean(now, self.DSD_LOCK_WINDOW_S)
        return g >= self.DSD_LOCK_FRAMES and g >= self.DSD_KEEP_CLEAN * (g + b)

    def _dsd_solid(self, now=None):
        """A lock good enough to wait on through the quiet spell between calls."""
        now = now or time.time()
        g, b = self._dsd_clean(now, self.DSD_LOCK_WINDOW_S)
        return g >= self.DSD_STAY_FRAMES and g >= self.DSD_STAY_CLEAN * (g + b)

    def _dsd_holding(self, now=None):
        """True while DSD-FME is giving a steady run of clean frames - a real signal, not one false sync on noise, and
        not the wrong frame type scraping the odd frame through on somebody else's signal."""
        now = now or time.time()
        g, b = self._dsd_clean(now, self.DSD_HOLD_WINDOW_S)
        return g >= self.DSD_HOLD_FRAMES and g >= self.DSD_HOLD_CLEAN * (g + b)

    def _dsd_remember(self):
        """Auto found the frame type that locks on this frequency: keep it, so the next call starts straight on it."""
        key = self._dsd_key()
        if not key:
            return
        try:
            mem = dict(self.settings.get("dsd_memory") or {})
            flags = list(getattr(self, "dsd_flags", None) or [])
            if flags not in self.DSD_CYCLE:        # only the frame types Auto itself tries can be recalled
                return
            if mem.get(key) == flags:
                return
            mem.pop(key, None)
            mem[key] = flags
            while len(mem) > self.DSD_MEMORY_MAX:
                mem.pop(next(iter(mem)))
            self.settings["dsd_memory"] = mem
            self.settings.save()
            self.log("DSD-FME: locked on " + " ".join(flags) + " - remembered for this frequency")
        except Exception:               # noqa: BLE001 - never upset the decoder
            swallowed(log, "decoders:959")

    DSD_MEMORY_REV = 2          # 2: remembered only after a mostly-clean lock (12 Dec)

    def _dsd_memory_check(self):
        """Frame types remembered before false locks were told apart cannot be trusted (167.925 MHz DMR had been
        remembered as NXDN): forget them once. The list rebuilds itself from real locks."""
        try:
            if int(self.settings.get("dsd_memory_rev") or 0) >= self.DSD_MEMORY_REV:
                return
            had = len(self.settings.get("dsd_memory") or {})
            self.settings["dsd_memory_rev"] = self.DSD_MEMORY_REV      # (saved with the next change if nothing to forget)
            if had:
                self.settings["dsd_memory"] = {}
                self.settings.save()
                self.log(f"DSD-FME: forgot {had} remembered frame types (some were false locks) - they are learned again")
        except Exception:               # noqa: BLE001 - never upset the decoder
            swallowed(log, "decoders:dsd_memory_check")

    def _dsd_recall(self):
        """-> index into DSD_CYCLE of the frame type that locked here before, or None."""
        self._dsd_memory_check()
        key = self._dsd_key()
        flags = (self.settings.get("dsd_memory") or {}).get(key) if key else None
        if flags in self.DSD_CYCLE:
            return self.DSD_CYCLE.index(flags)
        return None

    def dsd_recent_sync(self, seconds=30.0):
        """True if DSD-FME has really been locked onto something (a steady run of clean frames) within the last few
        seconds.  One stray sync on noise does not count, so it cannot hold a wrong frame type in place."""
        return bool(self.active == "dsd" and getattr(self, "dsd_lock_t", 0.0)
                    and time.time() - self.dsd_lock_t < seconds)

    def _dsd_cycle(self, gen):
        """Auto mode: if DSD-FME has not locked onto anything after a few seconds, try the next frame type.
        A real lock (a steady run of clean frames) keeps the current frame type; one stray sync on noise does not."""
        while self.active == "dsd" and self.dsd_gen == gen and self.sub == "auto":
            time.sleep(0.5)
            now = time.time()
            if self._dsd_holding(now):
                self.dsd_restarts = 0
                continue
            # a quiet spell between calls: stay on this frame type - but only after a lock good enough to remember.
            # (It used to be any brief "lock": a few lucky frames on the wrong frame type held it for two minutes.)
            keep_t = getattr(self, "dsd_keep_t", 0.0)
            if keep_t and now - keep_t < self.DSD_STAY_S:
                continue
            # this frequency's own system (it locked solidly here before): wait on it for the next call, however long the
            # quiet. Auto used to rotate through NXDN / dPMR / ... in every quiet spell, so the next DMR call on 167.925
            # was often met by the wrong decoder - no voice, or garbled voice (12 Dec)
            rec = self._dsd_recall()
            if rec is not None and self.dsd_try == rec:
                continue
            if now - self.dsd_t0 < self.DSD_TRY_S:
                continue
            if not (self.tcp and self.tcp.clients):          # still starting up
                if now - self.dsd_t0 < 8:
                    continue
            self.dsd_restarts = getattr(self, "dsd_restarts", 0) + 1
            if self.dsd_restarts > 8:                       # give up rotating; stay on the last choice
                return
            self.dsd_try = (self.dsd_try + 1) % len(self.DSD_CYCLE)
            flags = self.DSD_CYCLE[self.dsd_try]
            self.log("DSD-FME: no sync yet – trying " + " ".join(flags))
            try:
                self._launch_dsd("auto", flags)
            except Exception as e:
                self.log(f"DSD-FME restart failed: {e}")
                return

    def _dsd_filter(self, line):
        low = line.lower()
        if "err" in low and ("sync" in low or "crc" in low or "fec" in low):
            bad = getattr(self, "dsd_bad", None)
            if bad is not None:
                bad.append(time.time())
        if "err" not in low and (("sync:" in low and "no sync" not in low) or "voice" in low or " slot " in low
                                 or "tg:" in low or "nac:" in low):
            # only clean frames count as a lock: a line marked CRC ERR / FEC ERR is usually a false sync on noise
            now = time.time()
            self.dsd_sync_t = now
            good = getattr(self, "dsd_good", None)
            if good is not None:
                good.append(now)
                if self._dsd_holding(now):
                    self.dsd_lock_t = now
                if self._dsd_solid(now):
                    self.dsd_keep_t = now
                if not getattr(self, "dsd_saved", True) and self._dsd_sustained(now):
                    self.dsd_saved = True
                    self._dsd_remember()
        if self.on_dsd_line:
            try:
                self.on_dsd_line(line)
            except Exception:      # noqa: BLE001 - the list must never upset the decoder
                swallowed(log, "decoders:1023")
        return not line.startswith(("Digital Speech Decoder", "Build", "mbelib", "Audio In",
                                    "Audio Out", "TCP"))

    def _start_feeder(self):
        self.feed_q = queue.Queue(maxsize=200)
        proc = self.proc

        def feeder():
            while proc.poll() is None:
                try:
                    data = self.feed_q.get(timeout=0.5)
                except queue.Empty:
                    continue
                if data is None:
                    break
                try:
                    proc.stdin.write(data)
                    proc.stdin.flush()
                except (OSError, ValueError):          # the program ended / stdin was closed by stop()
                    break
        threading.Thread(target=feeder, daemon=True).start()

    # ------------------------------------------------------------------
    def stop(self):
        if self.dsd_audio is not None:
            self.dsd_audio.clear()
        if self.active == "lrpt" and self.rec:
            self.rec.close()
            self.rec = None
            self._run_satdump(self.rec_path)
        if self.feed_q:
            try:
                self.feed_q.put_nowait(None)
            except queue.Full:
                pass
            self.feed_q = None
        if self.netdmr is not None:
            self.netdmr.stop()
            self.netdmr = None
        if self.proc:
            try:
                if self.proc.stdin:
                    self.proc.stdin.close()
            except OSError:
                pass
            try:
                self.proc.terminate()
            except OSError:
                pass
            self.proc = None
        if self.tcp:
            self.tcp.stop()
            self.tcp = None
        if self.wefax:
            self.wefax.save()
            self.wefax = None
        if self.sstv:
            if self.sstv.state == "image":
                self.sstv.save()
            self.sstv = None
        if self.udp:
            self.udp.close()
            self.udp = None
        self.tetra_demod = None
        self.tetrapol_demod = None
        if self.rigctl is not None and self.rigctl.alive:
            self.rigctl.stop()                          # nothing may retune the radio once trunking has stopped
        if self.active == "adsb" and self.adsb:
            self.adsb.stop()
        if self.active == "meshsdr" and self.meshsdr:
            self.meshsdr.stop()
        if self.active == "ais":
            self.aisdec = None
            try:
                self.emit("ais", {"ships": self.ais_table.snapshot(), "stats": self.ais_table.stats(), "active": False, "src": "rsp2"})
            except Exception:                                # noqa: BLE001
                pass
        if self.active == "ism" and self.ism:
            self.ism.set_status(False, 0, "")
        if self.aero:
            self.aero.stop()
            self.aero = None
        if self.bridge:
            self.bridge.stop()
            self.bridge = None
        self._watch_stop = True
        if self.funcube:
            fc, self.funcube = self.funcube, None
            fc.finish()
            log.info("AO-73 decoder: %d frames, %s", fc.good, fc.summary())
            rec, self.fc_rec = self.fc_rec, None
            if rec is not None:
                kept = rec.close(not fc.good, looks=fc.rows, **{"pass": self.pass_key, "freq": self.freq_fn() if self.freq_fn else 0})
                if kept:
                    self.log(f"AO-73: nothing could be read on this pass - its signal is kept as {kept} in the recordings folder, to find out why")
                    log.info("AO-73 pass kept: %s", kept)
            if self.space is not None:
                self.space.save()
                self.space.set_live(on=False, good=fc.good)
        if self.satpkt:
            pk, self.satpkt = self.satpkt, None
            pk.finish()
            if self.packets is not None:
                self.packets.save()
                self.packets.set_live(on=False, good=pk.good)
        if self.ft8:
            self.ft8.stop()
            self.ft8 = None
        if self.wspr:
            self.wspr.stop()
            self.wspr = None
        if self.rtty:
            if self._rtty_line.strip():
                self._rtty_text("\n")                   # the unfinished last line goes to the log and the RTTY tab too
            self.rtty = None
            self.rtty_status = {}
        self.morse = None
        self.acars = None
        self.sonde = None
        self.vdl2 = None
        self.hfdl = None
        if self.active:
            self.log("Decoder stopped")
        self.active = None
        self.status = "off"

    def _set_aside(self, kept, out):
        """Move a poor pass's pictures out of the gallery into <data>/images_poor/<pass> (nothing is deleted). Returns how many."""
        dest_root = os.path.join(data_dir(), "images_poor", os.path.basename(out.rstrip("/\\")))
        n = 0
        for f, _rel in kept:
            try:
                dest = os.path.join(dest_root, os.path.relpath(f, out))
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                shutil.move(f, dest)
                n += 1
            except (OSError, ValueError):
                self.log("Could not set a picture aside: " + os.path.basename(f))
        return n

    def _run_satdump(self, path):
        exe = find_exe("satdump", self.settings.get("decoder_paths", {}))
        if not exe or not path:
            if path and self.pass_done and self.pass_key:
                self.pass_done(self.pass_key, 0, 0, "SatDump not found", None)
            return
        out = os.path.join(self.images_dir, os.path.splitext(os.path.basename(path))[0])
        pkey = self.pass_key
        args = [exe, "meteor_m2-x_lrpt", "baseband", path, out,
                "--samplerate", "240000", "--baseband_format", "s16"]
        if self.settings.get("lrpt_satdump_fill", True):
            # SatDump's own "Fill Missing Data": tested 14 Dec on the 14:47 pass - it mends the black stripes, the pale
            # grey corrupt strips and the blue/yellow single-colour stripes, which AndySDR's own filler could not
            args.append("--fill_missing")
        self.log("Running SatDump – pictures will appear in the Images tab when done")
        flip = bool(getattr(self, "pass_northbound", False)) and bool(self.settings.get("auto_north", True))

        def run():
            try:
                from . import passlog
                q = passlog.iq_summary(path)
                if q:
                    c = q.get("centre_khz")
                    self.log(f"Recording check: noise {q['rms']} counts, signal {q['excess_db']:+.1f} dB over the noise at mid-pass"
                             + ("" if c is None else f", centred {c:+.0f} kHz from the tuned frequency"))
            except Exception:                                # noqa: BLE001
                swallowed(log, "decoders:1147")
            def run_pipe(a):
                got = []
                pr = _popen(a, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                for raw in iter(pr.stdout.readline, b""):
                    got.append(raw.decode("utf-8", "replace").rstrip())
                    del got[:-400]
                pr.wait()
                return got

            def cadu_bytes(d):
                try:
                    return sum(os.path.getsize(f) for f in glob.glob(os.path.join(d, "*.cadu")))
                except OSError:
                    return 0

            lines = run_pipe(args)
            # Meteor-M N2-4 has switched between 72k and 80k LRPT before, and AndySDR only ever decoded 72k: a pass with a
            # good signal but no lock (13:38, 13 Dec) may simply be the other rate. Under ~30 s of frames at 72k -> try 80k
            # on the same recording and keep whichever recovered more.
            if cadu_bytes(out) < LRPT_RETRY_BELOW_BYTES:
                alt = out + "_80k"
                shutil.rmtree(alt, ignore_errors=True)
                a80 = list(args)
                a80[1], a80[4] = "meteor_m2-x_lrpt_80k", alt
                self.log("Few frames at 72k – trying the same recording at 80k")
                l80 = run_pipe(a80)
                b72, b80 = cadu_bytes(out), cadu_bytes(alt)
                if b80 > b72:
                    shutil.rmtree(out, ignore_errors=True)
                    shutil.move(alt, out)
                    lines = l80
                    self.log(f"80k decoded more ({b80 // 1024} KB of frames against {b72 // 1024} KB) – using it")
                else:
                    shutil.rmtree(alt, ignore_errors=True)
            try:                                             # what SatDump said, kept with the pictures for diagnosing a pass with none
                os.makedirs(out, exist_ok=True)
                with open(os.path.join(out, "satdump.log"), "w", encoding="utf-8") as fh:
                    fh.write("\n".join(lines))
                keep = [ln for ln in lines if any(w in ln.lower() for w in ("viterbi", "deframer", "sync", "lock", "ber", "snr", "error"))]
                for ln in keep[-4:]:
                    self.log("SatDump: " + ln[-160:])
            except Exception:                                # noqa: BLE001
                swallowed(log, "decoders:1162")
            fill_before = use_satdump_filled(out)        # the honest fill figure (before mending), or None
            if fill_before is not None:
                self.log("SatDump mended the missing lines (Fill Missing Data)")
            pngs = glob.glob(os.path.join(out, "**", "*.png"), recursive=True)
            self.log(f"SatDump finished – {len(pngs)} images")
            shown = 0
            kept = []
            for f in pngs[:30]:
                rel = os.path.relpath(f, self.images_dir).replace("\\", "/")
                if imgcheck.discard_if_blank(f):
                    continue
                if flip and "project" not in rel.lower():
                    imgcheck.rotate_180(f)       # a northbound pass is scanned south-to-north: turn it so north is at the top
                kept.append((f, rel))
            fill = None
            try:
                fill = imgcheck.folder_fill(out)                 # how filled-in the pictures are (the pass report shows it)
                if fill_before and fill_before.get("pct") is not None:
                    # the report keeps how the signal really was; the pictures you see are the mended ones
                    fill = dict(fill_before, repaired_pct=(fill or {}).get("pct", fill_before["pct"]))
            except Exception:                                    # noqa: BLE001
                swallowed(log, "decoders:1178")
            # thin black stripes (one or two lost 8-line strips) are filled from the lines either side; the pass report
            # keeps the figure from before, so it still says how the signal really was (14 Dec; 21 Dec: wide bands too, on request)
            if kept and self.settings.get("lrpt_fill_gaps", True):
                try:
                    wide = imgcheck.FILL_WIDE_MAX if self.settings.get("lrpt_fill_wide", True) else 0
                    rep = imgcheck.fill_folder(out, wide_max=wide)
                    if rep["files"]:
                        after = imgcheck.folder_fill(out)
                        if fill is not None:
                            fill["repaired_lines"] = rep["lines"]
                            if after:
                                fill["repaired_pct"] = after["pct"]
                        self.log(f"Filled {rep['lines']} lines of thin stripes in {rep['files']} picture(s)"
                                 + (f" – {fill['pct']}% → {after['pct']}% filled in" if fill and after else ""))
                        try:
                            with open(os.path.join(out, "repaired.txt"), "w", encoding="utf-8") as fh:
                                fh.write(f"Thin black stripes (up to {imgcheck.FILL_MAX_LINES} lines) were filled from "
                                         f"the lines above and below: {rep['lines']} lines in {rep['files']} pictures.\n")
                                if wide:
                                    fh.write(f"Wider black bands (up to {wide} lines) were filled too with a cross-faded copy of the "
                                             "picture either side. That part is not received data, only a cosmetic fill; "
                                             "the pass report keeps the real fill figure. Switch it off on the Satellites tab "
                                             "('Fill wide black bands').\n")
                        except OSError:
                            pass
                except Exception:                                # noqa: BLE001
                    swallowed(log, "decoders:fill")
            floor = 0
            try:
                floor = int(self.settings.get("tidy_min_fill", 0) or 0)
            except (TypeError, ValueError):
                pass
            shown_pct = fill.get("repaired_pct", fill["pct"]) if fill else None     # what the pictures now look like
            mended = fill_before is not None or bool(fill and fill.get("repaired_lines"))
            if kept and fill and floor > 0 and shown_pct < floor:
                moved = self._set_aside(kept, out)               # too many gaps: keep them, but out of the gallery
                if moved:
                    fill["poor"] = True
                    self.log(f"Picture fill {shown_pct}% is under your {floor}% limit – {moved} picture(s) set aside in the 'poor pictures' folder")
                    kept = []
            helper = os.path.basename(out).endswith("_rx3")      # the discone helping the dipole: the merge has the best
            if kept and mended and not helper and self.settings.get("lrpt_fixed_copy", True):
                # the mended pictures, also in Pictures\AndySDR Meteor fixed (14 Dec: easy to find outside AndySDR)
                try:
                    sat = ""
                    try:
                        with open(os.path.join(out, "dataset.json"), encoding="utf-8") as fh:
                            sat = json.load(fh).get("satellite", "")
                    except (OSError, ValueError):
                        pass
                    dest = imgcheck.export_fixed(out, self.settings.get("lrpt_fixed_dir") or imgcheck.fixed_dir_default(), sat)
                    if dest:
                        self.log(f"Mended pictures copied to {dest}")
                        imgcheck.remember_fixed(out, dest)       # a merged version of this pass replaces it there
                except Exception:                                # noqa: BLE001
                    swallowed(log, "decoders:fixed_copy")
            for f, rel in kept:
                shown += 1
                self.emit("image", {"file": rel})
            if flip and shown:
                self.log("Northbound pass: pictures turned round so north is at the top")
            self.log(f"{shown} picture(s) kept" + (f", {len(pngs) - shown} blank one(s) discarded" if len(pngs) > shown else ""))
            if self.pass_done and pkey:
                if fill:
                    self.log(f"Picture fill: {fill['pct']}% of the scan lines between the first and last have data")
                self.pass_done(pkey, shown, len(pngs), "", out, fill)
            # the pictures are the product: drop the huge raw IQ recording once SatDump has made GOOD ones. A thin strip
            # (20:03, 13 Dec: 272 lines of a 64 deg pass) kept nothing to work on - a poor pass now keeps its recording
            good = cadu_bytes(out) >= LRPT_GOOD_BYTES
            if pngs and good and not self.settings.get("keep_iq", False):
                try:
                    os.remove(path)
                    self.log("Raw IQ recording deleted (pictures are kept)")
                except OSError:
                    pass
            elif pngs and not good:
                self.log("Few frames decoded – the raw recording is kept so the pass can be looked at again")
            _prune_lrpt_recordings(os.path.dirname(path))
        threading.Thread(target=run, daemon=True).start()

    # ------------------------------------------------------------------
    def feed_iq(self, iq, fs, offset=0.0):
        """Decoders that work on the raw IQ stream (ADS-B, GOES) instead of demodulated audio."""
        if self.active == "adsb" and self.adsb:
            self.adsb.feed(iq, fs)
        elif self.active == "ais":
            self._ais_feed(iq, fs)
        elif self.active == "meshsdr" and self.meshsdr:
            self.meshsdr.feed(iq, fs, offset)
        elif self.active in ("goes", "metop", "ism") and self.bridge:
            self.bridge.feed(iq, fs, offset)
        elif self.active == "aero" and self.aero:
            self.aero.feed(iq, fs, offset)

    def _ais_msg(self, msg, chan, db):
        self.ais_msgs += 1
        self.ais_table.update(msg, chan, time.time(), db)

    def _ais_feed(self, iq, fs):
        """AIS on this receiver's IQ: both ship channels are cut out of the stream by the AIS decoder."""
        from .ais import AisDecoder, AIS_CENTRE
        fs = int(fs)
        if self.aisdec is None or self.aisdec.fs_in != fs:
            try:
                self.aisdec = AisDecoder(self._ais_msg, centre=AIS_CENTRE, fs_in=fs)
            except ValueError as e:
                if time.time() - self._ais_t > 30:
                    self._ais_t = time.time()
                    self.log(f"AIS: {e}")
                return
        self.aisdec.process(iq)
        now = time.time()
        if now - self._ais_t >= 2.0:
            self._ais_t = now
            self.ais_table.prune(now)
            st = self.ais_table.stats(now)
            self.status = f"{st.get('ships', 0)} ships"
            self.emit("ais", {"ships": self.ais_table.snapshot(now), "stats": st, "active": True, "src": "rsp2"})

    def _watch_images(self, out):
        """Report new PNGs a long-running SatDump process writes."""
        self._watch_stop = False
        seen = set()

        def run():
            while not self._watch_stop:
                for f in glob.glob(os.path.join(out, "**", "*.png"), recursive=True):
                    if f not in seen and time.time() - os.path.getmtime(f) > 5:
                        seen.add(f)
                        if not imgcheck.discard_if_blank(f):
                            self.emit("image", {"file": os.path.relpath(f, self.images_dir).replace("\\", "/")})
                time.sleep(10)
        threading.Thread(target=run, name="goes-images", daemon=True).start()

    def _lrpt_iq(self, out):
        """The 240 kS/s Meteor samples, through the software channel filter when the receiver is on 137 MHz.

        Outside 136-139 MHz the samples pass through untouched, so other bands are never affected."""
        iq = out["iq240"]
        f = out.get("freq")
        if f is None and self.freq_fn is not None:
            try:
                f = self.freq_fn()
            except Exception:                    # noqa: BLE001
                f = None
        on_137 = f is not None and 136e6 <= float(f) <= 139e6
        if not on_137 or not self.settings.get("lrpt_filter", True):
            self._lrpt_filter.reset()
            return iq
        notch = self.settings.get("lrpt_notch_hz", 0) or None
        self._lrpt_filter.configure(True, notch)
        return self._lrpt_filter.process(iq)

    def feed(self, out):
        """Called by the radio engine for every 50 ms block."""
        a = self.active
        if not a:
            return
        try:
            if a == "wefax" and self.wefax:
                self.wefax.process(out["audio_ungated"].astype(np.float64))
            elif a == "sstv" and self.sstv:
                self.sstv.process(out["audio_ungated"])
            elif a == "ft8" and self.ft8:
                self.ft8.process(out["audio_ungated"])
            elif a == "wspr" and self.wspr:
                self.wspr.process(out["audio_ungated"])
            elif a == "rtty" and self.rtty:
                self.rtty.process(out["audio_ungated"])
            elif a == "morse" and self.morse:
                self.morse.process(out["audio_ungated"])
            elif a == "acars" and self.acars:
                self.acars.process(out["audio_ungated"])
            elif a == "sonde" and self.sonde:
                self.sonde.process(out["disc"])
            elif a == "funcube" and self.funcube and out.get("iq48") is not None:
                if self.fc_rec is not None:
                    self.fc_rec.process(out["iq48"])
                self.funcube.process(out["iq48"])
            elif a == "satpkt" and self.satpkt and out.get("iq48") is not None:
                self.satpkt.process(out["iq48"])
            elif a == "vdl2" and self.vdl2 and out.get("iq48") is not None:
                self.vdl2.process(out["iq48"])
            elif a == "hfdl" and self.hfdl and out.get("iq240") is not None:
                self.hfdl.process(out["iq240"])
            elif a == "dsd" and self.tcp and self.netdmr is None:
                d = out["disc"]
                if self.settings.get("dsd_dc_remove", True) and getattr(self, "dsd_cond", None):
                    d = self.dsd_cond.process(d, bool(out.get("squelch_open", True)))
                gain = float(self.settings.get("dsd_gain", 6000) or 6000)
                if not self._dsd_gate_pass(bool(out.get("squelch_open", True)) or self._dsd_above_floor(out), time.time()):
                    d = np.zeros_like(d)                  # squelch closed: only noise - give the decoder silence so it cannot "lock" on it
                pcm = np.clip(d * gain, -32767, 32767).astype("<i2").tobytes()
                self.dsd_ring.append(pcm)
                self.tcp.send(pcm)
            elif a in ("pager", "data") and self.feed_q:
                d = out["disc"]
                r = signal.resample_poly(d, 147, 320)        # 48000 -> 22050
                pcm = np.clip(r * 8000, -32767, 32767).astype("<i2").tobytes()
                try:
                    self.feed_q.put_nowait(pcm)
                except queue.Full:
                    pass
            elif a == "lrpt" and self.rec is not None and out.get("iq240") is not None:
                iq = self._lrpt_iq(out)
                inter = np.empty(len(iq) * 2, np.float32)
                inter[0::2], inter[1::2] = iq.real, iq.imag
                self.rec.writeframes(np.clip(inter * 16000, -32767, 32767).astype("<i2").tobytes())
            elif a == "tetra" and self.tetra_demod is not None and self.feed_q and out.get("iq48") is not None:
                steps = self.tetra_demod.process(out["iq48"])
                if len(steps):
                    try:
                        self.feed_q.put_nowait(steps.astype("<f4").tobytes())
                    except queue.Full:
                        pass
                self._tetra_watch()
            elif a == "tetrapol" and self.tetrapol_demod is not None and self.feed_q and out.get("iq48") is not None:
                bits = self.tetrapol_demod.process(out["iq48"])
                if len(bits):
                    try:
                        self.feed_q.put_nowait(bits.tobytes())
                    except queue.Full:
                        pass
                self._tetrapol_watch()
            elif a == "tetra" and self.udp and out.get("iq48") is not None:
                port = int(self.settings.get("tetra_udp_port", 42000))
                b = out["iq48"].astype(np.complex64).tobytes()
                for i in range(0, len(b), 8192):
                    self.udp.sendto(b[i:i + 8192], ("127.0.0.1", port))
        except Exception as e:  # never let a decoder crash the radio
            log.exception("decoder feed: %s", e)
