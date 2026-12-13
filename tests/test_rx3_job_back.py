"""13 Dec: stopping a search puts the discone back on the job it had (meteor showers), not always ADS-B."""
import sys
sys.path.insert(0, ".")
from andysdr import rx3 as R
class S(dict):
    def save(self): pass
class Radio:
    def __init__(self, s): self.s = s
    def _emit(self, *a): pass
s = S(rx3_job="showers")
r = R.Rx3(Radio(s)); r._push = lambda: None
r.configure(job="scan", scan_lo=118e6, scan_hi=137e6, scan_step=8330)
assert s["rx3_job"] == "scan" and s["rx3_job_prev"] == "showers"
r.configure(job="scan")                      # a second search keeps the first job remembered
assert s["rx3_job_prev"] == "showers"
r.configure(job="back")
assert s["rx3_job"] == "showers", s["rx3_job"]
s2 = S(rx3_job="scan"); r2 = R.Rx3(Radio(s2)); r2._push = lambda: None
r2.configure(job="back"); assert s2["rx3_job"] == "adsb", "nothing remembered: ADS-B"
print("rx3 job back ok")
