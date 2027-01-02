"""One way to talk to every receiver (remaster stage 1).

AndySDR grew three different receiver objects: the main radio (engine.Radio),
Receiver 2 (satrx.SatRx, Meteor on the dipole) and Receiver 3 (rx3.Rx3, the
discone).  Each has its own commands and its own status shape.  This module
puts one small, identical face on all of them so the screen, the server and
the decoders can treat every receiver the same way:

    hub = ReceiverHub(radio)
    hub.list()                 -> [status, status, status]  (same keys for each)
    hub.get("discone").tune(145_500_000, "NFM")
    hub.get("lband").set_gain(40)

Later stages move the real work into this layer; for now it only wraps what
already exists, so nothing that works today changes.
"""
import logging
import struct

from .dsp import pool_max

log = logging.getLogger("andysdr.receivers")

# Fixed default roles (Andy's setup).  Each can be changed in Settings.
ROLES = {
    "lband":   {"name": "RSP2",    "antenna": "HF loop (YouLoop, port A)",   "use": "Shortwave / WEFAX, HF listening"},
    "meteor":  {"name": "137 MHz", "antenna": "V-dipole",                    "use": "Meteor weather pictures"},
    "discone": {"name": "Discone", "antenna": "Discone (own dongle)",        "use": "ADS-B; helps the dipole with weaker Meteor passes"},
    "stdc":    {"name": "L-band",  "antenna": "L-band patch via injector",   "use": "Inmarsat STD-C ship messages"},
    "adsb":    {"name": "ADS-B",   "antenna": "1080-1090 MHz aerial (own dongle)", "use": "Aircraft tracking (ADS-B)"},
}
ORDER = ("lband", "meteor", "discone", "stdc", "adsb")

# Status keys every receiver reports, whatever it is underneath.
KEYS = ("id", "name", "antenna", "use", "device", "running", "doing",
        "freq", "mode", "gain", "gain_min", "gain_max", "squelch", "level", "locked", "error", "can_tune", "decoder")


def _num(v, default=None):
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return default


class Receiver:
    """The common face.  Subclasses fill in _raw() and the actions they support."""
    id = ""
    can_tune = False

    def __init__(self, radio, rid):
        self.radio = radio
        self.id = rid

    def _raw(self):                                      # pragma: no cover - overridden
        return {}

    def status(self):
        r = ROLES.get(self.id, {})
        out = {"id": self.id, "name": r.get("name", self.id), "antenna": r.get("antenna", ""),
               "use": r.get("use", ""), "device": "", "running": False, "doing": "", "freq": None,
               "mode": "", "gain": None, "gain_min": None, "gain_max": None, "squelch": None, "level": None, "locked": None,
               "error": "", "can_tune": self.can_tune, "decoder": ""}
        try:
            out.update({k: v for k, v in self._raw().items() if k in KEYS})
        except Exception as e:                           # noqa: BLE001 - one bad receiver must not hide the others
            out["error"] = f"status unavailable: {e}"
        return out

    def tune(self, freq, mode=None):
        raise NotImplementedError(f"{self.id} cannot be tuned by hand")

    def set_gain(self, g):
        raise NotImplementedError(f"{self.id} has no gain control here")

    def set_squelch(self, db):
        raise NotImplementedError(f"{self.id} has no squelch control here")

    def set_decoder(self, dec_id, sub="auto"):
        raise NotImplementedError("The 137 MHz receiver only records Meteor passes - pick L-band or Discone for decoders")


