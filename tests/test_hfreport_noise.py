"""HF survey report: steady lines that look like local noise are marked, so the real stations stand out.
  - a line outside every radio service, heard in nearly every sweep round the clock, is "probably local noise"
  - a run of equally steady lines side by side (a hump) is folded into ONE noise row
  - real stations (a medium-wave broadcaster on all day, the time signal, a CB channel) are never marked
  - the phone summary and the HTML do not count noise as stations and the strength scale ignores it"""
import os
import sys
import tempfile
import time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ["HOME"] = tempfile.mkdtemp()
os.environ["USERPROFILE"] = os.environ["HOME"]
from andysdr import hfreport  # noqa: E402

fails = []


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)


# a whole local day, so "the hours the survey covered" is 24
T0 = time.mktime((2026, 12, 18, 8, 0, 0, 0, 0, -1))
T1 = T0 + 86400
SWEEPS = 1000


def row(f, count, peak, hours, first=T0, last=T1):
    h = [0] * 24
    for x in hours:
        h[x] = max(1, count // max(1, len(hours)))
    return {"freq": f, "count": count, "peak": peak, "first": first, "last": last, "hours": h, "off": 0}


ALL = range(24)

# ---- hours_covered ------------------------------------------------------------------------------------------------
check("a whole day covers 24 hours", hfreport.hours_covered(T0, T1) == 24)
check("a two-hour run covers 2 clock hours", hfreport.hours_covered(T0, T0 + 7200) == 2)
_a = time.mktime((2026, 12, 19, 6, 25, 0, 0, 0, -1))
_b = time.mktime((2026, 12, 19, 8, 0, 0, 0, 0, -1))
check("a run 06:25-08:00 (report made on the hour) covers hours 6 and 7 only", hfreport.hours_covered(_a, _b) == 2)
_rep = hfreport.build([row(23_400_000, 1515, -45.0, [6, 7], _a, _b)], 1515, 5000, _a, _b, 150_000, 28_000_000)
check("a steady line heard in both hours of a 06:25-08:00 run is marked noise (real 08:00 report)",
      _rep["stations"][0]["noise"] is True)
check("never less than 1", hfreport.hours_covered(T0, T0) == 1)

# ---- classify: the steady-line rule -------------------------------------------------------------------------------
check("steady line in no service band, round the clock = noise",
      hfreport.classify(23_400_000, 99.0, SWEEPS, hours_frac=1.0)[0] == hfreport.NOISE_TYPE)
check("same line but only heard part of the day = NOT noise (could be a real utility)",
      hfreport.classify(23_400_000, 99.0, SWEEPS, hours_frac=0.4)[0] == "Utility / unidentified")
check("same line heard in only 60% of sweeps = NOT noise",
      hfreport.classify(23_400_000, 60.0, SWEEPS, hours_frac=1.0)[0] == "Utility / unidentified")
check("too few sweeps to judge = NOT noise", hfreport.classify(23_400_000, 100.0, 3, hours_frac=1.0)[0] == "Utility / unidentified")
check("a medium-wave broadcaster on all day is NOT noise",
      hfreport.classify(693_000, 92.0, SWEEPS, hours_frac=1.0)[0].startswith("AM broadcast"))
check("the time signal on all day is NOT noise", hfreport.classify(10_000_000, 99.0, SWEEPS, hours_frac=1.0)[0] == "Time signal")
check("a CB channel on all day is NOT noise (CEPT 27 MHz and UK 27/81)",
      hfreport.classify(27_100_000, 99.0, SWEEPS, hours_frac=1.0)[0].startswith("CB")
      and hfreport.classify(27_780_000, 99.0, SWEEPS, hours_frac=1.0) == ("CB radio (UK 27/81)", "CB 27/81 MHz")
      and hfreport.mode_of(27_780_000, "CB radio (UK 27/81)") == "Voice")
check("noise is shown as Interference", hfreport.mode_of(23_400_000, hfreport.NOISE_TYPE, 99.0, SWEEPS) == "Interference"
      and hfreport.mode_of(1_450_000, hfreport.COMB_TYPE, 80.0, SWEEPS) == "Interference")

# ---- build: a realistic day ---------------------------------------------------------------------------------------
rows = [
    row(23_400_000, 998, -45, ALL), row(24_000_000, 998, -42, ALL),       # two steady lines on the dial
    row(19_320_000, 640, -64, ALL),                                       # a weak line, heard in 64% of sweeps all day
    row(693_000 + 2000, 920, -43, ALL),                                   # BBC-like MW broadcaster, on all day (0.695 MHz)
    row(3_855_000, 600, -27, range(8, 24)),                               # DWD fax: strong, comes and goes
    row(3_413_000, 290, -28, [21, 22, 23, 0, 1, 2, 3]),                   # VOLMET at night
    row(7_165_000, 20, -75, [20, 21]),                                    # a weak amateur
]
# a hump: 1.430 - 1.495 MHz, 14 lines, all at about -48 dB, each heard in about the same number of sweeps, round the clock
hump = [row(1_430_000 + 5000 * i, 780 + (i % 4) * 10, -48.0 - (i % 3) * 0.7, ALL) for i in range(14)]
rep = hfreport.build(rows + hump, sweeps=SWEEPS, step=5000, t0=T0, t1=T1, lo=150_000, hi=28_000_000)
by = {s["freq"]: s for s in rep["stations"]}
check("the 14-line hump is folded into ONE row", len([s for s in rep["stations"] if s["type"] == hfreport.COMB_TYPE]) == 1)
comb = [s for s in rep["stations"] if s["type"] == hfreport.COMB_TYPE][0]
check("the hump row names its range and line count", "1.430-1.495 MHz" in comb["name"] and "14 lines" in comb["name"])
check("the hump row is flagged noise and counts 13 folded rows", comb["noise"] and rep["folded"] >= 13)
check("23.400 and 24.000 MHz flagged as noise", by[23_400_000]["noise"] and by[24_000_000]["noise"]
      and by[23_400_000]["type"] == hfreport.NOISE_TYPE)
check("a weak line heard in only 64% of sweeps is NOT flagged (stays unidentified)",
      not by[19_320_000]["noise"] and by[19_320_000]["type"] == "Utility / unidentified")
check("noise rows show 'Steady' and no bars", by[23_400_000]["strength"] == "Steady" and by[23_400_000]["bars"] == 0)
check("the MW broadcaster is NOT flagged", not by[695_000]["noise"] and by[695_000]["type"].startswith("AM broadcast"))
check("fax, VOLMET and the amateur are NOT flagged", not by[3_855_000]["noise"] and not by[3_413_000]["noise"] and not by[7_165_000]["noise"])
check("noise count in the report = 3 (hump + 23.400 + 24.000)", rep["noise"] == 3)
check("strength is judged against the real stations: the strongest real one is Strong, 4 bars",
      by[3_855_000]["strength"] == "Strong" and by[3_855_000]["bars"] == 4)
check("the weak amateur is the weakest real station", by[7_165_000]["strength"] == "Weak")

# ---- real stations that only look alike are not folded ------------------------------------------------------------
var = [row(1_000_000 + 9000 * i, 900 - 80 * i, -40 - 7 * i, ALL) for i in range(5)]    # nine kHz apart, very different levels
rep2 = hfreport.build(var, sweeps=SWEEPS, step=5000, t0=T0, t1=T1, lo=150_000, hi=28_000_000)
check("MW stations at different levels are not folded into a hump", len(rep2["stations"]) == 5 and rep2["noise"] == 0)
night = [row(1_400_000 + 5000 * i, 800, -48, [0, 1, 2]) for i in range(6)]            # same level, but only 3 hours of the day
rep3 = hfreport.build(night, sweeps=SWEEPS, step=5000, t0=T0, t1=T1, lo=150_000, hi=28_000_000)
check("equal-level lines heard only at night are not a hump", len(rep3["stations"]) == 6 and rep3["noise"] == 0)
three = [row(1_400_000 + 5000 * i, 800, -48, ALL) for i in range(3)]
rep4 = hfreport.build(three, sweeps=SWEEPS, step=5000, t0=T0, t1=T1, lo=150_000, hi=28_000_000)
check("only 3 steady lines side by side: not folded (needs 4)", len(rep4["stations"]) == 3)

# ---- the phone summary --------------------------------------------------------------------------------------------
txt = hfreport.summary_text(rep)
check("summary counts the real stations only (5, not the 3 noise rows)", txt.startswith("5 stations"))
check("summary says how many steady lines look like local noise", "3 steady lines look like local noise" in txt)
check("strongest in the summary is a real station (3.855 MHz), not a noise line", "3.855 MHz" in txt and "23.400" not in txt)
only_noise = hfreport.build([row(23_400_000, 998, -45, ALL), row(24_000_000, 998, -42, ALL)], sweeps=SWEEPS, step=5000,
                            t0=T0, t1=T1, lo=150_000, hi=28_000_000)
check("only noise: the summary says no stations", hfreport.summary_text(only_noise).startswith("No stations found, only 2 steady lines"))
check("nothing at all still says so", hfreport.summary_text(hfreport.build([], sweeps=SWEEPS, step=5000, t0=T0, t1=T1, lo=150_000, hi=28_000_000))
      == "No signals found in the last 24 hours.")

# ---- html and csv -------------------------------------------------------------------------------------------------
html = hfreport.to_html(rep)
check("html: grey noise rows and the explanation", "class=z" in html and "local noise" in html)
check("html: header counts real stations", "<b>%d</b> stations, one line each" % (len(rep["stations"]) - rep["noise"]) in html)
check("html: band header mentions noise lines", "noise line" in html)
csv = hfreport.to_csv(rep)
check("csv still has one line per row plus a header", len(csv.strip().splitlines()) == len(rep["stations"]) + 1)
check("csv carries the noise type", hfreport.NOISE_TYPE in csv and hfreport.COMB_TYPE in csv)

print("\nALL PASS" if not fails else "\nFAILED: " + ", ".join(fails))
sys.exit(1 if fails else 0)
