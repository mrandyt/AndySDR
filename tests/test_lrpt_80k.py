"""13 Dec: a pass that hardly decodes at 72k is decoded again at 80k (Meteor-M N2-4 has used both rates)."""
import io, os, sys, tempfile, threading, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from andysdr import decoders as D

def run(locks_at):
    calls = []
    class P:
        def __init__(s, a):
            pipe, out = a[1], a[4]
            calls.append(pipe)
            os.makedirs(os.path.join(out, "MSU-MR"), exist_ok=True)
            n = 5_000_000 if pipe == locks_at else 20_000
            with open(os.path.join(out, "meteor_m2-x_lrpt.cadu"), "wb") as f:
                f.write(b"\0" * n)
            s.stdout = io.BytesIO(f"fake {pipe}\n".encode())
        def wait(s): return 0
    D._popen = lambda a, **k: P(a)
    D.find_exe = lambda *a, **k: "satdump"
    m = D.DecoderManager.__new__(D.DecoderManager)
    tmp = tempfile.mkdtemp()
    m.settings = {}; m.images_dir = tmp; m.pass_key = None; m.pass_done = None; m.pass_northbound = False
    logs = []; m.log = logs.append
    rec = os.path.join(tmp, "lrpt_test_240k.wav"); open(rec, "wb").close()
    m._run_satdump(rec)
    for _ in range(100):
        if any("SatDump finished" in x for x in logs): break
        time.sleep(0.05)
    out = os.path.join(tmp, "lrpt_test_240k")
    return calls, os.path.getsize(os.path.join(out, "meteor_m2-x_lrpt.cadu")), os.path.isdir(out + "_80k"), logs

c, size, left, logs = run("meteor_m2-x_lrpt_80k")
assert c == ["meteor_m2-x_lrpt", "meteor_m2-x_lrpt_80k"], c
assert size == 5_000_000 and not left, (size, left)
assert any("80k decoded more" in x for x in logs)
c, size, left, logs = run("meteor_m2-x_lrpt")
assert c == ["meteor_m2-x_lrpt"], "a good 72k pass is not decoded twice"
assert size == 5_000_000
c, size, left, logs = run("none")
assert c == ["meteor_m2-x_lrpt", "meteor_m2-x_lrpt_80k"] and size == 20_000 and not left, "neither: keep 72k, tidy 80k"
print("lrpt 80k fallback ok")

# a poor pass keeps its raw recording; a good one deletes it; only the newest few recordings stay
import glob as _g
d = tempfile.mkdtemp()
for i in range(9):
    f = os.path.join(d, f"lrpt_2026121{i}_000000_240k.wav"); open(f, "wb").close(); os.utime(f, (1000 + i, 1000 + i))
D._prune_lrpt_recordings(d)
left = sorted(os.path.basename(f) for f in _g.glob(os.path.join(d, "*.wav")))
assert len(left) == D.LRPT_KEEP_RECORDINGS and left[0].startswith("lrpt_20261213"), left
print("lrpt recordings pruned ok")
