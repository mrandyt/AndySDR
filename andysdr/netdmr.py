"""Listen to BrandMeister DMR talkgroups over the internet - no hotspot, no radio, receive only.

AndySDR logs in to a BrandMeister master server the same way an MMDVM hotspot does (the "Homebrew" protocol, UDP
port 62031) and never sends any voice.  BrandMeister then sends this "hotspot" the talkgroups you have made static
for it in BrandMeister SelfCare.

Each DMR burst that arrives (33 bytes, exactly as it would go out over the air) is turned back into the audio a
radio's FM discriminator would give: the 24-bit CACH (which slot) is added, the other slot is filled with an idle
burst, and the 4FSK symbols are written out at 4800 baud, 48 kHz.  That audio goes to DSD-FME through the same local
TCP feed AndySDR uses for over-the-air DMR, so voice, Last heard, the watch list and phone alerts all work as normal.

Settings: bm_host, bm_port, bm_id (your DMR ID + two digits, e.g. 234567801), bm_password (the Hotspot Security
password from BrandMeister SelfCare - not your SelfCare login), bm_callsign.
"""
import hashlib
import logging
import socket
import struct
import threading
import time

import numpy as np

from .quietlog import swallowed

log = logging.getLogger("andysdr.netdmr")

DEFAULT_HOST = "51.68.220.36"            # BrandMeister United Kingdom 2341
DEFAULT_PORT = 62031
PING_S = 5.0
TIMEOUT_S = 30.0                          # no pong for this long: log in again
FS = 48000
SPS = 10                                   # samples per symbol: 48000 / 4800 baud
LEVEL = {0: 1.0 / 3, 1: 1.0, 2: -1.0 / 3, 3: -1.0}    # DMR dibit -> deviation (01 = +3, 00 = +1, 10 = -1, 11 = -3)
AMP = 9000.0

# ---------------------------------------------------------------------------- FEC (tables as in DSD-FME's fec.c)
_HAM_G = [[1, 0, 0, 0, 1, 0, 1], [0, 1, 0, 0, 1, 1, 1], [0, 0, 1, 0, 1, 1, 0], [0, 0, 0, 1, 0, 1, 1]]
_GOLAY_G = [
    [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 0, 1, 1, 0, 1, 0],
    [0, 1, 0, 0, 0, 0, 0, 0, 1, 1, 0, 1, 1, 0, 0, 1, 1, 0, 0, 1],
    [0, 0, 1, 0, 0, 0, 0, 0, 0, 1, 1, 0, 1, 1, 0, 0, 1, 1, 0, 1],
    [0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 1, 1, 0, 1, 1, 0, 0, 1, 1, 1],
    [0, 0, 0, 0, 1, 0, 0, 0, 1, 1, 0, 1, 1, 1, 0, 0, 0, 1, 1, 0],
    [0, 0, 0, 0, 0, 1, 0, 0, 1, 0, 1, 0, 1, 0, 0, 1, 0, 1, 1, 1],
    [0, 0, 0, 0, 0, 0, 1, 0, 1, 0, 0, 1, 0, 0, 1, 1, 1, 1, 1, 0],
    [0, 0, 0, 0, 0, 0, 0, 1, 1, 0, 0, 0, 1, 1, 1, 0, 1, 0, 1, 1],
]
# CACH: transmitted bit k carries CACH bit CACH_IL[k]; bits 0-6 are the TACT (DSD-FME dmr_bs.c)
CACH_IL = [0, 7, 8, 9, 1, 10, 11, 12, 2, 13, 14, 15, 3, 16, 4, 17, 18, 19, 5, 20, 21, 22, 6, 23]
BS_DATA_SYNC = 0xDFF57D75DF5D
IDLE_TYPE = 9


def _encode(msg, gen):
    return [sum(m * g[j] for m, g in zip(msg, gen)) % 2 for j in range(len(gen[0]))]


def hamming74(bits4):
    return _encode(bits4, _HAM_G)


def golay2008(bits8):
    return _encode(bits8, _GOLAY_G)


def cach_bits(slot):
    """The 24 CACH bits in the order they are sent: TACT says 'busy', which slot follows, single fragment."""
    tact = hamming74([1, slot & 1, 0, 0])
    cach = [0] * 24
    cach[:7] = tact
    return [cach[CACH_IL[k]] for k in range(24)]