class MainReceiver(Receiver):
    """The RSP2 / main radio (engine.Radio)."""
    can_tune = True

    def _raw(self):
        st = self.radio.state() if callable(getattr(self.radio, "state", None)) else {}
        aero = getattr(getattr(self.radio, "decoders", None), "aero", None)
        locked = bool((getattr(aero, "stats", None) or {}).get("lock")) if aero is not None else None
        dec = st.get("decoder") or ""
        out = {"device": st.get("device") or "", "running": bool(st.get("device")),
                "doing": dec.upper() if dec else (st.get("mode") or ""),
                "freq": _num(st.get("freq")), "mode": st.get("mode") or "",
                "gain": _num(st.get("gain")), "squelch": _num(st.get("squelch")),
                "level": _num(st.get("level")), "locked": locked, "decoder": dec}
        return out                                       # gain range: the screen already has it (DEV), no hardware call here

    def tune(self, freq, mode=None):
        self.radio.set_frequency(int(freq), mode)

    def set_gain(self, g):
        self.radio.set_gain(float(g))

    def set_squelch(self, db):
        self.radio.set_squelch(float(db))

    def set_decoder(self, dec_id, sub="auto"):
        self.radio.set_decoder(dec_id or "", sub)
        if callable(getattr(self.radio, "remember_run", None)):
            self.radio.remember_run(dec_id or "", sub)


class SatReceiver(Receiver):
    """Receiver 2: the dipole dongle that sleeps between Meteor passes (satrx.SatRx)."""

    def _raw(self):
        s = self.radio.satrx.status()
        live = s.get("live") or {}
        busy = bool(s.get("busy"))
        return {"device": s.get("using") or s.get("device") or "", "running": busy or bool(s.get("ready")),
                "doing": "recording a pass" if busy else ("waiting for the next pass" if s.get("ready") else "not ready"),
                # between passes: the Meteor frequency it waits on, not 0.00000
                "freq": _num(live.get("freq")) or (137900000 if not busy else None), "gain": _num(s.get("gain")),
                "gain_min": _num(s.get("gain_min")), "gain_max": _num(s.get("gain_max")),
                "level": None, "error": s.get("error") or ""}           # it measures SNR, not a level: an SNR read as dB filled the meter

    def set_gain(self, g):
        self.radio.satrx.set_gain(float(g))


class DisconeReceiver(Receiver):
    """Receiver 3: the discone dongle (rx3.Rx3).  Tuning puts it in manual (listen) mode."""
    can_tune = True

    def _raw(self):
        s = self.radio.rx3.status()
        mode = s.get("mode") or ""
        freq = s.get("m_freq") if s.get("manual") else (s.get("scan_freq") if mode == "scan" else None)
        if freq is None and mode == "adsb":
            freq = 1090000000                         # ADS-B job: show 1090 MHz, not 0.00000
        return {"device": s.get("device") or "", "running": bool(s.get("running")),
                "doing": s.get("detail") or s.get("doing") or "", "freq": _num(freq),
                "mode": (s.get("m_mode") if s.get("manual") else mode) or "",
                "gain": _num(s.get("m_gain") if s.get("manual") else s.get("gain")), "gain_min": 0.0, "gain_max": 50.0,
                "squelch": _num(s.get("scan_sq") if mode == "scan" else s.get("m_squelch")),
                "level": _num(next((s[k] for k in ("m_meter", "m_level") if s.get("manual") and s.get(k) is not None), s.get("level"))),
                "rds": s.get("rds"),
                "error": s.get("error") or "", "decoder": s.get("decoder") or (mode if mode in ("adsb", "vdl2") else ""),
                "decoder_sub": s.get("decoder_sub") or ""}

    def set_decoder(self, dec_id, sub="auto"):
        """Decoders on the discone: ADS-B and VDL2 are its built-in jobs, the rest run on its own decoder manager."""
        from .rx3 import DISCONE_DECODERS
        rx = self.radio.rx3
        if not dec_id or dec_id == "off":
            rx.decoder_off()
            if rx.status().get("job") in ("adsb", "vdl2"):
                rx.configure(job="adsb")      # "auto" was the removed 406 job
        elif dec_id in ("adsb", "vdl2"):
            from .rx3 import discone_skips_adsb
            if dec_id == "adsb" and discone_skips_adsb(getattr(self.radio, "s", None) or {}):
                raise NotImplementedError("ADS-B is set to run on the RSP2 or its own dongle - change that on the ADS-B tab (Receiver)")
            rx.decoder_stop()
            rx.manual_on(False)
            rx.configure(job=dec_id)
        elif dec_id in DISCONE_DECODERS:
            rx.decoder_start(dec_id, sub)
        else:
            raise NotImplementedError(f"{dec_id} runs on the L-band receiver - switch RX to L-band to start it")

    def tune(self, freq, mode=None):
        f = int(freq)
        mh = getattr(self.radio.rx3, "_min_hz", None)
        lo = mh() if mh else 24e6                     # 0.5 MHz on an RTL-SDR Blog V4, 24 MHz on other dongles
        if not lo <= f <= 1766e6:                     # say so on screen - it used to be refused with no word
            raise ValueError(f"{f / 1e6:.4f} MHz is outside what the discone dongle can tune ({lo / 1e6:g}–1766 MHz)")
        self.radio.rx3.manual_tune(freq=f, mode=mode)

    def set_gain(self, g):
        self.radio.rx3.set_live_gain(g)               # was manual_set only: during a job the knob changed nothing and snapped back

    def set_squelch(self, db):
        rx = self.radio.rx3
        if rx.status().get("mode") == "scan":
            rx.configure(scan_sq=float(db))
        else:
            rx.manual_set(squelch=float(db))


