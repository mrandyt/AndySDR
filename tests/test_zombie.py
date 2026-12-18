"""Zombie satellites: passes, Doppler following, the carrier detector and the 'heard' log (no radio needed)."""
import os
import tempfile
import time

import numpy as np

from andysdr import satpass, zombiesats

# an ISS element set, used as a stand-in orbit for AO-7 (any LEO orbit will do for the maths)
L1 = "1 25544U 98067A   26350.50000000  .00010000  00000-0  18000-3 0  9990"
L2 = "2 25544  51.6400 120.0000 0005000  90.0000 270.0000 15.50000000400000"


class Settings(dict):
    def save(self):
        pass


class FakeRx:
    def __init__(self):
        self.manual = False
        self.freqs = []
        self.mode = None
        self.audio = None
        self._cfg = {"enabled": True}

    def cfg(self):
        return self._cfg

    def manual_on(self, on):
        self.manual = bool(on)

    def manual_tune(self, freq=None, mode=None):
        if freq is not None:
            self.freqs.append(freq)
        if mode:
            self.mode = mode

    def manual_set(self, **kw):
        self.audio = kw.get("audio")


def make(obs=True):
    d = tempfile.mkdtemp()
    os.environ["APPDATA"] = d
    s = Settings()
    if obs:
        s["obs_lat"], s["obs_lon"] = 50.9, -1.4
    pl = satpass.SatPlanner(s, fetch=lambda url: "", path=os.path.join(d, "tle.json"))
    pl.tle["7530"] = {"l1": L1, "l2": L2, "t": time.time()}
    emitted = []
    rx = FakeRx()
    z = zombiesats.ZombieSats(s, pl, lambda k, v: emitted.append((k, v)), lambda: rx)
    z.path = os.path.join(d, "zombie_heard.json")
    return z, rx, emitted


def test_catalogue():
    ids = [c["id"] for c in zombiesats.CATALOGUE]
    assert len(ids) == len(set(ids)) >= 12
    for c in zombiesats.CATALOGUE:
        assert c["norad"] > 0 and c["freqs"] and c["what"]
        for hz, label, mode in c["freqs"]:
            assert 136e6 <= hz <= 146.1e6 and mode in ("CW", "NFM", "USB", "DIG25")


def test_passes_and_doppler():
    z, rx, em = make()
    z._calc_passes(time.time())
    for _ in range(100):
        if not z._calc_busy:
            break
        time.sleep(0.1)
    st = z.status()
    ao7 = [r for r in st["sats"] if r["id"] == "ao7"][0]
    assert ao7["has_orbit"] and "el" in ao7 and len(ao7["dop"]) == 2
    assert ao7.get("passes"), "no passes in 24 h"
    p = ao7["passes"][0]
    assert p["los"] > p["aos"] and p["max_el"] >= 5
    # Doppler is within +-4 kHz of nominal at 146 MHz
    assert abs(ao7["dop"][0] - 145972000) < 4500, ao7["dop"]
    # no orbit for the others -> no crash, no passes
    other = [r for r in st["sats"] if r["id"] == "transit5b5"][0]
    assert not other["has_orbit"] and "el" not in other


def test_no_position():
    z, rx, em = make(obs=False)
    st = z.status()
    assert st["observer"] is None
    ok, text = z.listen("ao7", 0, "dongle")
    assert not ok and "position" in text