def idle_burst(cc=1):
    """A 264-bit idle burst for the slot nothing is on: data sync and a valid slot type, payload zero."""
    bits = [0] * 264
    st = golay2008([(cc >> 3) & 1, (cc >> 2) & 1, (cc >> 1) & 1, cc & 1, 1, 0, 0, 1])     # data type 9 = idle
    bits[98:108] = st[:10]
    bits[156:166] = st[10:]
    bits[108:156] = [(BS_DATA_SYNC >> (47 - i)) & 1 for i in range(48)]
    return bits


def bytes_to_bits(b):
    return [(byte >> (7 - i)) & 1 for byte in b for i in range(8)]


def bits_to_dibits(bits):
    return [(bits[i] << 1) | bits[i + 1] for i in range(0, len(bits), 2)]


_SHAPE = np.hanning(SPS + 2)[1:-1]
_SHAPE = _SHAPE / _SHAPE.sum()


def modulate(dibits):
    """Dibits -> 48 kHz s16 discriminator audio (lightly smoothed so it looks like a real signal)."""
    lv = np.repeat(np.array([LEVEL[d] for d in dibits], np.float32), SPS)
    sm = np.convolve(lv, _SHAPE, mode="same")
    return np.clip(sm * AMP, -32767, 32767).astype("<i2").tobytes()


def timeslot_pair(burst33, slot, cc=1):
    """Audio for 60 ms: the other slot idle, then this slot carrying the network burst (what a repeater sends)."""
    other = 1 - slot
    bits = cach_bits(other) + idle_burst(cc) + cach_bits(slot) + bytes_to_bits(burst33)
    return modulate(bits_to_dibits(bits))


def idle_pair(cc=1):
    """60 ms of both slots idle - sent after a call so the decoder finishes it."""
    return modulate(bits_to_dibits(cach_bits(0) + idle_burst(cc) + cach_bits(1) + idle_burst(cc)))


def parse_dmrd(pkt):
    """A DMRD packet -> dict, or None."""
    if len(pkt) < 53 or pkt[:4] != b"DMRD":
        return None
    bits = pkt[15]
    return {"seq": pkt[4], "src": int.from_bytes(pkt[5:8], "big"), "dst": int.from_bytes(pkt[8:11], "big"),
            "slot": 1 if bits & 0x80 else 0, "private": bool(bits & 0x40),
            "ftype": (bits >> 4) & 3, "dtype": bits & 0x0F, "stream": int.from_bytes(pkt[16:20], "big"),
            "data": bytes(pkt[20:53])}


DEFAULT_FREQ_HZ = 434000000          # reported only: BrandMeister refuses a hotspot with no frequency (it never transmits)


FREEDMR_HOST = "hotspot.uk.freedmr.link"      # FreeDMR UK (2341); all FreeDMR hotspot logins use the public password
FREEDMR_PORT = 62031
FREEDMR_PASSWORD = "passw0rd"


def freedmr_options(tgs):
    """FreeDMR login options: your static talkgroups on timeslot 2 (simplex), no voice prompts, never time out."""
    if isinstance(tgs, str):
        tgs = tgs.replace(";", ",").split(",")
    keep = []
    for t in tgs or []:
        t = str(t).strip()
        if t.isdigit() and 1 <= int(t) <= 99999999 and t not in keep:
            keep.append(t)
    return "TS2=" + ",".join(keep[:20]) + ";DIAL=0;VOICE=0;TIMER=0"


def config_packet(rid, callsign, freq_hz=DEFAULT_FREQ_HZ, lat=0.0, lon=0.0, location="", software="AndySDR",
                  cc=1, power=1, description="Receive only", package="AndySDR receive only"):
    """RPTC: who this hotspot is (simplex, '4')."""
    body = ("%-8.8s%09u%09u%02u%02u%8.8s%9.9s%03d%-20.20s%-19.19s%c%-124.124s%-40.40s%-40.40s" % (
        callsign.upper(), freq_hz, freq_hz, power, cc, "%08.4f" % lat, "%09.4f" % lon, 0, location, description,
        "4", "", software, package))
    return b"RPTC" + struct.pack(">I", rid) + body.encode("ascii", "replace")