class StdcReceiver(Receiver):
    """Receiver 4: the spare dongle on the L-band patch, running STD-C all the time (lbandrx.LbandRx)."""
    can_tune = True

    def _raw(self):
        s = self.radio.rx4.status()
        return {"device": s.get("device") or "", "running": bool(s.get("running")), "doing": s.get("doing") or "",
                "freq": _num(s.get("freq")), "mode": "DIG25", "gain": _num(s.get("gain")), "gain_min": 0.0,
                # the channel level in dB like the other receivers - it sent the SNR, so 0 dB SNR showed as a full signal
                # bar at 0 dB with the gain at 0 and nothing heard (14 Dec)
                "gain_max": 50.0, "level": _num(s.get("level")), "snr": _num(s.get("snr")),
                "locked": s.get("locked"), "error": s.get("error") or "", "decoder": "aero" if s.get("running") else ""}

    def tune(self, freq, mode=None):
        self.radio.rx4.screen_tune(int(freq))

    def set_gain(self, g):
        self.radio.rx4.configure(gain=float(g))

    def set_decoder(self, dec_id, sub="auto"):
        raise NotImplementedError("Receiver 4 only runs STD-C - switch RX to L-band or Discone for other decoders")

    def set_bandwidth(self, bw):
        self.radio.rx4.configure(bw=int(bw or 0))


def _calm(rate):
    """A message rate to read, not a flickering decimal: 831.6 -> 830, 47.3 -> 47."""
    r = float(rate or 0)
    return int(round(r, -1)) if r >= 100 else int(round(r))


class AdsbReceiver(Receiver):
    """Receiver 5: the spare dongle on the 1080-1090 MHz aerial, running ADS-B all the time (adsbrx.AdsbRx)."""
    can_tune = False

    def _raw(self):
        s = self.radio.rx5.status()
        run = bool(s.get("running"))
        n = s.get("aircraft")
        if run:
            doing = "ADS-B 1090 MHz"
            if n is not None:
                doing = "%s aircraft \u00b7 %s msg/s" % (n, _calm(s.get("rate")))
                if s.get("max_range"):
                    doing += " \u00b7 max %s NM" % s.get("max_range")
        else:
            doing = ""
        return {"device": s.get("device") or "", "running": run, "doing": doing,
                "freq": 1090000000.0, "mode": "ADSB", "gain": _num(s.get("gain")), "gain_min": 0.0,
                "gain_max": 50.0, "level": _num(s.get("level")),
                "locked": (True if (run and n) else None), "error": s.get("error") or "",
                "decoder": "adsb" if run else ""}

    def tune(self, freq, mode=None):
        raise NotImplementedError("The ADS-B dongle is fixed on 1090 MHz")

    def set_gain(self, g):
        self.radio.rx5.configure(gain=float(g))

    def set_decoder(self, dec_id, sub="auto"):
        raise NotImplementedError("Receiver 5 only runs ADS-B")