def test_listen_follow_and_detect():
    z, rx, em = make()
    ok, text = z.listen("ao7", 0, "dongle")
    assert ok, text
    assert rx.manual and rx.mode == "USB" and rx.audio is True and rx.freqs
    f0 = rx.freqs[-1] + 1000                              # a bare carrier is tuned 1 kHz low
    assert abs(f0 - 145972000) < 4500
    # synthetic spectrum: 960 kHz span, centre 250 kHz above the channel, noise + a carrier 300 Hz off the predicted Doppler
    n, fs = 2048, 960000.0
    centre = f0 + 250000
    rng = np.random.default_rng(1)
    base = -80 + rng.normal(0, 1.0, n)
    car = base.copy()
    k = int(round((f0 + 300 - centre) / (fs / n))) + n // 2
    car[k] += 14
    for _ in range(40):                                 # 2 s of rows with no carrier: nothing may be logged
        z._probe_t = 0.0
        z.probe(base + rng.normal(0, 0.5, n), centre, fs, f0)
    assert not z.recent
    for _ in range(5):
        for _ in range(15):
            z.probe(car + rng.normal(0, 0.5, n), centre, fs, f0)
        z._probe_t = 0.0
        z.probe(car, centre, fs, f0)
    assert z.recent and z.recent[0]["id"] == "ao7" and z.recent[0]["db"] >= 6, (z.recent, z.live)
    assert abs(z.recent[0]["off"]) < 1500
    assert z.heard["ao7"]["n"] == 1
    # a carrier far from where the orbit says (5 kHz off) is not accepted
    z2, rx2, em2 = make()
    z2.listen("ao7", 0, "dongle")
    c2 = base.copy()
    c2[int(round((f0 + 5500 - centre) / (fs / n))) + n // 2] += 14
    for _ in range(6):
        z2._probe_t = 0.0
        z2.probe(c2, centre, fs, f0)
    assert not z2.recent
    # stop puts the discone back
    z.stop()
    assert not rx.manual and z.session is None
    # the log is written to disk
    import json
    saved = json.load(open(z.path))
    assert saved["heard"]["ao7"]["n"] == 1 and saved["recent"][0]["id"] == "ao7"


def test_orbit_download_throttle_and_errors():
    import threading
    z, rx, em = make()
    calls = []

    def bad(url):
        calls.append(url)
        raise OSError("blocked")
    z.planner.fetch = bad
    z.planner.tle.pop("7530", None)
    z.refresh_tles()
    for _ in range(300):
        if not z._tle_busy:
            break
        time.sleep(0.1)
    assert len(calls) == len(zombiesats.CATALOGUE) and "blocked" in z.err, (len(calls), z.err)
    z.refresh_tles()                                    # a second automatic try straight away must NOT hit the server again
    time.sleep(0.3)
    assert len(calls) == len(zombiesats.CATALOGUE)
    # a hung download gives up after the limit instead of wedging the tab
    z2, _, _ = make()
    gate = threading.Event()
    z2.planner.fetch = lambda url: gate.wait(60)
    t0 = time.time()
    orig = threading.Thread.join
    ok, why = False, ""

    def quick_join(self, timeout=None):
        return orig(self, 0.3 if timeout == 20 else timeout)
    threading.Thread.join = quick_join
    try:
        ok, why = z2._fetch_one(7530)
    finally:
        threading.Thread.join = orig
        gate.set()
    assert not ok and "did not answer" in why
    # a good reply is stored
    z3, _, _ = make()
    z3.planner.tle.clear()
    z3.planner.fetch = lambda url: "AO-7\n" + L1 + "\n" + L2 + "\n"
    assert z3._fetch_one(7530) == (True, "") and "7530" in z3.planner.tle
    z3.planner.fetch = lambda url: "No GP data found"
    ok, why = z3._fetch_one(965)
    assert not ok and "No GP data found" in why


class FakeDecoders:
    active = None


class FakeRadio:
    def __init__(self):
        self.dev = object()
        self.decoders = FakeDecoders()
        self.freq = 0
        self.mode = None
        self.calls = []

    def set_frequency(self, f, mode=None):
        self.freq = f
        self.calls.append(("tune", f, mode))
        if mode:
            self.mode = mode

    def set_decoder(self, dec, sub="auto"):
        self.calls.append(("decoder", dec))
        self.decoders.active = dec


def test_rsp2_path():
    z, rx, em = make()
    radio = FakeRadio()
    radio.decoders.active = "ais"
    z.radio_fn = lambda: radio
    ok, text = z.listen("ao7", 0, "rsp2")
    assert ok, text
    assert ("decoder", None) in radio.calls and radio.decoders.active is None, radio.calls      # AIS had to step aside
    tune = [c for c in radio.calls if c[0] == "tune"][0]
    assert tune[2] == "USB" and abs(tune[1] + 1000 - 145972000) < 4500, tune
    assert z.session["via"] == "rsp2" and not rx.manual, "the dongle must be left alone"
    assert z.status()["session"]["via"] == "rsp2"
    # the detector works on the RSP2's own spectrum (4096 bins over 2.4 MHz)
    n, fs = 4096, 2400000.0
    f = z.session["freq"]
    centre = f + 600000
    rng = np.random.default_rng(2)
    base = -75 + rng.normal(0, 1.0, n)
    car = base.copy()
    car[int(round((f - 200 - centre) / (fs / n))) + n // 2] += 15
    for _ in range(6):
        z._probe_t = 0.0
        z.probe(car + rng.normal(0, 0.4, n), centre, fs, f)
    assert z.recent and z.recent[0]["id"] == "ao7", (z.recent, z.live)
    z.stop()
    assert z.session is None and not rx.manual
    # no RSP2 -> a plain message
    z.radio_fn = lambda: None
    ok, text = z.listen("ao7", 0, "rsp2")
    assert not ok and "RSP2" in text


def test_dongle_off():
    z, rx, em = make()
    rx._cfg["enabled"] = False
    ok, text = z.listen("ao7", 0, "dongle")
    assert not ok and "switched off" in text


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print(name, "ok")
    print("ok")