class NetDmr:
    """The BrandMeister connection.  on_audio(pcm bytes) gets the audio, on_status(dict) the connection state."""

    def __init__(self, settings, on_audio, on_status=None, sock_factory=None, clock=time.time):
        self.s = settings
        self.on_audio = on_audio
        self.on_status = on_status or (lambda st: None)
        self.sock_factory = sock_factory or (lambda: socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
        self.clock = clock
        self.state = "off"
        self.error = ""
        self.calls = 0
        self.last = None              # {"src", "dst", "slot", "t"}
        self._stream = None
        self._run = False
        self._t = None
        self.sock = None
        self.modem = None             # andysdr.mmdvm.Modem when AndySDR is the hotspot software (instead of BlueDV)
        # With the dongle, AndySDR logs in to FreeDMR: BrandMeister only accepts hotspot programs it has approved.
        self.free = bool(str(settings.get("hotspot_modem_port") or "").strip())
        self.net = "FreeDMR" if self.free else "BrandMeister"

    # ------------------------------------------------------------------ control
    def start(self):
        if self._run:
            return
        self._run = True
        self._t = threading.Thread(target=self._loop, name="bm-net", daemon=True)
        self._t.start()

    def stop(self):
        self._run = False
        # the network thread can clear these at the same moment (it drops the socket on a failed login): take our own copy
        modem, self.modem = self.modem, None
        if modem is not None:
            try:
                modem.close()
            except Exception:                              # noqa: BLE001
                pass
        sock = self.sock
        if sock is not None:
            try:
                sock.sendto(b"RPTCL" + struct.pack(">I", self._rid()), self._addr())
            except (OSError, AttributeError):
                pass
            try:
                sock.close()
            except OSError:
                pass
        self._set("off")

    def status(self):
        return {"state": self.state, "error": self.error, "calls": self.calls, "last": self.last,
                "modem": self.modem.description if self.modem is not None else "",
                "host": self._addr()[0], "id": self._rid(), "net": self.net}

    # ------------------------------------------------------------------ helpers
    def _rid(self):
        try:
            return int(str(self.s.get("bm_id") or "0").strip())
        except ValueError:
            return 0

    def _addr(self):
        if self.free:
            return (str(self.s.get("freedmr_host") or FREEDMR_HOST).strip(), FREEDMR_PORT)
        return (str(self.s.get("bm_host") or DEFAULT_HOST).strip(), int(self.s.get("bm_port") or DEFAULT_PORT))

    def _set(self, state, error=""):
        self.state, self.error = state, error
        try:
            self.on_status(self.status())
        except Exception:     # noqa: BLE001
            swallowed(log, "netdmr:status")

    def _send(self, b):
        self.sock.sendto(b, self._addr())

    def _recv(self, wait):
        self.sock.settimeout(wait)
        try:
            data, _ = self.sock.recvfrom(1024)
            return data
        except socket.timeout:
            return None

    # ------------------------------------------------------------------ the hotspot dongle
    def modem_port(self):
        return str(self.s.get("hotspot_modem_port") or "").strip()

    def _open_modem(self, modem_factory=None):
        """Open the dongle (once).  Returns False, with the reason shown, if it cannot be used."""
        if self.modem is not None or not self.modem_port():
            return True
        from .mmdvm import Modem
        try:
            m = (modem_factory or Modem)(self.modem_port(), int(self.s.get("hotspot_freq") or DEFAULT_FREQ_HZ),
                                         cc=int(self.s.get("hotspot_cc") or 1),
                                         rf_level=int(self.s.get("hotspot_rf_level", 20) or 20),
                                         tx_offset=int(self.s.get("hotspot_tx_offset", 0) or 0),
                                         rx_offset=int(self.s.get("hotspot_rx_offset", 0) or 0))
            m.open()
        except Exception as e:      # noqa: BLE001
            self._set("error", str(e))
            return False
        self.modem = m
        return True

    # ------------------------------------------------------------------ login
    def _login(self):
        rid = self._rid()
        pw = FREEDMR_PASSWORD if self.free else str(self.s.get("bm_password") or "")
        call = str(self.s.get("bm_callsign") or "").strip()
        if not (100000 <= rid <= 999999999) or not pw or not call:
            self._set("error", "Fill in your DMR ID and callsign" + ("" if self.free else " and hotspot password") +
                      " in Settings first")
            return False
        idb = struct.pack(">I", rid)
        self._set("connecting")
        self._send(b"RPTL" + idb)
        r = self._recv(5)
        if not r or not r.startswith(b"RPTACK") or len(r) < 10:
            self._set("error", f"{self.net} did not answer the login" + (f" ({r[:6].decode('ascii', 'replace')})" if r else
                                                                           " - check the server address and your internet"))
            return False
        salt = r[6:10]
        self._send(b"RPTK" + idb + hashlib.sha256(salt + pw.encode("utf-8")).digest())
        r = self._recv(5)
        if not r or not r.startswith(b"RPTACK"):
            self._set("error", f"{self.net} refused the login - check the DMR ID" if self.free else
                      "BrandMeister refused the password. Use the Hotspot Security password from "
                      "BrandMeister SelfCare (not your SelfCare login), and check the ID")
            return False
        lat, lon = self.s.get("adsb_lat"), self.s.get("adsb_lon")
        try:
            lat, lon = float(lat or 0), float(lon or 0)
        except (TypeError, ValueError):
            lat, lon = 0.0, 0.0
        try:
            freq = int(float(self.s.get("bm_freq_hz") or DEFAULT_FREQ_HZ))
        except (TypeError, ValueError):
            freq = DEFAULT_FREQ_HZ
        if self.modem is not None:
            freq = self.modem.freq
            self._send(config_packet(rid, call, freq, lat, lon, cc=self.modem.cc, power=1,
                                     description="AndySDR hotspot", package=(self.modem.description or "MMDVM")[:40]))
        else:
            self._send(config_packet(rid, call, freq, lat, lon))
        r = self._recv(5)
        if not r or not r.startswith(b"RPTACK"):
            got = r[:6].decode("ascii", "replace") if r else "no answer"
            log.warning("%s refused RPTC (%s) for %d", self.net, got, rid)
            self._set("error", f"{self.net} did not accept the hotspot details ({got})" +
                      ("" if self.free else ". Check SelfCare > My Devices > Device Logs for the reason"))
            return False
        if self.free:
            self._send(b"RPTO" + idb + freedmr_options(self.s.get("freedmr_tgs")).encode("ascii"))
            r = self._recv(5)
            if not r or not r.startswith(b"RPTACK"):
                log.warning("FreeDMR did not take the options (%s)", r[:6] if r else "no answer")
        self._set("connected")
        log.info("%s: logged in as %s (%d) at %s", self.net, call, rid, self._addr()[0])
        return True

    # ------------------------------------------------------------------ main loop
    def _loop(self):
        backoff = 5
        while self._run:
            try:
                self.sock = self.sock_factory()
                if not self._open_modem() or not self._login():
                    self.sock.close()
                    self.sock = None
                    for _ in range(int(backoff * 10)):
                        if not self._run:
                            return
                        time.sleep(0.1)
                    backoff = min(120, backoff * 2)
                    continue
                backoff = 5
                self._serve()
            except OSError as e:
                if self._run:
                    self._set("error", f"Network problem: {e}")
                    time.sleep(5)
            finally:
                if self.sock is not None and not self._run:
                    try:
                        self.sock.close()
                    except OSError:
                        pass

    def _serve(self):
        idb = struct.pack(">I", self._rid())
        last_ping = 0.0
        last_pong = self.clock()
        while self._run:
            now = self.clock()
            if now - last_ping >= PING_S:
                self._send(b"RPTPING" + idb)
                last_ping = now
            if now - last_pong > TIMEOUT_S:
                self._set("connecting", "Lost contact with BrandMeister - logging in again")
                return
            pkt = self._recv(0.5)
            if pkt is None:
                continue
            if pkt.startswith(b"MSTPONG"):
                last_pong = self.clock()
            elif pkt.startswith(b"MSTNAK") or pkt.startswith(b"MSTCL"):
                self._set("connecting", f"{self.net} closed the connection - logging in again")
                return
            elif pkt.startswith(b"DMRD"):
                last_pong = self.clock()
                self.handle_dmrd(pkt)

    def handle_dmrd(self, pkt):
        d = parse_dmrd(pkt)
        if not d:
            return
        if d["stream"] != self._stream:
            self._stream = d["stream"]
            self.calls += 1
            log.info(self.net + " call: %d -> %s%d on TS%d", d["src"], "ID " if d["private"] else "TG ", d["dst"],
                     d["slot"] + 1)
        new_call = self.last is None or (self.last["src"], self.last["dst"]) != (d["src"], d["dst"])
        self.last = {"src": d["src"], "dst": d["dst"], "slot": d["slot"] + 1, "private": d["private"],
                     "t": round(self.clock(), 1)}
        if new_call:
            self._set(self.state)            # the screens show the new caller and the call count
        if self.modem is not None:
            try:
                self.modem.send_dmr(d["data"], d["ftype"], d["dtype"])
            except Exception:     # noqa: BLE001
                swallowed(log, "netdmr:modem")
        try:
            self.on_audio(timeslot_pair(d["data"], d["slot"]))
            if d["ftype"] == 2 and d["dtype"] == 2:          # voice terminator: let the decoder finish the call
                for _ in range(3):
                    self.on_audio(idle_pair())
        except Exception:     # noqa: BLE001
            swallowed(log, "netdmr:audio")
