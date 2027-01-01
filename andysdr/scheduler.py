"""Capture scheduler: tune a frequency, run a decoder (WEFAX, SSTV, LRPT, ...) or record,
for a set time, then put the radio back the way it was.

A job:
  {"id": "a1b2c3", "name": "Northwood surface chart", "freq": 8038100, "mode": "USB",
   "action": "wefax" | "sstv" | "lrpt" | "pager" | "data" | "dsd" | "record" | "listen",
   "start": "HH:MM" (local time on this PC), "duration": minutes,
   "days": [0..6] (Mon=0; empty = every day), "date": "YYYY-MM-DD" (optional: once only),
   "priority": 0 low | 1 normal | 2 high (a higher one takes over the radio from a lower one),
   "enabled": true}

Only one capture can run at a time. If two overlap, the higher priority wins; at equal priority the one that
started first finishes first. A capture that was interrupted carries on afterwards if some of its time is left.
Satellite passes count as high priority (they cannot be repeated); geostationary captures count as low.
SSTV pictures come before everything, whatever priority is set, even a capture started by hand (Andy, 28 Dec 2026):
first the ISS, which goes to the discone (IssRx3), then any other SSTV capture.
"""
import datetime as dt
import logging
import secrets
import threading
import time

from . import passlog, satrx
from .satpass import SATELLITES, SatPlanner, sstv_rank

log = logging.getLogger("andysdr.scheduler")

ACTIONS = {
    "wefax": "Weather fax (WEFAX)", "sstv": "SSTV pictures", "lrpt": "Meteor-M LRPT pass", "goes": "GOES HRIT (satellite)", "metop": "Metop AHRPT (satellite)", "funcube": "AO-73 telemetry (satellite)", "satpkt": "CANVAS packets (satellite)",
    "record": "Record audio", "listen": "Just tune & listen", "pager": "Pagers", "data": "APRS / data",
    "dsd": "Digital voice",
}

PRIORITY_NAMES = {0: "low", 1: "normal", 2: "high"}
SSTV_PRIO, SSTV_SAT_PRIO = 4, 5              # above "high" (2) and "started by hand" (3)


def prio_of(job, base=None):
    """The priority a capture really runs at: SSTV before anything else."""
    p = job.get("priority", 1) if base is None else base
    return max(p, SSTV_SAT_PRIO if job.get("sat") else SSTV_PRIO) if job.get("action") == "sstv" else p


def is_sstv(sid, sat):
    return sat.get("action") == "sstv"


def on_discone(sid, sat):
    """A satellite the discone receives by itself (ISS pictures, AO-73 telemetry, CANVAS packets)."""
    return sat.get("action") in satrx.DISCONE_ACTIONS

CLASH_DAYS = 7

PRESETS = [
    {"name": "Met Office Northwood WEFAX 2618.5 kHz", "freq": 2616600, "mode": "USB", "action": "wefax"},
    {"name": "Met Office Northwood WEFAX 4610 kHz", "freq": 4608100, "mode": "USB", "action": "wefax"},
    {"name": "Met Office Northwood WEFAX 8040 kHz", "freq": 8038100, "mode": "USB", "action": "wefax"},
    {"name": "Met Office Northwood WEFAX 11086.5 kHz", "freq": 11084600, "mode": "USB", "action": "wefax"},
    {"name": "DWD Pinneberg WEFAX 3855 kHz (night)", "freq": 3853100, "mode": "USB", "action": "wefax"},
    {"name": "DWD Pinneberg WEFAX 7880 kHz", "freq": 7878100, "mode": "USB", "action": "wefax"},
    {"name": "DWD Pinneberg WEFAX 13882.5 kHz (day)", "freq": 13880600, "mode": "USB", "action": "wefax"},
    {"name": "ISS SSTV 437.550 MHz", "freq": 437550000, "mode": "NFM", "action": "sstv"},
    {"name": "UmKA-1 SSTV 437.625 MHz", "freq": 437625000, "mode": "NFM", "action": "sstv"},
    {"name": "ISS SSTV 145.800 MHz", "freq": 145800000, "mode": "NFM", "action": "sstv"},
    {"name": "2 m SSTV 144.500 MHz", "freq": 144500000, "mode": "NFM", "action": "sstv"},
    {"name": "20 m SSTV 14.230 MHz", "freq": 14230000, "mode": "USB", "action": "sstv"},
    {"name": "40 m SSTV 7.165 MHz", "freq": 7165000, "mode": "LSB", "action": "sstv"},
    {"name": "80 m SSTV 3.735 MHz", "freq": 3735000, "mode": "LSB", "action": "sstv"},
    {"name": "Meteor scatter: GRAVES radar 143.049 MHz USB (counts pings)", "freq": 143049000, "mode": "USB", "action": "listen"},
    {"name": "Meteor-M LRPT 137.900 MHz", "freq": 137900000, "mode": "DIG25", "action": "lrpt"},
    {"name": "Meteor-M LRPT 137.100 MHz", "freq": 137100000, "mode": "DIG25", "action": "lrpt"},
    {"name": "GOES HRIT 1694.1 MHz (needs dish + LNA)", "freq": 1694100000, "mode": "DIG25", "action": "goes"},
    {"name": "Metop AHRPT 1701.3 MHz (needs dish + LNA, 6-10 MS/s)", "freq": 1701300000, "mode": "DIG25", "action": "metop"},
]


