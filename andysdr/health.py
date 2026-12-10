"""Station health: notices when a receiver or its aerial goes wrong, and says so straight away.

Three checks, each cheap and each tied to something that has really happened:

  pass noise     every satellite pass is recorded at a fixed gain on a fixed frequency, so the background noise during a
                 pass is the best like-for-like reading there is.  Each receiver's pass noise is compared with its own
                 recent passes at the same gain; 10 dB or more above normal means something new is getting in - a loose
                 or wet plug, a damaged lead, a new noise source near the aerial (a loose SMA on the RSP2 did exactly this,
                 25-40 dB, and nothing said so for days).
  overload       the RSP2 counts its own ADC overloads; a lot of them in a few minutes means the gain is too high for
                 something strong nearby, or a fault on the aerial side.
  no aircraft    ADS-B running for half an hour in the daytime with not one message heard - the gain or the aerial.

Alerts go to the PC screen, the tablet app and ntfy (alert kind "health", switch: alert_health).
"""
import json
import os
import statistics
import threading
import time

NOISE_JUMP_DB = 10.0          # this much above the receiver's normal pass noise is worth a look
NOISE_DROP_DB = 15.0          # this much below it: the receiver hears only itself - the aerial is not connected
NOISE_HISTORY = 12            # passes remembered per receiver and gain
NOISE_NEW_NORMAL = 3            # this many agreeing 'odd' passes in a row become the new normal
NOISE_MIN_HISTORY = 3         # need this many earlier passes before judging
OVERLOAD_WINDOW_S = 600
OVERLOAD_LIMIT = 100          # overload events in OVERLOAD_WINDOW_S
ADSB_SILENT_S = 30 * 60
ADSB_DAY = (7, 23)            # hours when there are always aircraft over the UK
REPEAT_S = 3 * 3600           # the same warning is not repeated for this long
RX_NAMES = {"rx1": "Main receiver", "rx2": "Second receiver"}


