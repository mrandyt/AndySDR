"""A lasting noise change (gain 16 -> 49.6 on the dipole, 9 Dec 2026) becomes the new normal after 3 agreeing passes,
instead of warning 'noise up 33 dB' after every pass for ever.  A one-off jump still warns."""
import os, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from andysdr.health import StationHealth  # noqa: E402

said, t = [], [1_800_000_000.0]
def tick(): t[0] += 7200
h = StationHealth(os.path.join(tempfile.mkdtemp(), "h.json"), alert=lambda a, b: said.append(a), clock=lambda: t[0])
for n in (-69, -69.5, -68.8, -69.2):
    h.pass_noise("rx2", n, 50); tick()
assert said == []
h.pass_noise("rx2", -36, 50); tick()
assert len(said) == 1 and "up 33" in said[0], said          # first jump: warned
h.pass_noise("rx2", -35, 50); tick()
h.pass_noise("rx2", -36.5, 50); tick()                       # third agreeing pass: becomes normal
n0 = len(said)
for n in (-36, -35.5, -36.2):
    h.pass_noise("rx2", n, 50); tick()
assert len(said) == n0, said                                 # no more warnings
h.pass_noise("rx2", -10, 50); tick()
assert len(said) == n0 + 1                                   # a new real jump still warns
print("PASS lasting change becomes normal; one-off jumps still warn")
print("ALL OK")
