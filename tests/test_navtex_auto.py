"""NAVTEX auto-listen (2.3.7): the HF survey hears something on 518 / 490 / 4209.5 kHz, the radio stops sweeping, tunes
the channel in USB, reads the messages, then hands the radio back and the survey carries on where it left off."""
import os
import sys
import tempfile
import time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ["HOME"] = tempfile.mkdtemp()
os.environ["USERPROFILE"] = os.environ["HOME"]
from andysdr import navtex  # noqa: E402
from andysdr.engine import Radio  # noqa: E402

fails = []


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)


# ---- which survey lines are NAVTEX -------------------------------------------------------------------------------
cf = navtex.channel_for
check("518 kHz: the 520 kHz survey bin counts, 515 kHz does not", cf(520_000)["id"] == "518" and cf(518_000)["id"] == "518" and cf(515_000) is None)
check("490 kHz bin", cf(490_000)["id"] == "490" and cf(485_000) is None and cf(495_000) is None)
check("4209.5 kHz: the 4210 kHz bin counts, 4205 (DSC area) does not", cf(4_210_000)["id"] == "4209" and cf(4_205_000) is None)
check("dial settings put the tone on the channel (USB, 1 kHz)", all(c["centre"] - c["freq"] == 1000 for c in navtex.CHANNEL_LIST)
      and all(navtex.active(c["freq"], "USB") for c in navtex.CHANNEL_LIST))


class Settings(dict):
    def save(self):
        self["_saved"] = self.get("_saved", 0) + 1


class Mem:
    def scan_list(self):
        return []


class Dec:
    active = None


class F8:
    on = False


clk = [time.time()]


def make(auto=True):
    r = Radio.__new__(Radio)
    r.s = Settings(hf_daily={"on": True, "at": "08:00"})
    if not auto:
        r.s["navtex_auto"] = False
    r.memory, r.decoders, r.ft8hop = Mem(), Dec(), F8()
    r.dev, r.job, r.rec, r.survey = object(), None, None, None
    r.scan = {"state": "manual"}
    r.last_user = 0.0
    r.freq, r.mode, r.channel = 7_000_000, "AM", None
    r.scheduler_busy = lambda: False
    r.call = lambda fn: fn()
    r._push_state = lambda *a, **k: None
    r.events = []
    r._emit = lambda k, p: r.events.append((k, p))
    r.started, r.tuned = [], []
    r._nvx, r._nvx_cool = None, {}
    r._hf_stash = None
    r.navtex = navtex.Navtex(clock=lambda: clk[0])
    r._stop_scan = Radio._stop_scan.__get__(r)

    def tune(f, mode=None, force=False):
        r.tuned.append((f, mode))
        r.freq = f
        if mode:
            r.mode = mode
        return True
    r._tune = tune

    def start(lo, hi, step, mode, sm, dur, tag=None, resume=None):
        r.started.append((lo, hi, step, mode, sm, tag, resume))
        r.survey = resume or {"tag": tag, "t0": clk[0], "lo": lo, "hi": hi, "step": step, "mode": mode, "sweeps": 0,
                              "visits": 0, "rows": {}, "hops": [lo, lo + 8_000_000], "gain": 20, "thr": 8, "antenna": ""}
        r.scan = {"state": "search"}
    r.start_search = start
    return r


def surveying(r, rows):
    """An HF survey that is sweeping, with these rows {freq: seconds ago it was last heard}."""
    now = clk[0]
    r.survey = {"tag": "hf", "t0": now - 3600, "lo": 150000, "hi": 28000000, "step": 5000, "mode": "AM", "sweeps": 900, "visits": 0,
                "rows": {f: {"count": 4, "peak": -70.0, "first": now - 600, "last": now - ago, "hours": [0] * 24, "off": 0}
                         for f, ago in rows.items()}, "hops": [150000, 8000000], "gain": 20, "thr": 8, "antenna": ""}
    r.scan = {"state": "search"}
    return r.survey


# ---- the survey hears NAVTEX: it listens ------------------------------------------------------------------------
r = make()
sv = surveying(r, {4_210_000: 8, 9_000_000: 2})
r._navtex_clock(clk[0])
check("heard on 4209.5 kHz: survey set aside, 4208.5 kHz tuned in USB, listening",
      r.survey is None and r._hf_stash is sv and r.tuned == [(4_208_500, "USB")] and r._nvx and r._nvx["id"] == "4209")
check("the screen is told", any(k == "event" and "4209.5" in p["text"] for k, p in r.events))
check("the survey does not restart while listening", Radio._hf_idle.__get__(r)(clk[0] + 3600) is False)

r = make()
surveying(r, {4_205_000: 5, 520_000: 500})                 # DSC distress area, and a 518 line heard 8 minutes ago
r._navtex_clock(clk[0])
check("a line next to the channel, or one heard long ago, does not start a listen", r._nvx is None and not r.tuned)

r = make(auto=False)
surveying(r, {490_000: 3})
r._navtex_clock(clk[0])
check("automatic listening switched off: nothing", r._nvx is None and r.survey is not None)

