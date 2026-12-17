"""ADS-B on the RSP2 (17 Dec): the discone steps aside, the main radio decodes, and the discone takes it back on stop.
Run:  python -I tests/test_adsb_rsp2.py"""
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
home = tempfile.mkdtemp()
os.environ["HOME"] = home
os.environ["APPDATA"] = home

from andysdr.config import Settings  # noqa: E402
from andysdr.engine import Radio  # noqa: E402

s = Settings()
s["device"] = "sim"
r = Radio(s)
r.start()
time.sleep(1.5)
r.adsb_on_rsp2(True, "Antenna B")
t0 = time.time()
while time.time() - t0 < 10 and r.state()["decoder"] != "adsb":
    time.sleep(0.3)
time.sleep(2)
ok_on = r.state()["decoder"] == "adsb" and r.dev.center == 1090000000 and r.rx3.manual and s["adsb_antenna"] == "Antenna B"
print("on : decoder", r.state()["decoder"], "centre", r.dev.center, "discone manual", r.rx3.manual)
r.adsb_on_rsp2(False)
time.sleep(2)
ok_off = r.state()["decoder"] in (None, "") and not r.rx3.manual
print("off: decoder", r.state()["decoder"], "discone manual", r.rx3.manual)
r.stop()
print("PASS" if ok_on and ok_off else "FAIL")
sys.exit(0 if ok_on and ok_off else 1)
