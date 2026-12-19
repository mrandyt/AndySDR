"""Zombie satellites: old, "dead" spacecraft whose transmitters still switch on (usually when their solar panels see the sun).

AndySDR keeps a list of the ones amateurs have recently heard (frequencies from the March 2026 monitoring list at
emitters.space, Melbourne, plus AO-7), works out when each is above your horizon, tunes the discone to the
Doppler-corrected frequency and keeps following it, and watches the spectrum for a carrier at that frequency.

What you hear is mostly an unmodulated carrier (a steady whistle that glides in pitch as the satellite moves),
sometimes telemetry or tones.  These signals are weak (~50 mW from a low orbit): hearing one is a catch, not a given.
"""
import json
import logging
import os
import threading
import time

import numpy as np

from . import satpass
from .config import data_dir

log = logging.getLogger("andysdr.zombie")

# id, name, NORAD number, list of (Hz, label, mode), what it is
CATALOGUE = [
    {"id": "ao7", "name": "AO-7 (OSCAR 7)", "norad": 7530, "year": 1974, "sun": True,
     "freqs": [(145972000, "Mode B beacon (CW telemetry)", "CW"), (145950000, "Mode B transponder (listen for QSOs)", "USB")],
     "what": "A radio-amateur satellite launched in 1974 and declared dead in 1981. In 2002 a shorted battery failed open "
             "and it woke up: it now runs on sunlight alone and swaps between Mode A and Mode B about every day. In Mode B "
             "its transponder repeats radio amateurs' voice and Morse conversations on 145.925-145.975 MHz (tune USB). The "
             "beacon is slow Morse-style telemetry; lists give it as 145.972 or 145.9775 MHz. The strongest and most "
             "reliable zombie."},
    {"id": "transit5b5", "name": "Transit 5B-5", "norad": 965, "year": 1964, "sun": True,
     "freqs": [(136653000, "Telemetry (FM/PM)", "NFM")],
     "what": "A US Navy navigation satellite from December 1964, reported as the oldest satellite still transmitting. It "
             "sends telemetry on about 136.65 MHz whenever the sun shines on it; it sounds like a rough, wobbling "
             "warble or a steady tone. The old 150 and 400 MHz Transit beacons have been reported too."},
    {"id": "solrad7b", "name": "SOLRAD 7B", "norad": 1291, "year": 1965, "sun": False,
     "freqs": [(136800000, "Telemetry (FM / AM subcarriers)", "NFM")],
     "what": "A 1965 solar-radiation satellite. Its telemetry is still heard on 136.80 MHz as a signal carrying several "
             "tone subcarriers."},
    {"id": "alouette2", "name": "Alouette 2", "norad": 1804, "year": 1965, "sun": False,
     "freqs": [(136980000, "CW tracking beacon (carrier only)", "CW")],
     "what": "Canada's 1965 ionosphere satellite. Only its 136.98 MHz tracking beacon is on: a steady carrier with no "
             "modulation, heard as a whistle that glides through the pass."},
    {"id": "ers15", "name": "ERS-15", "norad": 2411, "year": 1966, "sun": False,
     "freqs": [(136440000, "Carrier (1300 Hz tone subcarrier)", "CW")],
     "what": "A 1966 US research satellite. A carrier on 136.44 MHz with a 1300 Hz tone on it."},
    {"id": "isis1", "name": "ISIS 1", "norad": 3669, "year": 1969, "sun": False,
     "freqs": [(136410000, "Carrier only", "CW")],
     "what": "A Canadian / US ionosphere satellite from 1969. A bare carrier on 136.41 MHz."},
    {"id": "ers20", "name": "ERS-20", "norad": 2768, "year": 1967, "sun": True,
     "freqs": [(136260000, "Tone-modulated carrier (910 Hz)", "NFM")],
     "what": "A 1967 US research satellite. Heard on 136.26 MHz with a 910 Hz tone, but only in windows: roughly 12 "
             "hours over 3-4 weeks, then nothing for about 7 weeks."},
    {"id": "s694", "name": "S69-4 (POPPY)", "norad": 4237, "year": None, "sun": False,
     "freqs": [(137410000, "Carrier only", "CW")],
     "what": "A US Navy POPPY satellite (its catalogue name is wrong). A bare carrier on 137.41 MHz."},
    {"id": "timation2", "name": "Timation II", "norad": 4256, "year": None, "sun": False,
     "freqs": [(137383000, "Telemetry (FM / AM)", "NFM")],
     "what": "An old US Navy Timation navigation-test satellite, heard on 137.383 MHz."},
    {"id": "shinsei", "name": "Shinsei (MS-F2)", "norad": 5485, "year": None, "sun": True,
     "freqs": [(136695000, "Carrier (daylight only)", "CW")],
     "what": "An old Japanese scientific satellite. A bare carrier on 136.695 MHz, heard in daylight only."},
    {"id": "noss", "name": "NOSS / POPPY", "norad": 5680, "year": None, "sun": False,
     "freqs": [(137080000, "Carrier only", "CW")],
     "what": "A US Navy ocean-surveillance (POPPY) satellite. A bare carrier on 137.08 MHz."},
    {"id": "oxp1", "name": "OXP-1", "norad": 22491, "year": None, "sun": True,
     "freqs": [(137050000, "Data (PCM / PSK)", "DIG25")],
     "what": "An old US experimental satellite. Digital data on 137.05 MHz, not on every sunlit pass and never in "
             "eclipse."},
]
BY_ID = {z["id"]: z for z in CATALOGUE}
MIN_EL = 5.0
LOOK_H = 24
SESSION_S = 25 * 60                  # a listening session ends by itself after this
HIT_DB = 6.0                         # a carrier this far above the noise is "possible"
HIT_OFF = 2500.0                     # ... if it is within this many Hz of where the orbit says it should be