class StationHealth:
    def __init__(self, path, alert=None, clock=time.time):
        self.path = path
        self.alert = alert or (lambda title, text: None)    # alert(title, text)
        self.clock = clock
        self._lock = threading.Lock()
        self.hist = {}                # "rx1|80" -> [noise dB, ...]
        self._said = {}               # warning key -> when it was last given
        self._ov = []                 # (t, overload count) readings
        self._adsb = None             # (since, msgs at that time)
        self.status = {}              # rx -> {"noise": dB, "normal": dB, "t": when}: shown on the Receivers screen
        self._load()

    # ------------------------------------------------------------------ storage
    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
            self.hist = {str(k): [float(x) for x in v][-NOISE_HISTORY:] for k, v in (d.get("hist") or {}).items()}
            self.status = d.get("status") or {}
        except (OSError, ValueError, TypeError, AttributeError):
            self.hist, self.status = {}, {}

    def _save(self):
        try:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"hist": self.hist, "status": self.status}, f)
            os.replace(tmp, self.path)
        except OSError:
            pass

    def _say(self, key, title, text):
        now = self.clock()
        if now - self._said.get(key, -1e12) < REPEAT_S:
            return False
        self._said[key] = now
        self.alert(title, text)
        return True

    # ------------------------------------------------------------------ checks
    def pass_noise(self, rx, noise_db, gain, name="", freq_mhz=137.9):
        """A pass has finished on receiver rx with this median background noise (dB) at this gain."""
        if noise_db is None or gain is None:
            return None
        key = f"{rx}|{round(float(gain))}"
        with self._lock:
            h = self.hist.setdefault(key, [])
            normal = statistics.median(h) if len(h) >= NOISE_MIN_HISTORY else None
            jump = (noise_db - normal) if normal is not None else None
            ok = jump is None or -NOISE_DROP_DB < jump < NOISE_JUMP_DB
            if ok:
                h.append(round(float(noise_db), 1))      # a faulty reading is kept out of what counts as normal
                del h[:-NOISE_HISTORY]
                self.hist.pop(key + "|odd", None)
            else:
                # a lasting change (a new LNA, filter or aerial) is not a fault: once NOISE_NEW_NORMAL passes in a row
                # agree with each other, they become the new normal.  Without this the dipole warned "noise up 33 dB"
                # after every pass from 9 Dec 2026 on, because no reading was ever let into its history.
                odd = self.hist.setdefault(key + "|odd", [])
                if odd and abs(statistics.median(odd) - noise_db) > NOISE_JUMP_DB / 2:
                    odd.clear()
                odd.append(round(float(noise_db), 1))
                if len(odd) >= NOISE_NEW_NORMAL:
                    self.hist[key] = list(odd)
                    self.hist.pop(key + "|odd", None)
                    jump = None                          # settled: no warning for this pass
            self.status[rx] = {"noise": round(float(noise_db), 1), "normal": None if normal is None else round(normal, 1),
                               "gain": round(float(gain), 1), "t": int(self.clock()), "ok": ok}
            self._save()
        if jump is not None and jump >= NOISE_JUMP_DB:
            who = RX_NAMES.get(rx, rx)
            self._say("noise|" + rx, f"{who}: background noise up {jump:.0f} dB",
                      f"During the {name or 'satellite'} pass the background noise at {freq_mhz:.1f} MHz was {noise_db:.0f} dB, "
                      f"{jump:.0f} dB above its usual {normal:.0f} dB at the same gain. Something new is getting in: check the "
                      f"aerial lead and its plugs (loose, wet or damaged), or a new noise source near the aerial.")
        elif jump is not None and jump <= -NOISE_DROP_DB:
            who = RX_NAMES.get(rx, rx)
            self._say("quiet|" + rx, f"{who}: aerial not connected?",
                      f"During the {name or 'satellite'} pass the background noise at {freq_mhz:.1f} MHz was {noise_db:.0f} dB, "
                      f"{-jump:.0f} dB below its usual {normal:.0f} dB at the same gain - the receiver is hearing only itself. "
                      f"First unplug the receiver's USB for 10 seconds and plug it back in - a dongle's tuner can lock up after a cold "
                      f"night and only a power cycle frees it (this happened on 2 Dec). If that does not help, check the aerial lead "
                      f"is plugged in at both ends.")
        return jump

    def deaf(self, rx, noise_db, gain):
        """Mid-pass check, no side effects: is this background noise so far below the receiver's usual at this gain
        that it can only be hearing itself (a stuck tuner or a dead aerial input)?"""
        if noise_db is None or gain is None:
            return False
        with self._lock:
            h = list(self.hist.get(f"{rx}|{round(float(gain))}", []))
        if len(h) < NOISE_MIN_HISTORY:
            return False
        return float(noise_db) - statistics.median(h) <= -NOISE_DROP_DB

    def overloads(self, count):
        """The RSP2's running total of ADC overload events (called now and then)."""
        if count is None:
            return
        now = self.clock()
        self._ov.append((now, int(count)))
        self._ov = [x for x in self._ov if now - x[0] <= OVERLOAD_WINDOW_S]
        if len(self._ov) >= 2:
            n = self._ov[-1][1] - self._ov[0][1]
            if n < 0:                                    # the receiver was re-opened and its count started again
                self._ov = self._ov[-1:]
            elif n >= OVERLOAD_LIMIT:
                self._say("overload", "Main receiver overloading",
                          f"{n} overload events in the last {OVERLOAD_WINDOW_S // 60} minutes. Turn the RF gain down, or check "
                          f"for a strong transmitter close by (your hotspot?) or a fault on the aerial side.")

    def adsb(self, running, msgs):
        """ADS-B on or off, and its running message count."""
        now = self.clock()
        if not running or msgs is None:
            self._adsb = None
            return
        if self._adsb is None or msgs < self._adsb[1] or msgs > self._adsb[1]:
            self._adsb = (now, msgs)                     # something heard (or the counter restarted): start again
            return
        hour = time.localtime(now).tm_hour
        if now - self._adsb[0] >= ADSB_SILENT_S and ADSB_DAY[0] <= hour < ADSB_DAY[1]:
            self._say("adsb", "ADS-B: no aircraft heard",
                      f"ADS-B has been running for {int((now - self._adsb[0]) // 60)} minutes without a single message. "
                      f"Check the RF gain (aircraft usually need 80-100%) and the 1090 MHz aerial lead.")
