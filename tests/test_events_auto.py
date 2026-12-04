"""Meteor showers booked by themselves; ISS SSTV events found by listening."""
import datetime as dt
import time

from andysdr import showers
from andysdr.satpass import SatPlanner


class S(dict):
    def save(self):
        pass


def test_showers():
    got = showers.upcoming(dt.date(2026, 12, 4))
    names = [j["id"] for j in got]
    assert "shower-geminids-2026" in names and "shower-ursids-2026" in names and "shower-quadrantids-2027" in names
    g = [j for j in got if j["id"] == "shower-geminids-2026"][0]
    assert (g["date"], g["start"], g["freq"], g["mode"], g["priority"]) == ("2026-12-13", "21:30", 143049000, "USB", 0)
    assert all(j["date"] >= "2026-12-04" for j in got)


def test_iss_event():
    s = S(sat_auto={"iss": {"enabled": True}})
    sp = SatPlanner.__new__(SatPlanner)
    sp.s = s
    now = time.time()
    low, high = {"max_el": 25.0}, {"max_el": 60.0}
    assert not sp.pass_wanted("iss", low, now) and sp.pass_wanted("iss", high, now)
    assert sp.pass_wanted("meteor_m23", low, now)                 # only the ISS is filtered
    assert sp.iss_event_seen(now) is True                         # first picture: event starts
    assert sp.pass_wanted("iss", low, now + 3600)                 # now every pass
    assert sp.iss_event_seen(now + 60) is False                   # already on: just extended
    assert not sp.pass_wanted("iss", low, now + 4 * 86400)        # over: back to high passes only


if __name__ == "__main__":
    test_showers()
    test_iss_event()
    print("ok")