class ReceiverHub:
    """Holds the receivers in a fixed order and answers for all of them."""

    def __init__(self, radio):
        self.radio = radio
        self._rx = {"lband": MainReceiver(radio, "lband"),
                    "meteor": SatReceiver(radio, "meteor"),
                    "discone": DisconeReceiver(radio, "discone"),
                    "stdc": StdcReceiver(radio, "stdc"),
                    "adsb": AdsbReceiver(radio, "adsb")}

    def ids(self):
        return list(ORDER)

    def get(self, rid):
        if rid not in self._rx:
            raise KeyError(f"no receiver called {rid!r}")
        return self._rx[rid]

    def list(self):
        # Receivers 4 and 5 only appear once they are switched on in Settings (most setups have three receivers)
        def shown(i):
            if i == "stdc":
                return getattr(self.radio, "rx4", None) is not None and self.radio.rx4.cfg()["enabled"]
            if i == "adsb":
                return getattr(self.radio, "rx5", None) is not None and self.radio.rx5.cfg()["enabled"]
            return True
        return [self._rx[i].status() for i in ORDER if shown(i)]

    def command(self, rid, action, **kw):
        """Run one action on one receiver; returns (ok, message)."""
        try:
            rx = self.get(rid)
            if action == "tune":
                rx.tune(kw["freq"], kw.get("mode"))
            elif action == "gain":
                rx.set_gain(kw["value"])
            elif action == "squelch":
                rx.set_squelch(kw["value"])
            elif action == "decoder":
                rx.set_decoder(kw.get("value") or "", kw.get("sub") or "auto")
            elif action == "record":
                if rid != "discone":
                    raise NotImplementedError("REC on this receiver is not available")
                self.radio.rx3.record(bool(kw.get("value")))
            elif action == "bandwidth":
                if rid == "stdc":
                    rx.set_bandwidth(int(kw.get("value") or 0))
                elif rid == "discone":
                    self.radio.rx3.set_bandwidth(int(kw.get("value") or 0))
                else:
                    raise NotImplementedError("The bandwidth filter on this receiver is not available")
            elif action in ("skip", "lockout"):
                if rid != "discone":
                    raise NotImplementedError("SKIP / L/O on this receiver: use the RSP2's scanner")
                self.radio.rx3.scan_request(action)
            else:
                return False, f"unknown action {action!r}"
            return True, ""
        except (KeyError, NotImplementedError, ValueError, TypeError) as e:
            return False, str(e)


# ---------------------------------------------------------------- streams (stage 1b)
# The old binary frames each had their own type number per receiver (1 main spectrum, 3 Rx2, 4 Rx3,
# 2 main audio, 5 Rx3 audio).  New screens ask for ONE receiver with rx_view and get one format:
#   type 6  spectrum:  <B B d d d> (6, receiver index, centre Hz, sample rate, tuned Hz) + data
#   type 7  audio:     <B B>       (7, receiver index) + 16-bit PCM
STREAMS = {"spectrum": ("lband", "spec"), "satspec": ("meteor", "spec"), "spectrum3": ("discone", "spec"),
           "spectrum4": ("stdc", "spec"), "spectrum5": ("adsb", "spec"),
           "audio": ("lband", "audio"), "audio3": ("discone", "audio")}


def rx_index(rid):
    return ORDER.index(rid)


def fine_frame(rid, payload, bins):
    """Type 8: a normal row and the fine row of the receiver a screen is viewing, in one frame.
    <B B d d d I> (8, receiver index, centre, sample rate, tuned Hz, bytes in the normal row) + normal row + fine row"""
    d = payload["data"]
    return (struct.pack("<BBdddI", 8, rx_index(rid), payload["center"], payload["fs"], payload["freq"], len(d))
            + d + pool_max(payload["fine"], bins))


def tagged(kind, payload):
    """An old stream event -> (receiver id, 'spec'|'audio', frame bytes), or None if it is not a stream."""
    if kind not in STREAMS:
        return None
    rid, what = STREAMS[kind]
    i = rx_index(rid)
    if what == "spec":
        return rid, what, struct.pack("<BBddd", 6, i, payload["center"], payload["fs"], payload["freq"]) + payload["data"]
    return rid, what, struct.pack("<BB", 7, i) + payload