class ZombieSats:
    def __init__(self, settings, planner, emit, rx3_fn, radio_fn=None):
        self.s = settings
        self.planner = planner               # the scheduler's SatPlanner: orbits, observer, TLE cache
        self.emit = emit
        self.rx3_fn = rx3_fn
        self.radio_fn = radio_fn            # the main Radio (the RSP2); None in the tests that only use the dongle
        self.lock = threading.RLock()
        self.passes = {}                     # id -> (computed_at, key, [pass])
        self._calc_busy = False
        self._calc_t = 0.0
        self._calc_obs = None
        self._tle_busy = False
        self._tle_try = 0.0
        self.fetch_n = self.fetch_total = 0
        self.session = None                  # {"id", "i", "t0", "until", "freq", "mode", "was_manual"}
        self.stop_flag = threading.Event()
        self.path = os.path.join(data_dir(), "zombie_heard.json")
        self.heard = {}                      # id -> {"n", "last", "best", "off"}
        self.recent = []                     # newest first, last 60
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                d = json.load(f)
            self.heard, self.recent = d.get("heard", {}), d.get("recent", [])
        except (OSError, ValueError):
            pass
        self._acc = None
        self._probe_t = 0.0
        self._streak = 0
        self._last_hit = {}
        self.live = {"db": None, "off": None}

    # ------------------------------------------------------------------ orbits
    def _tle_wanted(self):
        return [z["norad"] for z in CATALOGUE if self.planner.tle_age(z["norad"]) is None or self.planner.tle_age(z["norad"]) > satpass.TLE_MAX_AGE]

    def _fetch_one(self, n):
        """One orbit download with a hard 20 s limit (a stuck DNS lookup cannot be timed out by urllib). -> (ok, why)"""
        box = {}

        def go():
            try:
                box["t"] = self.planner.fetch(satpass.TLE_URL % n)
            except Exception as e:                               # noqa: BLE001 - offline, blocked ...
                box["e"] = e
        th = threading.Thread(target=go, name="zombie-fetch", daemon=True)
        th.start()
        th.join(20)
        if th.is_alive():
            return False, "CelesTrak did not answer within 20 s"
        if "e" in box:
            return False, f"{type(box['e']).__name__}: {box['e']}"
        txt = box.get("t") or ""
        t = satpass.parse_tle(txt)
        if not t:
            return False, f"no orbit for NORAD {n} (CelesTrak said: {' '.join(txt.split())[:80] or 'nothing'})"
        with self.planner.lock:
            self.planner.tle[str(n)] = {"l1": t[0], "l2": t[1], "t": time.time()}
        return True, ""

    def refresh_tles(self, force=False):
        """Download missing / old orbits. At most one try every 15 minutes by itself (CelesTrak blocks addresses that
        ask too often), or every 30 s when the button is pressed."""
        now = time.time()
        if self._tle_busy or now - self._tle_try < (30 if force else 900):
            return
        want = [z["norad"] for z in CATALOGUE] if force else self._tle_wanted()
        if not want:
            return
        self._tle_try = now
        self._tle_busy = True
        self.fetch_n, self.fetch_total = 0, len(want)

        def run():
            first = ""
            try:
                for n in want:
                    ok, why = self._fetch_one(n)
                    self.fetch_n += 1
                    if not ok:
                        log.warning("zombie orbit %s: %s", n, why)
                        first = first or why
                    self._emit()
                    if self.fetch_n < len(want):
                        time.sleep(0.8)
                try:
                    with open(self.planner.path + ".tmp", "w", encoding="utf-8") as f:
                        json.dump(self.planner.tle, f)
                    os.replace(self.planner.path + ".tmp", self.planner.path)
                except OSError:
                    pass
                self._calc_t = 0.0                                # new orbits: work the passes out again
                self.err = first
            except Exception as e:                               # noqa: BLE001
                log.exception("zombie orbits")
                self.err = f"orbit download failed: {e}"
            finally:
                self._tle_busy = False
                self._emit()
        threading.Thread(target=run, name="zombie-tle", daemon=True).start()

    err = ""

    def _calc_passes(self, now):
        """Passes for every zombie in the next 24 h, worked out in a thread (a few seconds of sgp4)."""
        obs = self.planner.observer()
        if self._calc_busy or not obs or not satpass.HAVE_SGP4:
            return
        self._calc_busy = True
        self._calc_t, self._calc_obs = now, obs

        def run():
            try:
                for z in CATALOGUE:
                    sat = self.planner.satrec(z["norad"])
                    if sat is None:
                        continue
                    try:
                        ps = satpass.find_passes(sat, obs[0], obs[1], obs[2], now - 300, LOOK_H, MIN_EL, step=45)
                    except Exception:                            # noqa: BLE001
                        log.exception("zombie passes %s", z["id"])
                        ps = []
                    self.passes[z["id"]] = (time.time(), obs, [p for p in ps if p["los"] > now])
                self._emit()
            finally:
                self._calc_busy = False
        threading.Thread(target=run, name="zombie-passes", daemon=True).start()

    # ------------------------------------------------------------------ status for the screen
    def status(self, now=None):
        now = now or time.time()
        obs = self.planner.observer()
        out = {"t": now, "have_sgp4": satpass.HAVE_SGP4, "observer": list(obs[:2]) if obs else None, "err": self.err,
               "fetching": self._tle_busy, "fetch": [self.fetch_n, self.fetch_total], "calculating": self._calc_busy, "sats": [], "recent": self.recent[:30],
               "session": self._session_info(now), "rx": "dongle" if self.s.get("rsp2_hf_only") else (self.s.get("zombie_rx") or "rsp2"), "live": dict(self.live)}
        if obs and not self._calc_busy and (obs != self._calc_obs or now - self._calc_t > 600) \
                and any(str(z["norad"]) in self.planner.tle for z in CATALOGUE):
            self._calc_passes(now)
        for z in CATALOGUE:
            sat = self.planner.satrec(z["norad"]) if obs else None
            row = {"id": z["id"], "name": z["name"], "norad": z["norad"], "year": z["year"], "sun": z["sun"], "what": z["what"],
                   "freqs": [{"hz": f, "label": lab, "mode": m} for f, lab, m in z["freqs"]],
                   "has_orbit": self.planner.tle_age(z["norad"]) is not None, "heard": self.heard.get(z["id"])}
            if sat is not None and obs:
                la = satpass.look_angles(sat, obs[0], obs[1], obs[2], now)
                if la:
                    row.update(el=round(la[0], 1), az=round(la[1]), rng=round(la[2]))
                    row["dop"] = [satpass.doppler_freq(sat, obs[0], obs[1], obs[2], now, f) for f, _l, _m in z["freqs"]]
                ps = self.passes.get(z["id"])
                if ps:
                    row["passes"] = [{"aos": round(p["aos"]), "los": round(p["los"]), "max_el": round(p["max_el"]), "az_aos": round(p.get("az_aos", 0)),
                                      "az_los": round(p.get("az_los", 0))} for p in ps[2][:4]]
            out["sats"].append(row)
        return out

    def _emit(self):
        try:
            self.emit("zombie", self.status())
        except Exception:                                        # noqa: BLE001
            pass

    # ------------------------------------------------------------------ listening
    @property
    def active(self):
        return self.session is not None

    def _session_info(self, now):
        s = self.session
        if not s:
            return None
        return {"id": s["id"], "i": s["i"], "freq": s["freq"], "mode": s["mode"], "via": s["via"], "left": max(0, round(s["until"] - now)),
                "name": BY_ID[s["id"]]["name"]}

    def listen(self, sid, i=0, rx="rsp2"):
        """Tune a receiver to a zombie and follow its Doppler shift. rx = "rsp2" (the RSP2 with the discone on it) or
        "dongle" (the discone's own RTL-SDR dongle, Receiver 3). Returns (ok, text)."""
        z = BY_ID.get(sid)
        if not z:
            return False, "unknown satellite"
        via = "dongle" if rx == "dongle" else "rsp2"
        radio = self.radio_fn() if self.radio_fn else None
        dongle = self.rx3_fn()
        if via == "dongle":
            if dongle is None or not dongle.cfg()["enabled"]:
                return False, "The discone dongle is switched off - turn it on in DISCONE DETAILS (tick On), or choose the RSP2 instead."
        elif radio is None or getattr(radio, "dev", None) is None:
            return False, "The RSP2 is not running."
        obs = self.planner.observer()
        sat = self.planner.satrec(z["norad"]) if obs else None
        i = max(0, min(int(i or 0), len(z["freqs"]) - 1))
        hz, label, mode = z["freqs"][i]
        if sat is None:
            self.refresh_tles()
            return False, ("Set your position first (the ADS-B tab, or the boxes above), and wait a moment for the orbit download"
                           if not obs else "The orbit for this satellite has not been downloaded yet - press Refresh orbits and try again in a minute.")
        self.stop(quiet=True)
        bias = 1000 if mode == "CW" else 0              # a bare carrier: tune 1 kHz low so it is heard as a 1 kHz whistle on either side
        if mode == "CW":
            mode = "USB"
        now = time.time()
        f0 = satpass.doppler_freq(sat, obs[0], obs[1], obs[2], now, hz)
        s = {"id": sid, "i": i, "t0": now, "until": now + SESSION_S, "freq": f0, "nominal": hz, "mode": mode, "bias": bias,
             "via": via, "norad": z["norad"], "was_manual": False}
        if via == "dongle":
            s["was_manual"] = bool(dongle.manual)
            dongle.manual_on(True)
            dongle.manual_tune(freq=f0 - bias, mode=mode)
            try:
                dongle.manual_set(audio=True)
            except Exception:                                    # noqa: BLE001
                pass
        else:
            if getattr(radio.decoders, "active", None):
                radio.set_decoder(None)                          # an AIS / ADS-B / HFDL decoder would keep the RSP2 busy
            radio.set_frequency(int(f0 - bias), mode)
        self.stop_flag.clear()
        self._acc, self._streak = None, 0
        self.live = {"db": None, "off": None}
        self.session = s
        threading.Thread(target=self._follow, name="zombie-follow", daemon=True).start()
        self._emit()
        la = satpass.look_angles(sat, obs[0], obs[1], obs[2], now)
        up = f"above your horizon now ({la[0]:.0f} degrees)" if la and la[0] > 0 else "NOT above your horizon right now - it will be heard only during its pass"
        who = "the RSP2" if via == "rsp2" else "the discone dongle"
        return True, f"Listening on {who} for {z['name']} on {hz / 1e6:.4f} MHz ({label}), {up}. Following its Doppler shift."

    def _follow(self):
        s = self.session
        last = None
        while s is self.session and not self.stop_flag.wait(1.5):
            obs = self.planner.observer()
            sat = self.planner.satrec(s["norad"])
            if not obs or sat is None or time.time() > s["until"]:
                break
            f = satpass.doppler_freq(sat, obs[0], obs[1], obs[2], time.time(), s["nominal"])
            s["freq"] = f
            try:
                if s["via"] == "dongle":
                    rx = self.rx3_fn()
                    if rx is None or not rx.manual:              # you took the discone dongle over: let go
                        break
                    rx.manual_tune(freq=f - s["bias"])
                else:
                    radio = self.radio_fn()
                    if radio is None or getattr(radio, "dev", None) is None:
                        break
                    if last is not None and abs(radio.freq - last) > 3000:
                        break                                    # you tuned the RSP2 yourself: let go
                    last = int(f - s["bias"])
                    radio.set_frequency(last)
            except Exception:                                    # noqa: BLE001
                log.exception("zombie retune")
            self._emit()
        if s is self.session:
            self.stop(quiet=True)

    def stop(self, quiet=False):
        s = self.session
        if not s:
            return
        self.session = None
        self.stop_flag.set()
        if s["via"] == "dongle":
            rx = self.rx3_fn()
            if rx is not None and not s.get("was_manual"):
                try:
                    rx.manual_on(False)
                except Exception:                                # noqa: BLE001
                    pass
        if not quiet:
            self._emit()

    # ------------------------------------------------------------------ carrier detector (called by the discone, ~20 times a second)
    def probe(self, db, center, fs, freq):
        s = self.session
        if s is None or db is None:
            return
        n = len(db)
        if n < 256:
            return
        a = np.asarray(db, np.float32)
        self._acc = a.copy() if self._acc is None or len(self._acc) != n else 0.12 * a + 0.88 * self._acc
        now = time.time()
        if now - self._probe_t < 1.0:
            return
        self._probe_t = now
        acc = self._acc
        hz_bin = fs / n
        idx = lambda f: int(round((f - center) / hz_bin)) + n // 2          # noqa: E731
        lo, hi = idx(freq - 6000), idx(freq + 6000)
        if lo < 2 or hi >= n - 2 or hi <= lo:
            return
        win = acc[lo:hi + 1]
        k = int(np.argmax(win))
        pk = float(win[k])
        c0 = n // 2
        mask = np.ones(n, bool)
        mask[max(0, lo - 40):min(n, hi + 40)] = False
        mask[max(0, c0 - 12):c0 + 13] = False                              # the dongle's own spike
        mask[:8] = mask[-8:] = False
        floor = float(np.median(acc[mask])) if mask.any() else float(np.median(acc))
        off = (lo + k - n // 2) * hz_bin + center - s["freq"]
        snr = pk - floor
        self.live = {"db": round(snr, 1), "off": round(off)}
        if snr >= HIT_DB and abs(off) <= HIT_OFF:
            self._streak += 1
        else:
            self._streak = 0
        if self._streak >= 3 and now - self._last_hit.get(s["id"], 0) > 60:
            self._last_hit[s["id"]] = now
            self._record(s, snr, off)

    def _record(self, s, snr, off):
        z = BY_ID[s["id"]]
        h = self.heard.setdefault(s["id"], {"n": 0, "best": 0.0})
        h["n"] += 1
        h["last"] = round(time.time())
        h["best"] = round(max(h.get("best", 0.0), snr), 1)
        h["off"] = round(off)
        row = {"t": round(time.time()), "id": s["id"], "name": z["name"], "freq": round(s["nominal"] / 1e6, 4), "db": round(snr, 1), "off": round(off)}
        self.recent.insert(0, row)
        del self.recent[60:]
        try:
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump({"heard": self.heard, "recent": self.recent}, f)
        except OSError:
            pass
        try:
            self.emit("decoder", {"t": time.strftime("%H:%M:%S"), "decoder": "zombie",
                                  "text": f"ZOMBIE: possible carrier from {z['name']} on {row['freq']} MHz, {snr:.0f} dB above the noise "
                                          f"({off:+.0f} Hz from the predicted Doppler)"})
        except Exception:                                        # noqa: BLE001
            pass
        self._emit()

    def clear(self):
        self.heard, self.recent = {}, []
        try:
            os.remove(self.path)
        except OSError:
            pass
        self._emit()
