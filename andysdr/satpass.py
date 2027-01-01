"""Satellite pass prediction and automatic capture planning (ISS SSTV, Meteor-M LRPT, GOES HRIT).

* orbits come from CelesTrak TLEs (cached in %APPDATA%\\AndySDR\\tle_cache.json, refreshed every 12 h)
* SGP4/SDP4 (the `sgp4` package) gives the position; passes above your minimum elevation are found
  for the next 48 h and handed to the Scheduler, which tunes the radio and starts the decoder at
  acquisition of signal and stops it at loss of signal.
* geostationary satellites (GOES) never "pass": they are either above your horizon (captured in
  one-hour blocks, repeating) or they are not (and AndySDR says so instead of recording noise).
"""
import json
import logging
import math
import os
import threading
import time
import urllib.request

from .config import data_dir

log = logging.getLogger("andysdr.satpass")

try:                                   # pure python/C wheel; optional so the rest of the program still works
    from sgp4.api import Satrec, WGS72, jday
    HAVE_SGP4 = True
except Exception:                      # noqa: BLE001
    HAVE_SGP4 = False

TLE_URL = "https://celestrak.org/NORAD/elements/gp.php?CATNR=%d&FORMAT=TLE"
TLE_MAX_AGE = 12 * 3600
LOOKAHEAD = 96 * 3600
GEO_BLOCK = 3600

