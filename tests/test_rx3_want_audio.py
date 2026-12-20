"""The discone makes sound whenever a screen viewing it has its sound on - not through a flag that leaving manual tuning
(or a decoder / zombie change) switches off for good (20 Dec 2026: silent on DMR and on Radio 1 until AndySDR was restarted)."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from andysdr import rx3 as R

fails = []
def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok: fails.append(name)

r = R.Rx3.__new__(R.Rx3)
check("no flag, no listener: silent", r.want_audio is False)
r.want_audio = True
check("explicit flag still works", r.want_audio is True)
r.want_audio = False
listening = {"on": False}
r.listeners_fn = lambda: listening["on"]
check("nobody listening: silent", r.want_audio is False)
listening["on"] = True
check("a screen listening: sound, whatever the flag says", r.want_audio is True)
r.want_audio = False                                   # leaving manual tuning clears the flag...
check("... and clearing the flag does not silence a listening screen", r.want_audio is True)
listening["on"] = False
check("the listener leaves: silent again", r.want_audio is False)
r.listeners_fn = lambda: 1 / 0
check("a broken listener check never raises", r.want_audio is False)
print("ALL PASS" if not fails else "FAILED: " + "; ".join(fails)); sys.exit(1 if fails else 0)
