"""Station health: pass noise jumps, overload bursts and silent ADS-B are reported once; normal readings are not."""
import os
import sys
import tempfile
import time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from andysdr.health import StationHealth  # noqa: E402

fails = []


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)


said = []
t = [1_800_000_000.0]
path = os.path.join(tempfile.mkdtemp(), "health.json")
h = StationHealth(path, alert=lambda a, b: said.append(a), clock=lambda: t[0])

for n in (-60.1, -59.5, -60.4, -60.0):
    h.pass_noise("rx1", n, 80, "Meteor-M N2-3")
check("normal passes: no alert", said == [])
j = h.pass_noise("rx1", -34.0, 80, "Meteor-M N2-3")
check("26 dB jump is reported", len(said) == 1 and "26 dB" in said[0] and round(j) == 26)
check("the faulty reading is not learnt as normal", h.hist["rx1|80"][-1] != -34.0)
h.pass_noise("rx1", -33.0, 80)
check("not repeated within 3 hours", len(said) == 1)
h.pass_noise("rx2", -40.0, 37)
check("a receiver with no history is not judged", len(said) == 1)
h.pass_noise("rx1", -20.0, 60)
check("a different gain has its own history", len(said) == 1)
h2 = StationHealth(path, alert=lambda a, b: None, clock=lambda: t[0])
check("history kept across restarts", len(h2.hist.get("rx1|80", [])) == 4 and h2.status["rx1"]["gain"] == 60)

said.clear()
h3 = StationHealth(os.path.join(tempfile.mkdtemp(), "h.json"), alert=lambda a, b: said.append(a), clock=lambda: t[0])
for n in (-41.2, -41.7, -42.0):
    h3.pass_noise("rx2", n, 37.2)
h3.pass_noise("rx2", -72.7, 37.2)
check("31 dB drop: aerial not connected", said == ["Second receiver: aerial not connected?"])
check("the quiet reading is not learnt as normal", -72.7 not in h3.hist["rx2|37"])
said.clear()
for i, c in enumerate((100, 120, 150)):
    t[0] += 60
    h.overloads(c)
check("a few overloads: no alert", said == [])
t[0] += 60
h.overloads(260)
check("160 overloads in 10 minutes: alert", said == ["Main receiver overloading"])
t[0] += 60
h.overloads(5)
check("counter restart is not counted as negative", said == ["Main receiver overloading"])

said.clear()
noon = time.mktime((2026, 12, 2, 12, 0, 0, 0, 0, -1))
t[0] = noon
h.adsb(True, 50)
t[0] += 20 * 60
h.adsb(True, 50)
check("20 silent minutes: no alert yet", said == [])
t[0] += 11 * 60
h.adsb(True, 50)
check("31 silent minutes in the day: alert", said == ["ADS-B: no aircraft heard"])
said.clear()
t[0] = time.mktime((2026, 12, 3, 2, 0, 0, 0, 0, -1))
h.adsb(True, 70)
t[0] += 45 * 60
h.adsb(True, 70)
check("silent at night: no alert", said == [])
h.adsb(False, None)
check("ADS-B off resets", h._adsb is None)
print("FAILED: " + ", ".join(fails) if fails else "ALL PASS")
sys.exit(1 if fails else 0)