def _clean(job):
    j = {
        "id": str(job.get("id") or secrets.token_hex(3)),
        "name": str(job.get("name") or "Capture")[:60],
        "freq": int(job["freq"]),
        "mode": str(job.get("mode") or "NFM"),
        "action": job.get("action") if job.get("action") in ACTIONS else "listen",
        "start": str(job.get("start") or "12:00")[:5],
        "duration": max(1, min(24 * 60, int(float(job.get("duration") or 10)))),
        "days": sorted({int(d) for d in job.get("days", []) if 0 <= int(d) <= 6}),
        "date": str(job.get("date") or "")[:10],
        "priority": max(0, min(2, int(job.get("priority", 1)))),
        "enabled": bool(job.get("enabled", True)),
    }
    dt.datetime.strptime(j["start"], "%H:%M")
    if j["date"]:
        dt.date.fromisoformat(j["date"])
    return j


class Scheduler:
    FALLBACK_MIN_EL = 50     # if the dipole fails, the main radio only leaves L-band for a pass at least this high

    def __init__(self, radio, settings):
        self.radio = radio
        self.s = settings
        self.running = None          # {"id", "name", "until", "occurrence"}
        self.running2 = None         # the same, for a pass the second (satellite-only) receiver is recording
        self.running3 = None         # the same, for an ISS picture pass on the discone
        self._iss_retry = 0.0
        self._left_alone = None
        self.done = set()            # occurrences already run ("id@YYYY-MM-DDTHH:MM")
        self.done2 = set()           # passes the second receiver has already taken (it shares them with the main radio)
        self._unusable2 = set()      # passes the second receiver could not take because its dongle was missing (said once)
        self.lock = threading.Lock()
        self.alive = True
        self.sats = SatPlanner(settings, notify=lambda: self._emit())
        self._tle_check = 0.0
        self.thread = threading.Thread(target=self._loop, name="scheduler", daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        self.alive = False
        try:
            self._end_iss("program closed")
        except Exception:
            log.exception("ISS pass stop")
        try:
            self.stop_job2("program closed")
        except Exception:
            log.exception("second receiver stop")

    # ------------------------------------------------------------------ jobs
    def jobs(self):
        return list(self.s.get("schedule", []) or [])

    def save_job(self, job):
        j = _clean(job)
        with self.lock:
            lst = [x for x in self.jobs() if x.get("id") != j["id"]]
            lst.append(j)
            lst.sort(key=lambda x: (x["date"] or "", x["start"]))
            self.s["schedule"] = lst
            self.s.save()
        if j["enabled"]:
            dup = [x for x in self.redundant() if x["id"] == j["id"]]
            if dup:                                      # the moment it is created is the cheapest time to think again
                self.radio._emit("event", {"level": "warn", "text": dup[0]["text"]})
            mine = [c for c in self.conflicts() if j["id"] in (c["a_id"], c["b_id"])]
            if mine:
                self.radio._emit("event", {"level": "warn", "text": f"Schedule clash: {mine[0]['text']}"
                                           + (f" (+{len(mine) - 1} more clash{'es' if len(mine) > 2 else ''})" if len(mine) > 1 else "")})
        self._emit()
        return j

    def delete_job(self, jid):
        with self.lock:
            self.s["schedule"] = [x for x in self.jobs() if x.get("id") != jid]
            self.s.save()
        if self.running and self.running["id"] == jid:
            self.stop_job()
        self._emit()

    # ------------------------------------------------------------------ timing
    def _occurrence(self, job, now):
        """Start datetime of the occurrence of `job` that covers `now`, else None."""
        hh, mm = map(int, job["start"].split(":"))
        for back in (0, 1):                     # today's, or yesterday's that runs past midnight
            day = now.date() - dt.timedelta(days=back)
            if job["date"] and day.isoformat() != job["date"]:
                continue
            if job["days"] and day.weekday() not in job["days"]:
                continue
            st = dt.datetime.combine(day, dt.time(hh, mm))
            if st <= now < st + dt.timedelta(minutes=job["duration"]):
                return st
        return None

    def next_runs(self, now=None, limit=8):
        now = now or dt.datetime.now()
        out = []
        for job in self.jobs():
            if not job.get("enabled", True):
                continue
            hh, mm = map(int, job["start"].split(":"))
            for k in range(0, 8):
                day = now.date() + dt.timedelta(days=k)
                if job["date"] and day.isoformat() != job["date"]:
                    continue
                if job["days"] and day.weekday() not in job["days"]:
                    continue
                st = dt.datetime.combine(day, dt.time(hh, mm))
                if st + dt.timedelta(minutes=job["duration"]) > now:
                    out.append({"id": job["id"], "name": job["name"], "at": st.strftime("%a %d %b %H:%M")})
                    out[-1]["_t"] = st
                    break
        out.sort(key=lambda x: x["_t"])
        for o in out:
            o.pop("_t")
        return out[:limit]

    def install_blocker(self, soon_s=600, now=None):
        """Why an update must not install now (a job or pass recording, or one starting within soon_s), or None.
        14 Dec 2026: an install closed AndySDR at 03:26 and cut the last 3 minutes off a 63 deg Meteor pass."""
        now = now or dt.datetime.now()
        for r in (self.running, self.running2, getattr(self, "running3", None)):
            if r:
                return f"\"{r['name']}\" is recording until {r['until'].strftime('%H:%M')}"
        try:
            for o in self.next_runs(now=now, limit=3):
                at = dt.datetime.strptime(o["at"] + f" {now.year}", "%a %d %b %H:%M %Y")
                if 0 <= (at - now).total_seconds() <= soon_s:
                    return f"\"{o['name']}\" starts at {at.strftime('%H:%M')}"
        except Exception:                            # noqa: BLE001
            log.debug("install_blocker jobs", exc_info=True)
        try:
            t = now.timestamp()
            for p in self.sats.upcoming(t):
                if p.get("geo"):
                    continue                         # a geostationary satellite is always "up"
                if p["los"] > t and p["aos"] - t <= soon_s:
                    return f"the {p['name']} pass is due at {dt.datetime.fromtimestamp(p['aos']).strftime('%H:%M')}"
                if p["aos"] - t > soon_s:
                    break
        except Exception:                            # noqa: BLE001
            log.debug("install_blocker passes", exc_info=True)
        return None

    def _spans(self, job, start, end):
        """Every (start, end) datetime pair of `job` that overlaps the window start..end."""
        hh, mm = map(int, job["start"].split(":"))
        out = []
        for k in range(-1, (end.date() - start.date()).days + 1):
            day = start.date() + dt.timedelta(days=k)
            if job["date"] and day.isoformat() != job["date"]:
                continue
            if job["days"] and day.weekday() not in job["days"]:
                continue
            st = dt.datetime.combine(day, dt.time(hh, mm))
            en = st + dt.timedelta(minutes=job["duration"])
            if en > start and st < end:
                out.append((st, en))
        return out

    def conflicts(self, now=None):
        """Captures whose times overlap, so only one of them can run. Looks CLASH_DAYS ahead for your own
        captures; satellite passes are only predicted about two days ahead."""
        now = now or dt.datetime.now()
        end = now + dt.timedelta(days=CLASH_DAYS)
        items = []
        for job in self.jobs():
            if not job.get("enabled", True):
                continue
            for st, en in self._spans(job, now, end):
                items.append({"id": job["id"], "name": job["name"], "st": st, "en": en, "prio": prio_of(job)})
        try:
            passes = self.sats.upcoming(now.timestamp(), limit=400) if self.sats.observer() else []
        except Exception:
            passes = []
        for p in passes:
            if p.get("geo"):
                continue                                 # a geostationary capture is continuous: never counted as a clash
            d = SATELLITES[p["sat"]]
            if on_discone(p["sat"], d) and self._iss_on_discone():
                continue                                 # on the discone: it takes nothing from the main radio
            items.append({"id": f"sat:{p['sat']}:{int(p['aos'])}", "name": f"{d['name']} pass",
                          "st": dt.datetime.fromtimestamp(p["aos"] - d["lead"]), "en": dt.datetime.fromtimestamp(p["los"] + d["tail"]),
                          "prio": SSTV_SAT_PRIO if is_sstv(p["sat"], d) else 2})
        items.sort(key=lambda x: x["st"])
        pairs = {}
        for i, a in enumerate(items):
            for b in items[i + 1:]:
                if b["st"] >= a["en"]:
                    break
                if a["id"] == b["id"]:
                    continue
                key = (a["id"].split(":")[0] == "sat" and a["id"].rsplit(":", 1)[0] or a["id"],
                       b["id"].split(":")[0] == "sat" and b["id"].rsplit(":", 1)[0] or b["id"])
                lo, hi = max(a["st"], b["st"]), min(a["en"], b["en"])
                mins = max(1, int((hi - lo).total_seconds() // 60))
                if a["prio"] > b["prio"]:
                    rule = f"{a['name']} (higher priority) takes over; {b['name']} is cut short"
                elif b["prio"] > a["prio"]:
                    rule = f"{b['name']} (higher priority) takes over; {a['name']} is cut short"
                else:
                    rule = f"{a['name']} runs first; {b['name']} starts late or is missed"
                if key in pairs:
                    pairs[key]["more"] += 1
                    continue
                pairs[key] = {"a_id": a["id"], "b_id": b["id"], "a": a["name"], "b": b["name"], "more": 0,
                              "at": lo.strftime("%a %d %b %H:%M"), "mins": mins, "rule": rule}
        out = []
        for c in pairs.values():
            c["text"] = (f"{c['a']} and {c['b']} overlap by {c['mins']} min on {c['at']} - {c['rule']}"
                         + (f" (and {c['more']} more time{'s' if c['more'] > 1 else ''})" if c["more"] else ""))
            out.append(c)
        return out

    REDUNDANT_HZ = 30000        # a timed capture this close to a satellite's frequency is aimed at the same thing

    def redundant(self):
        """Timed captures that are doing a job AndySDR already does by tracking the satellite.

        This is worse than an ordinary clash and reads differently, so it is reported separately. A daily capture
        on 137.900 for twenty-five minutes is not competing with the Meteor pass inside it - it is trying to do the
        same thing, blind, and winning, because it starts first and holds the radio. It cannot steer with the
        satellite, it records the quiet minutes either side, and the pass it swallows is the one that would have
        been tracked properly. The honest answer is almost always to switch the timed capture off, so say so and
        offer the button rather than only warning that something will be missed.
        """
        try:
            cfg = self.sats.cfg()
        except Exception:                                # noqa: BLE001
            return []
        out = []
        for job in self.jobs():
            if not job.get("enabled", True):
                continue
            hits = []
            for sid, d in SATELLITES.items():
                c = cfg.get(sid) or {}
                if not c.get("enabled"):
                    continue                             # a satellite that is not tracked is not being duplicated
                if job.get("action") != d.get("action"):
                    continue
                freqs = list(d.get("freqs") or [])
                if c.get("freq"):
                    freqs.append(int(c["freq"]))
                if any(abs(int(job["freq"]) - int(f)) <= self.REDUNDANT_HZ for f in freqs):
                    hits.append(d["name"])
            if hits:
                names = ", ".join(sorted(set(hits)))
                out.append({"id": job["id"], "name": job["name"], "sats": sorted(set(hits)),
                            "text": f"\u201c{job['name']}\u201d records {job['freq'] / 1e6:.3f} MHz on a timer, which is "
                                    f"what AndySDR already does properly by tracking {names}. The timed capture holds "
                                    f"the radio whether or not anything is overhead, cannot follow the satellite, and "
                                    f"takes the pass away from the tracking that would have followed it. Switching it "
                                    f"off loses nothing."})
        return out

    def _best(self, now):
        """The capture that should be running now among those that are due: highest priority, then earliest start."""
        cands = []
        # "The RSP2 is HF only": the main radio has just its HF aerial (12 Dec), so it no longer takes satellite passes -
        # the dipole and the discone do. On 15 Dec it took a 59° Meteor pass on the ADS-B aerial and stopped ADS-B for it.
        # ISS pictures are the discone's when there is one (_tick_iss): the main radio's aerials do not hear 437 MHz
        disc = self._iss_on_discone()
        due = None if self.s.get("rsp2_hf_only") else self.sats.due(now.timestamp(), **({"only": lambda sid, d: not on_discone(sid, d)} if disc else {}))
        if due:
            sid, p, key, job, until = due
            cands.append({"prio": prio_of(job, 0 if p.get("geo") else 2), "start": p["aos"], "key": key, "job": job,
                          "until": dt.datetime.fromtimestamp(until), "sat": True})
        for job in self.jobs():
            if not job.get("enabled", True):
                continue
            st = self._occurrence(job, now)
            if st is None:
                continue
            key = f"{job['id']}@{st.isoformat(timespec='minutes')}"
            if key in self.done:
                continue
            cands.append({"prio": prio_of(job), "start": st.timestamp(), "key": key, "job": job,
                          "until": st + dt.timedelta(minutes=job["duration"]), "sat": False})
        if not cands:
            return None
        return sorted(cands, key=lambda c: (-c["prio"], c["start"]))[0]

    def _start(self, c):
        if c["sat"]:
            self.sats.done.add(c["key"])
        else:
            self.done.add(c["key"])
        self._begin(c["job"], c["until"], c["key"], c["prio"])
        if not c["sat"] and c["job"].get("date"):    # one-off jobs switch themselves off afterwards
            self.save_job(dict(c["job"], enabled=False))

    def _preempt(self, c):
        old = self.running
        self.stop_job(f"cut short by higher priority capture: {c['job']['name']}")
        if old.get("occurrence"):                        # let it carry on afterwards if time is left
            (self.sats.done if str(old["occurrence"]).startswith("sat:") else self.done).discard(old["occurrence"])
            oj = old.get("job")
            if oj and oj.get("date") and not str(old["occurrence"]).startswith("sat:"):
                self.save_job(dict(oj, enabled=True))
        self._start(c)

    def book_showers(self, today=None):
        """Meteor showers: book the next peaks (once each; deleting one is respected) unless switched off."""
        if not self.s.get("auto_showers", True):
            return []
        from . import showers
        today = today or dt.date.today()
        seen = set(self.s.get("showers_booked", []) or [])
        have = {j.get("id") for j in self.jobs()}
        new = [j for j in showers.upcoming(today) if j["id"] not in seen and j["id"] not in have]
        for j in new:
            self.save_job(j)
            seen.add(j["id"])
            log.info("meteor shower booked: %s on %s", j["name"], j["date"])
        if new:
            self.s["showers_booked"] = sorted(seen)[-40:]
            self.s.save()
        return new

    def _loop(self):
        last_day = None
        while self.alive:
            try:
                if dt.date.today() != last_day:
                    last_day = dt.date.today()
                    self.book_showers()
            except Exception:
                log.exception("meteor shower booking")
            try:
                self.tick()
            except Exception:
                log.exception("scheduler")
            time.sleep(2 if self.running else 5)

    # ------------------------------------------------------------------ the second receiver
    def _satrx(self):
        return getattr(self.radio, "satrx", None)

    def _tick_satrx(self, now):
        """137 MHz Meteor passes go to the second receiver when there is one; it runs alongside the main radio."""
        rx = self._satrx()
        if rx is None:
            return
        if self.running2:
            r2 = self.running2
            if now >= r2["until"] or not rx.busy():
                self.stop_job2(None if now >= r2["until"] else "second receiver stopped")
                return
            f = self.sats.tuned_freq(r2["sat"], now.timestamp())
            rx.retune_job(f)
            p3 = getattr(self.radio, "passrx3", None)
            if r2.get("rx3") and p3 is not None and p3.busy():
                p3.retune_job(f)
            return
        due = self.sats.due(now.timestamp(), only=satrx.takes)
        if not due:
            return
        sid, p, key, job, until = due
        if key in self.done2:                           # this receiver has already had its turn at this pass
            return
        if not rx.usable():
            # The dipole's dongle wasn't in the (cached) list when its pass came due. On 15 Dec a 59° pass was handed to
            # the main radio without a word in the log. Look again now, before the main radio gets its turn, and say so
            # once if the dongle really isn't there.
            try:
                rx.candidates(True)
            except Exception:                            # noqa: BLE001
                log.exception("second receiver: looking for its dongle")
            if not rx.usable():
                if key not in self._unusable2:
                    if len(self._unusable2) > 50:
                        self._unusable2.clear()
                    self._unusable2.add(key)
                    want = rx.cfg().get("device") or "any free dongle"
                    log.warning("second receiver: %s is due but its dongle (%s) is not available%s", job["name"], want,
                                f" (retry in {int(rx.fail_until - time.time())} s)" if time.time() < rx.fail_until else "")
                    self.radio._emit("event", {"level": "warn", "text":
                        f"Dipole receiver: its dongle ({want}) wasn't found for {job['name']}. If this keeps "
                        f"happening, unplug the dipole's USB for 10 s."})
                return
        job = dict(job)
        job["gain"], job["gain_mode"] = rx.pass_gain(sid)
        rx.pass_el = lambda ts, sid=sid: self.sats.look(sid, ts)
        both = self.sats.cfg().get(sid, {}).get("both")  # chosen for this satellite on the scheduler?
        if both is None:                                 # not chosen: follow the Receiver 2 screen's setting
            both = bool(self.s.get("satrx_both"))        # "use both receivers": the main radio records this pass as well
        if both and self._main_on_lband():
            # The main radio is working up at L-band (AERO / STD-C on its L-band aerial). Pulling it down to 137 MHz for
            # the pass stopped that work, heard nothing on the wrong aerial and raised a false "aerial not connected"
            # alert (7 Dec). The second receiver records the pass on its own; "use both" still applies when it is free.
            log.info("pass %s: the main radio is busy on L-band - the second receiver takes this one alone", sid)
            both = False
        self.done2.add(key)
        if len(self.done2) > 200:
            self.done2 = set(list(self.done2)[-100:])
        if not both:
            self.sats.done.add(key)                     # claimed: the main radio will not also start it
        if rx.begin_job(job):
            until_dt = dt.datetime.fromtimestamp(until)
            self.running2 = {"id": job["id"], "name": job["name"], "until": until_dt, "sat": sid, "freq": job["freq"]}
            log.info("capture started on the second receiver: %s (%.4f MHz) until %s", job["name"], job["freq"] / 1e6,
                     until_dt.strftime("%H:%M"))
            self.radio._emit("event", {"level": "info", "text": f"Second receiver started: {job['name']} until {until_dt.strftime('%H:%M')}"})
            if both:
                try:
                    self.radio.merger.expect(job["id"])  # both receivers take it: their frames are merged afterwards
                except Exception:                        # noqa: BLE001
                    log.exception("merge expect")
            else:
                self._start_rx3_pass(job)                # the discone dongle can help instead (weaker passes)
            self._emit()
        else:
            # The second receiver could not start (usually a frozen tuner). Let the main radio cover the pass only when it
            # is worth interrupting L-band for: a high pass that actually makes a picture. Low passes are left alone so
            # STD-C / AERO keeps running. (Below ~50° a Meteor pass rarely decodes anyway.)
            el = job.get("max_el") or 0
            if self._main_on_lband() and el < self.FALLBACK_MIN_EL:
                # key is already in sats.done (both was forced False on L-band), so the main radio will not take it
                log.warning("second receiver could not start %s (max %.0f°) - too low to pull the main radio off L-band",
                            job["name"], el)
                self.radio._emit("event", {"level": "warn", "text":
                    f"Dipole couldn't record ({job['name']}, a low {el:.0f}° pass) - its tuner may be frozen "
                    f"(unplug its USB for 10 s). Left the RSP2 on L-band."})
            elif self.s.get("rsp2_hf_only"):
                log.warning("second receiver could not start %s (max %.0f°) - the RSP2 is HF only, so the pass is missed",
                            job["name"], el)
                self.radio._emit("event", {"level": "warn", "text":
                    f"Dipole couldn't record ({job['name']}) - its tuner may be frozen (unplug its USB for 10 s)."})
            else:
                self.sats.done.discard(key)             # worth it, or main radio is free: it takes this pass
                log.warning("second receiver could not start %s (max %.0f°) - the main radio will take it", job["name"], el)
                self.radio._emit("event", {"level": "warn", "text":
                    f"Dipole couldn't record ({job['name']}) - its tuner may be frozen (unplug its USB for 10 s). "
                    f"The RSP2 is taking this {el:.0f}° pass."})

    # ------------------------------------------------------------------ ISS pictures on the discone
    def _iss_on_discone(self):
        """True when there is a discone to receive the ISS with (Receiver 3 switched on, with its dongle chosen)."""
        rx = getattr(self.radio, "issrx", None)
        try:
            return rx is not None and bool(rx.cfg()["enabled"])
        except Exception:                                # noqa: BLE001
            return False

    def _tick_iss(self, now):
        """Take the discone for a satellite pass and give it back afterwards.  Pictures (the ISS, UmKA-1): whatever it is doing, also
        while you are using it (Andy, 1 Jan 2027: "make the sstv priority over everything").  AO-73 and CANVAS: not while
        you are tuning it or it is lent out, and it makes way for the ISS."""
        rx = getattr(self.radio, "issrx", None)
        if rx is None:
            return
        if self.running3:
            over = now >= self.running3["until"]
            first = self.sats.due(now.timestamp(), only=is_sstv) if not over and rx.busy() else None
            if first and sstv_rank(first[0]) > sstv_rank(self.running3.get("sat")):
                self.sats.done.discard(self.running3["key"])       # it may carry on after the ISS, if it is still up
                who = "the ISS" if first[0] == "iss" else "UmKA-1"
                rx.end_job(f"{who} comes first")
                log.info("%s: stopped for %s picture pass", self.running3["name"], "an ISS" if first[0] == "iss" else "a UmKA-1")
                self.running3 = None
                self._start_discone(now)
                return
            if over or not rx.busy():
                key = self.running3["key"]
                self._end_iss(None if over else "the discone's dongle stopped")
                if not over:                             # try the rest of the pass
                    self.sats.done.discard(key)
                    self._iss_retry = time.time() + 20
            return
        self._start_discone(now)

    HANDS_ON_S = 20 * 60     # after you last tuned the discone by hand, AO-73 and CANVAS leave it to you this long

    def _start_discone(self, now):
        rx = self.radio.issrx
        if not self._iss_on_discone() or time.time() < self._iss_retry:
            return
        due = self.sats.due(now.timestamp(), only=on_discone)
        if not due:
            return
        sid, p, key, job, until = due
        rx3 = self.radio.rx3
        sstv = job.get("action") == "sstv"
        if not sstv:
            hands = time.time() - (getattr(rx3, "touched", 0.0) or 0.0) < self.HANDS_ON_S
            if hands or rx3.cfg().get("share") or getattr(rx3, "rec", None) is not None:
                if self._left_alone != key:
                    self._left_alone = key
                    log.info("%s: %s - it is left alone", job["name"], "you are using the discone" if hands else "the discone is lent out or recording")
                return
        was = self._discone_doing(rx3)
        ok = False
        rx.claimed = True                                # from here on nothing else restarts the discone
        try:
            if self.running2 and self.running2.get("rx3"):       # it was helping the dipole: that part is kept and merged
                self.running2["rx3"] = False
                self.radio.passrx3.end_job("the discone went to another satellite")
            rx3.stop()
            rx.doppler = lambda ts, sid=sid: self.sats.tuned_freq(sid, ts)
            rx.pass_el = lambda ts, sid=sid: self.sats.look(sid, ts)
            ok = rx.begin_job(dict(job, gain=rx.cfg()["gain"], gain_mode="fixed"))
        except Exception:                                # noqa: BLE001
            log.exception("ISS pass start")
        finally:
            rx.claimed = False
        if not ok:
            log.warning("satellite pass: the discone could not start (%s) - trying again", rx.last_error)
            self._iss_retry = time.time() + 20
            rx3.restart()
            return
        self.sats.done.add(key)
        until_dt = dt.datetime.fromtimestamp(until)
        self.running3 = {"id": job["id"], "key": key, "name": job["name"], "until": until_dt, "sat": sid, "freq": job["freq"], "action": job.get("action")}
        log.info("capture started on the discone: %s (%.4f MHz) until %s - it was: %s", job["name"], job["freq"] / 1e6, until_dt.strftime("%H:%M"), was)
        self.radio._emit("event", {"level": "info", "text": f"The discone is on {('the ISS' if sid == 'iss' else 'UmKA-1') + ' for pictures' if sstv else 'CANVAS for its packets' if job.get('action') == 'satpkt' else 'AO-73 for its telemetry'} until {until_dt.strftime('%H:%M')} "
                                                            f"({job['name']}). Afterwards it goes back to {was}."})
        rx3._push()
        self._emit()

    @staticmethod
    def _discone_doing(rx3):
        try:
            if rx3.cfg().get("share"):
                return "being shared with SDR++ / SDR#"
            if getattr(rx3, "manual", False) and not getattr(rx3, "_auto_hold", 0.0):
                return f"{rx3.m_freq / 1e6:.4f} MHz"
            return {"adsb": "aircraft", "scan": "its search", "showers": "meteor showers and aircraft", "vdl2": "aircraft messages",
                    "ais": "ships"}.get(rx3.cfg().get("job"), "what it was doing")
        except Exception:                                # noqa: BLE001
            return "what it was doing"

    def _end_iss(self, why=None):
        r, self.running3 = getattr(self, "running3", None), None
        if not r:
            return
        rx, rx3 = self.radio.issrx, self.radio.rx3
        try:
            rx.end_job(why)
        except Exception:                                # noqa: BLE001
            log.exception("ISS pass end")
        log.info("capture on the discone %s: %s%s", "stopped" if why else "finished", r["name"], f" ({why})" if why else "")
        if self.alive:
            threading.Thread(target=self._rx3_back_after_pass, args=(rx3,), name="rx3-back", daemon=True).start()
        self._emit()

    def _start_rx3_pass(self, job):
        """Lend the discone dongle to this pass: Receiver 3 (ADS-B) lets go of it, PassRx3 records, the frames are
        merged with the dipole's afterwards.  Any failure just gives the dongle straight back to ADS-B."""
        p3, rx3 = getattr(self.radio, "passrx3", None), getattr(self.radio, "rx3", None)
        if p3 is None or rx3 is None or not self.running2 or not p3.wants(job) or not rx3.cfg()["enabled"]:
            return
        if getattr(self, "running3", None):              # it is receiving pictures from the ISS
            return
        if rx3.cfg().get("share"):                       # the dongle is lent to SDR++ / SDR# on another PC (21 Dec): leave it be
            return
        # Listening to the discone by hand comes first: a pass used to take the dongle away mid-listen, with nothing on
        # screen to say why (12 Dec). A search is different - "dipole takes priority" (15 Dec): the discone pauses its
        # search, helps the dipole with the pass and goes back to searching afterwards.
        # (a search that has stopped by itself to decode what it found is parked too - "manual" with _auto_hold set - but
        # that is still the search, not you: on 15 Dec it kept the discone off both afternoon passes)
        if getattr(rx3, "manual", False) and not getattr(rx3, "_auto_hold", 0.0):
            log.info("pass %s: the discone is being listened to by hand - the dipole records this pass alone", job["name"])
            self.radio._emit("event", {"level": "info",
                                       "text": f"{job['name']}: you're listening on the discone, so the dipole records this pass alone"})
            return
        if rx3.cfg().get("job") == "scan":
            log.info("pass %s: the discone pauses its search to help - it searches again after the pass", job["name"])
            self.radio._emit("event", {"level": "info",
                                       "text": f"{job['name']}: the discone pauses its search to help the dipole, then carries on"})
        try:
            rx3.stop()
            j3 = dict(job, gain=p3.cfg()["gain"], gain_mode="fixed")
            p3.pass_el = self._satrx().pass_el if self._satrx() is not None else None
            if p3.begin_job(j3):
                self.radio.merger.expect(job["id"])
                self.running2["rx3"] = True
                log.info("pass %s: the discone dongle is recording it too - the two will be merged", job["name"])
                return
            log.warning("pass %s: the discone dongle could not start (%s) - ADS-B carries on", job["name"], p3.last_error)
        except Exception:                                # noqa: BLE001
            log.exception("discone pass start")
        try:
            rx3.restart()
        except Exception:                                # noqa: BLE001
            log.exception("rx3 restart after a failed pass start")

    def _end_rx3_pass(self, why=None):
        p3, rx3 = getattr(self.radio, "passrx3", None), getattr(self.radio, "rx3", None)
        try:
            if p3 is not None:
                p3.end_job(why)
        except Exception:                                # noqa: BLE001
            log.exception("discone pass end")
        if rx3 is not None:
            threading.Thread(target=self._rx3_back_after_pass, args=(rx3,), name="rx3-back", daemon=True).start()

    @staticmethod
    def _rx3_back_after_pass(rx3, tries=6, gap=10.0):
        """Back to ADS-B after a pass. The pass receiver may still hold the dongle for a moment (its reader stopping,
        the recording being handed over), so the first reopen can fail with rtlsdr_open -1/-3 - which used to leave
        the discone frozen until someone restarted it by hand. Retry until it is reading again."""
        for n in range(tries):
            time.sleep(2.0 if n == 0 else gap)
            iss = getattr(getattr(rx3, "radio", None), "issrx", None)
            if iss is not None and iss.busy():           # taken again meanwhile: the end of that pass brings it back
                return
            try:
                rx3.restart()
            except Exception:                            # noqa: BLE001
                log.exception("rx3 restart after a pass")
                continue
            time.sleep(gap)
            if getattr(rx3, "run", False) and not str(getattr(rx3, "error", "") or "").startswith("could not open"):
                if n:
                    log.info("rx3: back on ADS-B after the pass (try %d)", n + 1)
                return
            log.warning("rx3: could not reopen the discone dongle after the pass (try %d): %s", n + 1, getattr(rx3, "error", ""))

    def _main_on_lband(self):
        """True while the main radio is above 1 GHz (an L-band job, on an L-band aerial)."""
        try:
            return float(getattr(self.radio, "freq", 0) or 0) > 1e9
        except (TypeError, ValueError):
            return False

    def stop_job2(self, why=None):
        if not self.running2:
            return
        r2 = self.running2
        name = r2["name"]
        self.running2 = None
        log.info("second receiver capture %s: %s%s", "stopped" if why else "finished", name, f" ({why})" if why else "")
        rx = self._satrx()
        if rx is not None:
            rx.end_job(why)
        if r2.get("rx3"):
            self._end_rx3_pass(why)
        self.radio._emit("event", {"level": "warn" if why else "info",
                                   "text": f"Second receiver capture {'stopped' if why else 'finished'}: {name}" + (f" ({why})" if why else "")})
        self._emit()

    def tick(self, now=None):
        now = now or dt.datetime.now()
        try:
            self._tick_iss(now)
        except Exception:
            log.exception("ISS pass")
        try:
            self._tick_satrx(now)
        except Exception:
            log.exception("second receiver")
        if self.running:
            if now >= self.running["until"]:
                self.stop_job()
                return
            if str(self.running.get("occurrence", "")).startswith("sat:"):
                sid = self.running["occurrence"].split(":")[1]
                self.radio.retune_job(self.sats.tuned_freq(sid, now.timestamp()))   # follow the Doppler shift
            best = self._best(now)
            if best and best["prio"] > self.running.get("prio", 1):
                self._preempt(best)
            return
        if self._tle_check < time.time() - 1800:           # keep orbit data fresh for the satellites that are on
            self._tle_check = time.time()
            self.sats.refresh_tles()
        best = self._best(now)
        if best:
            self._start(best)

    def _pass_gain(self, sid):
        """(gain, mode) for a satellite pass: the knob (None), a fixed value, or what the learning picks."""
        c = self.sats.cfg().get(sid) or {}
        mode = c.get("gain_mode", "knob")
        if mode == "fixed" and c.get("gain") is not None:
            return float(c["gain"]), "fixed"
        dev = getattr(self.radio, "dev", None)
        if mode == "auto" and dev is not None:
            lo, hi = dev.gain_range()
            return passlog.suggest_gain((self.radio.passlog.for_sat(sid) if getattr(self.radio, "passlog", None) else []), float(self.s["rf_gain"]), lo, hi), "auto"
        return None, "knob"

    # ------------------------------------------------------------------ run / stop
    def run_now(self, jid):
        job = next((j for j in self.jobs() if j["id"] == jid), None)
        if not job:
            return
        if self.running:
            self.stop_job()
        self._begin(job, dt.datetime.now() + dt.timedelta(minutes=job["duration"]), f"{jid}@now", prio_of(job, 3))   # started by hand: only SSTV takes it over

    def _begin(self, job, until, key, prio=None):
        self.running = {"id": job["id"], "name": job["name"], "until": until, "occurrence": key, "job": job,
                        "prio": prio_of(job) if prio is None else prio,
                        "action": job["action"], "freq": job["freq"]}
        if job.get("sat") and not job.get("geo"):
            job = dict(job)
            job["gain"], job["gain_mode"] = self._pass_gain(job["sat"])
            self.running["job"] = job
            sid = job["sat"]
            self.radio.pass_el = lambda ts, sid=sid: self.sats.look(sid, ts)
        self.radio.begin_job(job)
        log.info("capture started: %s (%s, %.4f MHz) until %s", job["name"], job["action"], job["freq"] / 1e6, until.strftime("%H:%M"))
        self.radio._emit("event", {"level": "info", "text": f"Scheduled capture started: {job['name']} "
                                                            f"until {until.strftime('%H:%M')}"})
        self._emit()

    def stop_job(self, why=None):
        if not self.running:
            return
        name = self.running["name"]
        self.running = None
        log.info("capture %s: %s%s", "stopped" if why else "finished", name, f" ({why})" if why else "")
        self.radio.end_job(why)
        self.radio._emit("event", {"level": "warn" if why else "info",
                                   "text": f"Scheduled capture {'stopped' if why else 'finished'}: {name}" + (f" ({why})" if why else "")})
        self._emit()

    # ------------------------------------------------------------------ GUI
    def set_pass_note(self, key, rx, text):
        """Save the user's note on a pass in the pass report of the receiver that recorded it."""
        log_ = None
        if rx == "rx2":
            sr = self._satrx()
            log_ = sr.passlog if sr is not None else None
        elif rx == "rx3":
            log_ = getattr(getattr(self.radio, "issrx", None), "passlog", None)
        else:
            log_ = getattr(self.radio, "passlog", None)
        ok = bool(log_ and log_.set_user_note(str(key), text))
        if ok:
            self._emit()
        return ok

    def status(self):
        r = None
        if self.running:
            r = {k: self.running[k] for k in ("id", "name", "action", "freq")}
            r["until"] = self.running["until"].strftime("%H:%M")
        r2 = None
        if self.running2:
            r2 = {k: self.running2[k] for k in ("id", "name", "freq")}
            r2["until"] = self.running2["until"].strftime("%H:%M")
        r3 = None
        if getattr(self, "running3", None):
            r3 = {k: self.running3[k] for k in ("id", "name", "freq")}
            r3["until"] = self.running3["until"].strftime("%H:%M")
        rx = self._satrx()
        rows = list(self.radio.passlog.view(20)) if getattr(self.radio, "passlog", None) else []
        if rx is not None:
            for row in rx.passlog.view(20):
                rows.append(dict(row, rx="rx2"))
        iss = getattr(self.radio, "issrx", None)
        for row in (iss.passlog.view(20) if iss is not None else []):
            rows.append(dict(row, rx="rx3"))
        if rx is not None or iss is not None:
            rows.sort(key=lambda x: x.get("start") or 0, reverse=True)
            rows = rows[:20]
        return {"jobs": self.jobs(), "running": r, "running2": r2, "running3": r3, "next": self.next_runs(),
                "presets": PRESETS, "actions": ACTIONS, "conflicts": self.conflicts(), "redundant": self.redundant(),
                "now": dt.datetime.now().strftime("%H:%M"),
                "sats": self._sat_status(), "pass_log": rows, "satrx": self._satrx_status(rx)}

    def _satrx_status(self, rx):
        """The second receiver's own status, plus the next few passes it will take (for its screen's countdown)."""
        if rx is None:
            return None
        out = rx.status()
        try:
            lrpt = {x["id"] for x in self.sats.status()["sats"] if x["action"] in satrx.ACTIONS and x["kind"] != "geo"}
            now = time.time()
            out["next"] = [{"name": p["name"], "aos": p["aos"], "los": p["los"], "max_el": p["max_el"], "freq": p["freq"]}
                           for p in self.sats.upcoming(now) if p["sat"] in lrpt and p["los"] > now][:4]
        except Exception:                            # noqa: BLE001
            out["next"] = []
        # Which satellites have been given their own answer to "use both receivers".  Their own tick wins, and the one
        # on this screen does not apply to them - without saying so, the screen looks as though it has changed itself.
        try:
            cfg = self.sats.cfg()
            out["both_own"] = [x["name"] for x in self.sats.status()["sats"]
                               if x["action"] in satrx.ACTIONS and x["kind"] != "geo"
                               and (cfg.get(x["id"]) or {}).get("both") is not None]
        except Exception:                            # noqa: BLE001
            out["both_own"] = []
        return out

    def _sat_status(self):
        st = self.sats.status()
        dev = getattr(self.radio, "dev", None)
        lo, hi = dev.gain_range() if dev else (0.0, 50.0)
        step = max(1.0, round(0.08 * (hi - lo)))
        for row in st["sats"]:
            b = passlog.best_gain(self.radio.passlog.for_sat(row["id"]) if getattr(self.radio, "passlog", None) else [], step)
            row["gain_best"] = list(b) if b else None
            row["gain_range"] = [lo, hi]
        return st

    def _emit(self):
        self.radio._emit("schedule", self.status())
