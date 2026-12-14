"""14 Dec 2026: an update closed AndySDR mid-pass (the dipole's 63 deg Meteor pass). Installs now wait for any job,
pass or recording, and for a pass due within 10 minutes."""
import datetime as dt, os, sys, types
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from andysdr.scheduler import Scheduler


def _sch(running=None, running2=None, passes=(), runs=()):
    s = Scheduler.__new__(Scheduler)
    s.running, s.running2 = running, running2
    s.sats = types.SimpleNamespace(upcoming=lambda t: list(passes))
    s.next_runs = lambda now=None, limit=3: list(runs)
    return s


def test_blocker():
    now = dt.datetime(2026, 12, 14, 3, 20)
    t = now.timestamp()
    until = now + dt.timedelta(minutes=9)
    assert "recording until 03:29" in _sch(running2={"name": "Meteor-M N2-4", "until": until}).install_blocker(now=now)
    assert "recording" in _sch(running={"name": "WEFAX", "until": until}).install_blocker(now=now)
    p = {"name": "Meteor-M N2-3 (LRPT)", "aos": t + 300, "los": t + 900}
    assert "pass is due at 03:25" in _sch(passes=[p]).install_blocker(now=now)
    far = {"name": "Meteor-M N2-3 (LRPT)", "aos": t + 3600, "los": t + 4200}
    geo = {"name": "GOES", "aos": t - 99999, "los": t + 99999, "geo": True}
    assert _sch(passes=[geo, far]).install_blocker(now=now) is None
    job = {"name": "WEFAX Northwood", "at": "Mon 14 Dec 03:25"}
    assert "starts at 03:25" in _sch(runs=[job]).install_blocker(now=now)
    assert _sch(runs=[{"name": "x", "at": "Mon 14 Dec 05:00"}]).install_blocker(now=now) is None


if __name__ == "__main__":
    test_blocker(); print("ok")
