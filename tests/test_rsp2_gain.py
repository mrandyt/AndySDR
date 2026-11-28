"""RSP2 RF gain: the total gain changes smoothly across the knob (no LNA-step jumps), every split stays inside the
IF stage's 20-59 dB range, and the LNA states come from the SDRplay API table."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from andysdr import sdrplay as S

fails = 0


def check(name, ok, extra=""):
    global fails
    print(("PASS " if ok else "FAIL ") + name, "" if ok else extra)
    fails += 0 if ok else 1


def sweep(freq, hi_z=False):
    return [S.rsp2_gain_split(i / 100, freq, hi_z) for i in range(101)]


for freq, hz in [(167.9e6, False), (137.9e6, False), (433e6, False), (868e6, False), (1090e6, False), (7.1e6, True)]:
    rows = sweep(freq, hz)
    steps = [abs(rows[i][2] - rows[i - 1][2]) for i in range(1, len(rows))]
    check(f"{freq/1e6:.1f} MHz: total gain changes by 1 dB or less per knob step", max(steps) <= 1, str(max(steps)))
    check(f"{freq/1e6:.1f} MHz: IF stage stays within 20-59 dB", all(20 <= r[1] <= 59 for r in rows))
    tot = [r[2] for r in rows]
    check(f"{freq/1e6:.1f} MHz: more knob never means less gain", all(tot[i] <= tot[i - 1] for i in range(1, len(tot))))

# the table values themselves (0-420 MHz, Port A/B)
check("LNA table 0-420 MHz is the API's", S.rsp2_lna_table(167.9e6) == [0, 10, 15, 21, 24, 34, 39, 45, 64])
check("Hi-Z below 60 MHz uses its own table", S.rsp2_lna_table(7.1e6, True) == [0, 6, 12, 18, 37])

# the old mapping jumped by about 11 dB between 31% and 32% at 168 MHz; the new one does not
old = lambda p: (round((1 - p) ** 1.5 * 8), round(20 + (1 - p) * 39))
L = [0, 10, 15, 21, 24, 34, 39, 45, 64]
old_total = lambda p: L[old(p)[0]] + old(p)[1]
check("the old mapping had a large jump at 168 MHz (for comparison)", abs(old_total(0.32) - old_total(0.31)) >= 10,
      str((old_total(0.31), old_total(0.32))))

print("ALL PASSED" if fails == 0 else f"{fails} FAILED")
sys.exit(1 if fails else 0)