r = make()
surveying(r, {490_000: 3})
r.last_user = clk[0] - 60
r._navtex_clock(clk[0])
check("you used the radio a minute ago: leave it alone", r._nvx is None and r.survey is not None)
r = make()
surveying(r, {490_000: 3})
r.job = {"id": "pass"}
r._navtex_clock(clk[0])
check("a satellite pass is on: leave it alone", r._nvx is None)
r = make()
r.survey = None
r.scan = {"state": "manual"}
r._hf_stash = {"tag": "hf", "rows": {490_000: {"last": clk[0]}}}
r._navtex_clock(clk[0])
check("a survey that is not sweeping does not start a listen", r._nvx is None)

# ---- a false alarm ----------------------------------------------------------------------------------------------
r = make()
sv = surveying(r, {520_000: 4})
t = clk[0]
r._navtex_clock(t)
r._navtex_clock(t + 30)
check("still listening after 30 s without tones", r._nvx is not None)
r._navtex_clock(t + 61)
check("no tones after 60 s: it ends, with a 30 minute cooldown for that channel",
      r._nvx is None and abs(r._nvx_cool["518"] - (t + 61 + 1800)) < 1 and any("not NAVTEX" in p["text"] for k, p in r.events if k == "event"))
r.survey = None
r.scan = {"state": "manual"}
r._hf_clock(t + 2000)                                     # idle again: the same survey carries on
check("the survey carries on with its own rows afterwards", r.started and r.started[-1][6] is sv and r.survey is sv)
surveying(r, {520_000: 1})
r._navtex_clock(t + 100)
check("cooldown: the same line does not start another listen", r._nvx is None)
clk[0] = t + 61 + 1801
surveying(r, {520_000: 3})
r._navtex_clock(clk[0])
check("after the cooldown it may listen again", r._nvx is not None)

# ---- a real broadcast --------------------------------------------------------------------------------------------
MSG = "ZCZC EA42\nWZ 1234 THAMES GALE WARNING. SW 8 AT 0600 UTC.\nNNNN"
audio = navtex.encode(MSG, centre=1000)
r = make()
surveying(r, {490_000: 2})
clk[0] = time.time()
r._navtex_clock(clk[0])
got = []
step = 4800
for i in range(0, len(audio), step):
    clk[0] += step / 48000.0
    for m in r.navtex.feed(audio[i:i + step]):
        r._navtex_emit(m)
check("tones are noticed while the message comes in", r.navtex.last_tones > 0 and r.navtex.tones_now(10))
nav = [p for k, p in r.events if k == "navtex"]
check("the message is read and sent out", len(nav) == 1 and nav[0]["who"] == "EA42" and "GALE WARNING" in nav[0]["text"] and nav[0]["freq"] == 489_000)
check("it is counted", r._nvx["msgs"] == 1)
r._navtex_clock(clk[0] + 20)
check("still listening 20 s after the last tone", r._nvx is not None)
r._navtex_clock(clk[0] + 80)
check("tones gone for 75 s: broadcast over, 1 message, 6 minute cooldown",
      r._nvx is None and abs(r._nvx_cool["490"] - (clk[0] + 80 + 360)) < 1
      and any("1 message" in p["text"] and "broadcast is over" in p["text"] for k, p in r.events if k == "event"))

# ---- a message cut off by the signal fading is kept, marked incomplete ------------------------------------------
LONG = "ZCZC EA43\n" + "WZ 1235 PLEASE KEEP A GOOD LOOKOUT FOR FISHING VESSELS IN THE AREA OF THE THAMES ESTUARY.\n" * 3 + "NNNN"
audio = navtex.encode(LONG, centre=1000)
r = make()
surveying(r, {490_000: 2})
r._navtex_clock(clk[0])
cut = int(len(audio) * 0.55)
for i in range(0, cut, step):
    clk[0] += step / 48000.0
    for m in r.navtex.feed(audio[i:i + step]):
        r._navtex_emit(m)
r._navtex_clock(clk[0] + 100)
nav = [p for k, p in r.events if k == "navtex"]
check("a cut-off message is saved as incomplete", len(nav) == 1 and "incomplete" in nav[0]["to"] and "KEEP A GOOD LOOKOUT" in nav[0]["text"])

# ---- someone else takes the radio -------------------------------------------------------------------------------
r = make()
surveying(r, {490_000: 2})
r._navtex_clock(clk[0])
r.last_user = clk[0] + 5
r._navtex_clock(clk[0] + 6)
check("you take the radio: the listen ends at once, no cooldown", r._nvx is None and r._nvx_cool["490"] == clk[0] + 6)
r = make()
surveying(r, {490_000: 2})
r._navtex_clock(clk[0])
r.job = {"id": "meteor"}
r._navtex_clock(clk[0] + 2)
check("a satellite pass starts: the listen ends", r._nvx is None)
r = make()
surveying(r, {490_000: 2})
r._navtex_clock(clk[0])
r.navtex.last_tones = clk[0]
r._navtex_clock(clk[0] + 13 * 60)
check("a listen never lasts longer than 12 minutes", r._nvx is None)

# ---- settings ---------------------------------------------------------------------------------------------------
r = make()
r.set_navtex_auto(False)
check("automatic listening can be switched off and is saved", r.s["navtex_auto"] is False and r.s.get("_saved"))

print("\n%d failed" % len(fails) if fails else "\nall passed")
sys.exit(1 if fails else 0)
