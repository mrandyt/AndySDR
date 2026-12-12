"""Meteor nights: every ping goes into one replay recording (RECORDINGS tab), 1 s before to 0.5 s after each ping."""
import os, sys, tempfile, time, wave
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import numpy as np
from andysdr import config, rx3 as R

fails = []
def check(name, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + name, "" if ok else extra)
    if not ok: fails.append(name)

tmp = tempfile.mkdtemp(); config.data_dir = lambda: tmp
r = R.Rx3.__new__(R.Rx3); r._log = lambda t: None
t0 = time.mktime((2026, 12, 13, 23, 10, 0, 0, 0, -1))
tone = (0.01 * np.sin(2 * np.pi * 1000 * np.arange(48000 * 3) / 48000)).astype(np.float32)
r._ping_hist(np.zeros(48000 * 20, np.float32))          # long quiet: only the last 10 s are kept
check("only the last few seconds are kept in memory", len(r._phist) == 48000 * 10)
r._ping_hist(tone)
r._ping_save({"t": t0, "secs": 0.4, "snr": 14.0, "doppler": 20})
r._ping_save({"t": t0 + 600, "secs": 0.2, "snr": 11.0, "doppler": -10})
night = os.path.join(tmp, "recordings", "meteors_20261213_night.wav")
check("one replay file for the night", os.path.exists(night), os.listdir(os.path.join(tmp, "recordings")))
w = wave.open(night); n = w.getnframes(); rate = w.getframerate(); x = np.frombuffer(w.readframes(n), "<i2"); w.close()
exp = int(16000 * (0.4 + 1.6)) + int(16000 * 0.2 + 16000 * 1.6) + 2 * int(16000 * 0.3)
check("both pings saved, readable while still open (header kept up to date)", rate == 16000 and abs(n - exp) < 50, (n, exp))
check("each ping is brought up to the same level", 0.7 < np.max(np.abs(x)) / 32767 < 0.85)
r._ping_save({"t": t0 + 4 * 3600, "secs": 0.3, "snr": 12.0, "doppler": 0})    # 03:10 the next morning
check("a ping after midnight goes in the same night's file", len(os.listdir(os.path.join(tmp, "recordings"))) == 1)
r._ping_close()
r2 = R.Rx3.__new__(R.Rx3); r2._log = lambda t: None; r2._ping_hist(tone)
r2._ping_save({"t": t0 + 3600, "secs": 0.3, "snr": 12.0, "doppler": 0})   # AndySDR restarted in the night
check("a restart in the night carries on in a part 2, never overwriting", sorted(os.listdir(os.path.join(tmp, "recordings"))) ==
      ["meteors_20261213_night.wav", "meteors_20261213_night_part2.wav"], os.listdir(os.path.join(tmp, "recordings")))
r2._ping_save({"t": t0 + 3700, "secs": 0.3, "snr": 12.0, "doppler": 0})
check("... and keeps adding to that part", len(os.listdir(os.path.join(tmp, "recordings"))) == 2)
r2._ping_close()
r3 = R.Rx3.__new__(R.Rx3); r3._log = lambda t: None
r3._ping_save({"t": t0, "secs": 0.3})
check("no audio yet: nothing written, no error", len(os.listdir(os.path.join(tmp, "recordings"))) == 2)

print("ALL PASS" if not fails else "FAILED: " + "; ".join(fails))
sys.exit(1 if fails else 0)
