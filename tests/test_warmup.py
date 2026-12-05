import os, sys, tempfile, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from andysdr.warmup import WarmupLog, WARM_S

p = os.path.join(tempfile.mkdtemp(), "warmup.json")
w = WarmupLog(p)
K = "sdrplay:TEST"

# nothing learned yet
w.opened(K)
assert w.predict_ppm(K) == 0.0
assert w.warming(K)

# feed several sessions: at ~1 min after open the carrier is ~+3000 Hz at 1.537 GHz (~1.95 ppm)
F = 1_537_100_000
for sess in range(4):
    w.dev_open[K] = time.time() - 70          # pretend we are 70 s into warm-up
    w.record(K, F, 3000)
pp = w.predict_ppm(K, age=70)
assert 1.5 < pp < 2.5, pp
# the predicted Hz shift at this band is about +3000
shift = F * pp / 1e6
assert 2500 < shift < 3500, shift

# wild readings are ignored
w.dev_open[K] = time.time() - 70
before = len(w.data[K]["1"])
w.record(K, F, 9_000_000)                      # ~5800 ppm - nonsense
assert len(w.data[K]["1"]) == before

# after warm-up window, no correction and not warming
w.dev_open[K] = time.time() - (WARM_S + 10)
assert w.predict_ppm(K) == 0.0
assert not w.warming(K)

# persistence
w2 = WarmupLog(p)
assert w2.predict_ppm(K, age=70) == pp
print("curve", w2.curve(K))
print("warmup OK")
