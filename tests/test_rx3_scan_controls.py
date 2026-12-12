"""Discone search: SKIP / L/O requests and a live squelch change (no dongle restart)."""
import sys
sys.path.insert(0, ".")
from andysdr.rx3 import Rx3


class S(dict):
    def save(self):
        pass


def make():
    r = Rx3.__new__(Rx3)
    r.s = S(rx3_scan_sq=-40.0)
    r.manual = False
    r._push = lambda: None
    r.restarts = 0
    r.restart = lambda: setattr(r, "restarts", r.restarts + 1)
    return r


def test_squelch_live():
    r = make()
    r.status = lambda: {"mode": "scan"}
    class M: squelch_db = 0
    r.mrx = M()
    r.configure(scan_sq=-33)
    assert r.restarts == 0 and r.mrx.squelch_db == -33 and r.s["rx3_scan_sq"] == -33


def test_requests():
    r = make()
    r.status = lambda: {"mode": "adsb"}
    try:
        r.scan_request("skip"); assert False
    except ValueError:
        pass
    r.status = lambda: {"mode": "scan"}
    r.scan_request("lockout")
    assert r._scan_req == "lockout"
    assert r._lockouts() == []


if __name__ == "__main__":
    test_squelch_live(); test_requests(); print("ok")
