"""When the weather fax decoder only makes junk (static, RTTY) three times in a row: a decoder that Auto-identify started
is stopped and not started again on that frequency for 10 minutes; a scheduled capture or a memory channel you chose
keeps listening."""
import os
import sys
import tempfile
import time

home = tempfile.mkdtemp()
os.environ["HOME"] = home
os.environ["APPDATA"] = home
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from andysdr.config import Settings  # noqa: E402
from andysdr.engine import Radio  # noqa: E402

ok = True


def check(name, cond, extra=""):
    global ok
    print(("PASS " if cond else "FAIL ") + name + ((" - " + str(extra)) if extra and not cond else ""))
    ok = ok and bool(cond)


s = Settings()
s["device"] = "sim"
s["auto_identify"] = False
r = Radio(s)
r.start()
time.sleep(1.0)
r.set_frequency(4581100, "USB")
starts, stops = [], []


def fake_start(d, sub="auto"):
    starts.append(d)
    r.decoders.active, r.decoders.sub = d, sub
    return True


def fake_stop():
    stops.append(1)
    r.decoders.active = None


r.decoders.start = fake_start
r.decoders.stop = fake_stop
WEFAX = {"kind": "WEFAX", "label": "Weather fax (WEFAX)", "decoder": "wefax", "sub": "auto", "mode": None, "conf": 0.8,
         "snr": 25.0, "bw": 2.5, "duty": 1.0, "cv": 0.1, "stable": True}

# 1. Auto-identify started it
r.s["auto_identify"] = True
r.job = None
r.decoders.active, r.auto_owned = "wefax", True
r.decoders.junk_hook("wefax")                      # what the decoder does after three junk pictures
check("the hook only notes it (audio thread)", not stops)
r._handle_junk()
check("Auto-identify stops the decoder it started", stops == [1] and r.decoders.active is None and not r.auto_owned)
r._auto_apply(dict(WEFAX))
check("the same signal does not start it again", starts == [], starts)
r.set_frequency(7646000, "USB")
time.sleep(0.6)                                    # the engine thread applies the tune
r._auto_apply(dict(WEFAX))
check("another frequency is not blocked", starts == ["wefax"], starts)

# 2. a scheduled capture / memory channel (not started by Auto-identify) keeps listening
stops.clear()
r.decoders.active, r.auto_owned = "wefax", False
r.decoders.junk_hook("wefax")
r._handle_junk()
check("a decoder you or the scheduler started is left running", not stops and r.decoders.active == "wefax")

# 3. the block runs out after 10 minutes
r.auto_block[("wefax", int(r.freq // 1000))] = time.time() - 1
r.decoders.active = None
starts.clear()
r._auto_apply(dict(WEFAX))
check("after the block runs out it may start again", starts == ["wefax"], starts)

r.stop()
print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