# id -> definition.  `freqs` are the selectable downlinks (Hz); the first is the default.
SATELLITES = {
    "iss": {"name": "ISS SSTV (ARISS)", "norad": 25544, "kind": "leo", "action": "sstv", "mode": "NFM",
            "freqs": [437550000, 145800000], "min_el": 10, "lead": 60, "tail": 30,
            "note": "ISS SSTV runs only during ARISS event windows (since 2026 on 437.550 MHz, Robot 36). Tick it on and "
                    "AndySDR finds the events itself: between events it tries only the high passes (45° and up); "
                    "the moment a picture decodes it takes every pass for the next 3 days, and each new picture "
                    "extends that. Set event dates below to override. The discone receives it, and it comes before "
                    "everything else the discone does. Pictures appear in Weather images."},
    "umka": {"name": "UmKA-1 SSTV (RS40S)", "norad": 57172, "kind": "leo", "action": "sstv", "mode": "NFM",
             "freqs": [437625000], "min_el": 20, "lead": 20, "tail": 20,
             "note": "A small Russian school satellite that sends Robot 36 pictures on 437.625 MHz on announced days. On those days "
                     "AndySDR takes every pass; on other days it tries only the high ones (45° and up). "
                     "It takes the discone even while you are using it, and gives it back afterwards. A picture means a session is on: every pass for the next 3 days. The ISS always comes first. "
                     "Pictures appear in Weather images."},
    "iss_aprs": {"name": "ISS packet radio (APRS)", "norad": 25544, "kind": "leo", "action": "data", "mode": "NFM",
                 "freqs": [145825000], "min_el": 10, "lead": 30, "tail": 20,
                 "note": "The ISS digipeater on 145.825 MHz: 1200 baud AX.25 packets from radio amateurs all over Europe, "
                         "relayed from orbit. Works with the discone. Packets show in DECODERS (multimon-ng)."},
    "ao73": {"name": "AO-73 FUNcube-1 (telemetry)", "norad": 39444, "kind": "leo", "action": "funcube", "mode": "DIG",
             "freqs": [145935000], "min_el": 15, "lead": 10, "tail": 10,
             "note": "A 10 cm British satellite sending its temperatures, battery and solar power every 5 seconds: see the SPACE DATA tab. "
                     "The discone receives it: for a pass it pauses its search, aircraft or the channel it was left on, and goes back "
                     "afterwards. It waits while you are tuning the discone yourself, and ISS pictures come first."},
    "canvas": {"name": "CANVAS (lightning satellite packets)", "norad": 68635, "kind": "leo", "action": "satpkt", "mode": "DIG25",
               "freqs": [437250000], "min_el": 20, "lead": 10, "tail": 10,
               "note": "A small satellite of the University of Colorado, launched in April 2026, that measures how lightning's radio waves reach "
                       "space: see the SPACE DATA tab. Its packets are short bursts at 9600 baud and weaker on a discone than AO-73, so high "
                       "passes do best. Like AO-73 it waits while you are tuning the discone, and ISS pictures come first."},
    "meteor_m23": {"name": "Meteor-M N2-3 (LRPT)", "norad": 57166, "kind": "leo", "action": "lrpt", "mode": "DIG25",
                   "freqs": [137900000, 137100000], "min_el": 15, "lead": 30, "tail": 20,
                   "note": "72 kbit/s LRPT, usually 137.900 MHz. Needs SatDump (Help > Decoders)."},
    "meteor_m24": {"name": "Meteor-M N2-4 (LRPT)", "norad": 59051, "kind": "leo", "action": "lrpt", "mode": "DIG25",
                   "freqs": [137900000, 137100000], "min_el": 15, "lead": 30, "tail": 20,
                   "note": "Shares 137.900 / 137.100 MHz with N2-3; if both are up at once only one is decoded. "
                           "Switch the frequency here if its transmitter moves."},
    "metopb": {"name": "Metop-B (AHRPT)", "norad": 38771, "kind": "leo", "action": "metop", "mode": "DIG25",
               "freqs": [1701300000], "min_el": 10, "lead": 30, "tail": 20,
               "note": "1701.3 MHz, about 4.5 MHz wide: needs a tracking 1 m-class dish, an L-band LNA, the 6 or 10 MS/s "
                       "sample rate and SatDump. (The pass is followed for Doppler automatically.)"},
    "metopc": {"name": "Metop-C (AHRPT)", "norad": 43689, "kind": "leo", "action": "metop", "mode": "DIG25",
               "freqs": [1701300000], "min_el": 10, "lead": 30, "tail": 20,
               "note": "Same 1701.3 MHz channel and hardware as Metop-B; if both are overhead at once only one is decoded."},
    "goes19": {"name": "GOES-19 East (HRIT)", "norad": 60133, "kind": "geo", "action": "goes", "mode": "DIG25",
               "freqs": [1694100000], "min_el": 3, "lead": 0, "tail": 0,
               "note": "1694.1 MHz, 927 ksym/s BPSK. Needs a 1 m-class dish, an L-band LNA and a path to the "
                       "satellite (it is at 75.2 W). Needs SatDump."},
    "goes18": {"name": "GOES-18 West (HRIT)", "norad": 51850, "kind": "geo", "action": "goes", "mode": "DIG25",
               "freqs": [1694100000], "min_el": 3, "lead": 0, "tail": 0,
               "note": "1694.1 MHz. Same hardware as GOES-19; the satellite is at 137 W."},
}

# ARISS picture events known ahead (first day, last day; a day either side, as the times are announced late).  Every pass is
# taken in them.  Other events are found by listening (iss_event_seen).
ISS_EVENTS = (("2026-12-30", "2027-01-08"),)     # "Holidays 2026": 31 Dec - 7 Jan, 437.550 MHz, Robot 36, 36 s on / 2 min off
# UmKA-1 (RS40S) picture sessions: AMSAT-F lists 1, 2, 3, 6, 7, 9 and 10 January, another list 1-10 January without gaps
UMKA_EVENTS = (("2027-01-01", "2027-01-10"),)
SSTV_EVENTS = {"iss": ISS_EVENTS, "umka": UMKA_EVENTS}


def sstv_rank(sid, d=None):
    """Who gets the receiver when two are up: 2 = pictures from the ISS, 1 = pictures from another satellite, 0 = anything else."""
    if (d or SATELLITES.get(sid) or {}).get("action") != "sstv":
        return 0
    return 2 if sid == "iss" else 1

_GOES_NOTE_GEO = "Not above your horizon from this location"


# --------------------------------------------------------------------------- geometry
def _gmst(jd):
    t = (jd - 2451545.0) / 36525.0
    g = 280.46061837 + 360.98564736629 * (jd - 2451545.0) + 0.000387933 * t * t - t ** 3 / 38710000.0
    return math.radians(g % 360.0)


def look_angles(sat, lat, lon, alt_m, ts):
    """(elevation deg, azimuth deg, range km) of an sgp4 Satrec seen from the observer at unix time ts."""
    tm = time.gmtime(ts)
    jd, fr = jday(tm.tm_year, tm.tm_mon, tm.tm_mday, tm.tm_hour, tm.tm_min, tm.tm_sec + (ts % 1))
    e, r, _v = sat.sgp4(jd, fr)
    if e:
        return None
    th = _gmst(jd + fr)
    c, s = math.cos(th), math.sin(th)
    x, y, z = c * r[0] + s * r[1], -s * r[0] + c * r[1], r[2]          # TEME -> ECEF (polar motion ignored)
    a, f = 6378.137, 1 / 298.257223563
    la, lo = math.radians(lat), math.radians(lon)
    e2 = f * (2 - f)
    n = a / math.sqrt(1 - e2 * math.sin(la) ** 2)
    h = alt_m / 1000.0
    ox, oy, oz = (n + h) * math.cos(la) * math.cos(lo), (n + h) * math.cos(la) * math.sin(lo), (n * (1 - e2) + h) * math.sin(la)
    dx, dy, dz = x - ox, y - oy, z - oz
    sl, cl, so, co = math.sin(la), math.cos(la), math.sin(lo), math.cos(lo)
    south = sl * co * dx + sl * so * dy - cl * dz
    east = -so * dx + co * dy
    zen = cl * co * dx + cl * so * dy + sl * dz
    rng = math.sqrt(dx * dx + dy * dy + dz * dz)
    el = math.degrees(math.asin(max(-1, min(1, zen / rng))))
    az = math.degrees(math.atan2(east, -south)) % 360
    return el, az, rng


C_KMS = 299792.458


def doppler_freq(sat, lat, lon, alt_m, ts, freq):
    """Frequency (Hz) you must tune to hear a satellite that transmits on `freq` (range-rate Doppler)."""
    a = look_angles(sat, lat, lon, alt_m, ts - 0.5)
    b = look_angles(sat, lat, lon, alt_m, ts + 0.5)
    if not a or not b:
        return freq
    rr = b[2] - a[2]                                   # km/s, positive = moving away
    return int(round(freq * (1 - rr / C_KMS)))


def find_passes(sat, lat, lon, alt_m, start, hours=48, min_el=10.0, step=30):
    """Passes whose peak elevation >= min_el.  Returns [{'aos','los','max_el','tca','az_aos','az_los'}], times unix s.
    AOS/LOS are the moments the satellite crosses `min_el` (that's when the radio should be listening)."""
    out = []
    t = start
    end = start + hours * 3600
    prev = look_angles(sat, lat, lon, alt_m, t)
    cur = None
    while t < end:
        t2 = t + step
        la = look_angles(sat, lat, lon, alt_m, t2)
        if la is None or prev is None:
            prev, t = la, t2
            continue
        up0, up1 = prev[0] >= min_el, la[0] >= min_el
        if up1 and not up0:                                    # rising through min_el: refine
            lo_t, hi_t = t, t2
            for _ in range(8):
                mid = (lo_t + hi_t) / 2
                m = look_angles(sat, lat, lon, alt_m, mid)
                if m and m[0] >= min_el:
                    hi_t = mid
                else:
                    lo_t = mid
            cur = {"aos": hi_t, "max_el": la[0], "tca": t2, "az_aos": look_angles(sat, lat, lon, alt_m, hi_t)[1]}
        elif up0 and cur is None and t == start:               # already in a pass when we started
            cur = {"aos": start, "max_el": prev[0], "tca": start, "az_aos": prev[1]}
        if cur is not None:
            if la[0] > cur["max_el"]:
                cur["max_el"], cur["tca"] = la[0], t2
            if up0 and not up1:                                # setting through min_el
                lo_t, hi_t = t, t2
                for _ in range(8):
                    mid = (lo_t + hi_t) / 2
                    m = look_angles(sat, lat, lon, alt_m, mid)
                    if m and m[0] >= min_el:
                        lo_t = mid
                    else:
                        hi_t = mid
                cur["los"] = lo_t
                cur["az_los"] = look_angles(sat, lat, lon, alt_m, lo_t)[1]
                out.append(cur)
                cur = None
        prev, t = la, t2
    return out


def parse_tle(text):
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    for i in range(len(lines) - 1):
        if lines[i].startswith("1 ") and lines[i + 1].startswith("2 "):
            return lines[i], lines[i + 1]
    return None


# --------------------------------------------------------------------------- planner
def _http_text(url, timeout=10):
    req = urllib.request.Request(url, headers={"User-Agent": "AndySDR (TLE)"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


class SatPlanner:
    def __init__(self, settings, fetch=None, path=None, notify=None):
        self.s = settings
        self.fetch = fetch or _http_text
        self.path = path or os.path.join(data_dir(), "tle_cache.json")
        self.notify = notify or (lambda: None)
        self.lock = threading.RLock()
        self.tle = {}                 # norad(str) -> {"l1","l2","t"}
        self.cache = {}               # sat id -> (key, passes, computed_at)
        self.done = set()
        self.last_error = ""
        self._busy = False
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                self.tle = json.load(f)
        except (OSError, ValueError):
            pass
        self._iss_to_437()
        self._add_umka()

    def _iss_to_437(self):
        """Once (2.3.53, 28 Dec 2026): the ISS sends its pictures on 437.550 MHz now, and Andy wants them before anything else.
        A setup that already had the ISS goes over to it: switched on, every day, following Doppler (10 kHz either way up there)."""
        try:
            if self.s.get("iss_sstv_437"):
                return
            c = dict(self.s.get("sat_auto") or {})
            u = c.get("iss")
            if isinstance(u, dict) and not u.get("hidden"):
                u = {k: v for k, v in u.items() if k not in ("days", "freq")}
                c["iss"] = dict(u, enabled=True, track=True)
                self.s["sat_auto"] = c
                log.info("ISS pictures: switched on - 437.550 MHz, every day, following Doppler")
            self.s["iss_sstv_437"] = True
            self.s.save()
        except Exception:                                        # noqa: BLE001 - never stop AndySDR starting
            log.exception("ISS settings")

    def _add_umka(self):
        """Once (2.3.62, 1 Jan 2027): a setup that records the ISS pictures gets UmKA-1's as well."""
        try:
            if self.s.get("umka_added"):
                return
            c = dict(self.s.get("sat_auto") or {})
            u = c.get("iss")
            if isinstance(u, dict) and u.get("enabled") and "umka" not in c:
                c["umka"] = {"enabled": True, "track": True}
                self.s["sat_auto"] = c
                log.info("UmKA-1 pictures: switched on - 437.625 MHz, after the ISS, following Doppler")
            self.s["umka_added"] = True
            self.s.save()
        except Exception:                                        # noqa: BLE001 - never stop AndySDR starting
            log.exception("UmKA-1 settings")

    # ---- settings
    def cfg(self):
        c = self.s.get("sat_auto") or {}
        out = {}
        for sid, d in SATELLITES.items():
            u = c.get(sid) or {}
            freq = int(u.get("freq") or d["freqs"][0])
            out[sid] = {"enabled": bool(u.get("enabled", False)), "freq": freq,
                        "min_el": float(u.get("min_el") if u.get("min_el") not in (None, "") else d["min_el"]),
                        "track": bool(u.get("track", True)),
                        "gain_mode": u.get("gain_mode") if u.get("gain_mode") in ("knob", "fixed", "auto") else "knob",
                        "gain": (float(u["gain"]) if u.get("gain") not in (None, "") else None),
                        "from": str(u.get("from") or ""), "to": str(u.get("to") or ""),
                        "days": sorted({int(x) for x in (u.get("days") or []) if str(x).isdigit() and 0 <= int(x) <= 6}),
                        "hidden": bool(u.get("hidden", False)),
                        # None = follow the "use both receivers" setting on the Receiver 2 screen; True/False = chosen for this satellite
                        "both": (bool(u["both"]) if isinstance(u.get("both"), bool) else None)}
        return out

    def set_cfg(self, sid, **kw):
        if sid not in SATELLITES:
            return
        c = dict(self.s.get("sat_auto") or {})
        u = dict(c.get(sid) or {})
        for k in ("enabled", "freq", "min_el", "from", "to", "days", "track", "gain_mode", "gain", "hidden", "both"):
            if k in kw:
                u[k] = kw[k]
        if u.get("hidden"):
            u["enabled"] = False              # a removed satellite never records
        c[sid] = u
        self.s["sat_auto"] = c
        self.s.save()
        self.cache.pop(sid, None)

    def observer(self):
        """(lat, lon, alt_m) – its own setting, else the ADS-B position."""
        for a, b in (("obs_lat", "obs_lon"), ("adsb_lat", "adsb_lon")):
            try:
                la, lo = self.s.get(a), self.s.get(b)
                if la in (None, "") or lo in (None, ""):
                    continue
                la, lo = float(la), float(lo)
                if -90 <= la <= 90 and -180 <= lo <= 180:
                    return la, lo, float(self.s.get("obs_alt") or 30)
            except (TypeError, ValueError):
                pass
        return None

    def set_observer(self, lat, lon, alt=None):
        try:
            la, lo = float(lat), float(lon)
            if not (-90 <= la <= 90 and -180 <= lo <= 180):
                raise ValueError
        except (TypeError, ValueError):
            return False
        self.s["obs_lat"], self.s["obs_lon"] = round(la, 5), round(lo, 5)
        if alt not in (None, ""):
            try:
                self.s["obs_alt"] = float(alt)
            except ValueError:
                pass
        self.s.save()
        self.cache.clear()
        return True

    # ---- TLEs
    def tle_age(self, norad):
        e = self.tle.get(str(norad))
        return time.time() - e["t"] if e else None

    def refresh_tles(self, force=False, sync=False):
        """Download missing / old TLEs for the satellites the user switched on (in a thread unless sync)."""
        if self._busy:
            return
        cfg = self.cfg()
        want = [d["norad"] for sid, d in SATELLITES.items() if force or cfg[sid]["enabled"]]
        want = [n for n in want if force or self.tle_age(n) is None or self.tle_age(n) > TLE_MAX_AGE]
        if not want:
            return

        def run():
            self._busy = True
            try:
                for n in want:
                    try:
                        t = parse_tle(self.fetch(TLE_URL % n))
                        if t:
                            with self.lock:
                                self.tle[str(n)] = {"l1": t[0], "l2": t[1], "t": time.time()}
                            self.last_error = ""
                        else:
                            self.last_error = f"CelesTrak had no data for {n}"
                    except Exception as e:                       # noqa: BLE001 – offline etc.
                        self.last_error = f"TLE download failed: {e}"
                try:
                    with open(self.path + ".tmp", "w", encoding="utf-8") as f:
                        json.dump(self.tle, f)
                    os.replace(self.path + ".tmp", self.path)
                except OSError:
                    pass
                self.cache.clear()
            finally:
                self._busy = False
                self.notify()
        if sync:
            run()
        else:
            threading.Thread(target=run, name="tle", daemon=True).start()

    def satrec(self, norad):
        e = self.tle.get(str(norad))
        if not e or not HAVE_SGP4:
            return None
        try:
            return Satrec.twoline2rv(e["l1"], e["l2"], WGS72)
        except Exception:                                        # noqa: BLE001
            return None

    # ---- passes
    def passes(self, sid, now=None):
        """Upcoming passes (next 4 days) for a satellite using the user's settings."""
        now = now or time.time()
        obs = self.observer()
        d = SATELLITES[sid]
        c = self.cfg()[sid]
        sat = self.satrec(d["norad"])
        if not obs or sat is None:
            return []
        key = (obs, c["min_el"], self.tle[str(d["norad"])]["t"], int(now // 600))
        hit = self.cache.get(sid)
        if hit and hit[0] == key:
            return hit[1]
        if d["kind"] == "geo":
            la = look_angles(sat, obs[0], obs[1], obs[2], now)
            ps = []
            if la and la[0] >= c["min_el"]:
                ps = [{"aos": now, "los": now + GEO_BLOCK, "max_el": la[0], "tca": now, "az_aos": la[1], "az_los": la[1], "geo": True}]
            self.cache[sid] = (key, ps)
            return ps
        ps = find_passes(sat, obs[0], obs[1], obs[2], now - 600, LOOKAHEAD // 3600, c["min_el"])
        ps = [p for p in ps if p["los"] > now]
        self.cache[sid] = (key, ps)
        return ps

    def tuned_freq(self, sid, now=None):
        """Doppler-corrected frequency for a satellite right now (nominal frequency if no orbit/position)."""
        c = self.cfg()[sid]
        d = SATELLITES[sid]
        obs, sat = self.observer(), self.satrec(d["norad"])
        if d["kind"] == "geo" or not c["track"] or not obs or sat is None:
            return c["freq"]
        return doppler_freq(sat, obs[0], obs[1], obs[2], now or time.time(), c["freq"])

    def look(self, sid, ts):
        """(elevation deg, range km, azimuth deg) of a satellite at unix time ts from the observer, or None."""
        obs = self.observer()
        d = SATELLITES.get(sid)
        sr = self.satrec(d["norad"]) if d else None
        if not obs or sr is None:
            return None
        la = look_angles(sr, obs[0], obs[1], obs[2], ts)
        return (la[0], la[2], la[1]) if la else None

    def geo_visible(self, sid, now=None):
        obs, sat = self.observer(), self.satrec(SATELLITES[sid]["norad"])
        if not obs or sat is None:
            return None
        return look_angles(sat, obs[0], obs[1], obs[2], now or time.time())

    # ---- ISS picture events: found by listening, not from a calendar
    ISS_PROBE_EL = 45          # between events, only high passes are tried (strong signal, little radio time used)
    ISS_EVENT_DAYS = 3         # after a picture decodes, every pass for this long (events run about a week)

    def iss_event_on(self, now=None, sid="iss"):
        now = now or time.time()
        day = time.strftime("%Y-%m-%d", time.localtime(now))
        return float(self.s.get(f"{sid}_sstv_until") or 0) > now or any(a <= day <= b for a, b in SSTV_EVENTS.get(sid, ()))

    def iss_event_seen(self, now=None, sid="iss"):
        """A picture came from the ISS (or UmKA-1): an event is on - take every pass for the next few days."""
        now = now or time.time()
        was = self.iss_event_on(now, sid)
        self.s[f"{sid}_sstv_until"] = now + self.ISS_EVENT_DAYS * 86400
        self.s.save()
        return not was

    def pass_wanted(self, sid, p, now):
        """ISS and UmKA-1 pictures with no event dates set: between events only the high passes are tried."""
        if sid not in SSTV_EVENTS or p.get("geo"):
            return True
        c = self.cfg()[sid]
        if c["from"] or c["to"] or self.iss_event_on(now, sid) or self.iss_event_on(p.get("aos") or now, sid):
            return True
        return p["max_el"] >= self.ISS_PROBE_EL

    def in_window(self, sid, now):
        c = self.cfg()[sid]
        if c["days"] and time.localtime(now).tm_wday not in c["days"]:      # Mon=0 .. Sun=6; none ticked = every day
            return False
        if not (c["from"] or c["to"]):
            return True
        day = time.strftime("%Y-%m-%d", time.localtime(now))
        return (not c["from"] or day >= c["from"]) and (not c["to"] or day <= c["to"])

    def due(self, now=None, only=None):
        """The enabled pass we should be recording right now: (sid, pass, job dict) or None.
        `only(sid, satellite)` can restrict it to some satellites (the second receiver takes just the 137 MHz ones)."""
        now = now or time.time()
        best = None
        for sid, c in self.cfg().items():
            if not c["enabled"] or not self.in_window(sid, now):
                continue
            d = SATELLITES[sid]
            if only is not None and not only(sid, d):
                continue
            for p in self.passes(sid, now):
                if not self.pass_wanted(sid, p, now):
                    continue
                if p["aos"] - d["lead"] <= now < p["los"] + d["tail"]:
                    key = f"sat:{sid}:{int(p['aos'] // 60)}" if not p.get("geo") else f"sat:{sid}:{int(now // GEO_BLOCK)}"
                    if key in self.done:
                        continue
                    # the ISS's pictures come before every other satellite (Andy, 28 Dec), then UmKA-1's, then the higher pass
                    rank = (sstv_rank(sid, d), p["max_el"])
                    if best is None or rank > (sstv_rank(best[0]), best[1]["max_el"]):
                        best = (sid, p, key)
        if not best:
            return None
        sid, p, key = best
        d, c = SATELLITES[best[0]], self.cfg()[best[0]]
        until = p["los"] + d["tail"]
        job = {"id": key, "name": f"{d['name']} pass (max {p['max_el']:.0f}°)" if not p.get("geo") else d["name"],
               "freq": self.tuned_freq(sid, now), "nominal": c["freq"], "sat": sid, "mode": d["mode"], "action": d["action"],
               "duration": max(1, int((until - now) / 60) + 1), "geo": bool(p.get("geo")),
               "max_el": round(float(p["max_el"]), 1) if not p.get("geo") else None}
        if not p.get("geo") and "az_aos" in p and "az_los" in p:
            # heading north (ends further north than it began): Meteor pictures come out upside down
            job["northbound"] = math.cos(math.radians(p["az_los"])) > math.cos(math.radians(p["az_aos"]))
        return sid, p, key, job, until

    def upcoming(self, now=None, limit=60):
        now = now or time.time()
        rows = []
        for sid, c in self.cfg().items():
            if not c["enabled"]:
                continue
            for p in self.passes(sid, now):
                if self.in_window(sid, p["aos"]) and self.pass_wanted(sid, p, now):
                    rows.append({"sat": sid, "name": SATELLITES[sid]["name"], "aos": p["aos"], "los": p["los"],
                                 "max_el": round(p["max_el"]), "az": round(p["az_aos"]), "geo": bool(p.get("geo")),
                                 "freq": c["freq"], "track": c["track"] and not p.get("geo"),
                                 "state": "recording" if (p["aos"] - SATELLITES[sid]["lead"] <= now < p["los"] + SATELLITES[sid]["tail"]) else "waiting"})
        rows.sort(key=lambda r: r["aos"])
        return rows[:limit]

    def status(self, now=None):
        now = now or time.time()
        obs = self.observer()
        cfg = self.cfg()
        sats = []
        for sid, d in SATELLITES.items():
            age = self.tle_age(d["norad"])
            row = {"id": sid, "name": d["name"], "kind": d["kind"], "action": d["action"], "freqs": d["freqs"],
                   "note": d["note"], "tle_age_h": None if age is None else round(age / 3600, 1), **cfg[sid]}
            if d["kind"] == "geo" and obs and self.satrec(d["norad"]):
                la = self.geo_visible(sid, now)
                row["el"] = None if la is None else round(la[0], 1)
                row["visible"] = bool(la and la[0] >= cfg[sid]["min_el"])
                row["above_horizon"] = bool(la and la[0] > 0)
            sats.append(row)
        return {"have_sgp4": HAVE_SGP4, "observer": obs, "sats": sats, "passes": self.upcoming(now) if obs else [],
                "error": self.last_error, "busy": self._busy}
