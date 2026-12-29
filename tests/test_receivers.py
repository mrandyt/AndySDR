"""Remaster stage 1: every receiver answers with the same status keys and accepts the same actions."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from andysdr import receivers


class FakeAero:
    stats = {"lock": True}


class FakeRadio:
    def __init__(self):
        self.calls = []
        self.decoders = type("D", (), {"aero": FakeAero()})()
        self.satrx = type("S", (), {
            "status": lambda s: {"using": "Nooelec 00000001", "ready": True, "busy": False, "gain": 38, "snr": None, "error": ""},
            "set_gain": lambda s, g: self.calls.append(("rx2 gain", g))})()
        st3 = {"mode": "scan", "running": True, "device": "rtlpos:1", "detail": "scanning 144.100 MHz",
               "scan_freq": 144100000, "scan_sq": -45, "level": -40.0, "manual": False, "error": ""}
        self.rx3 = type("R", (), {
            "status": lambda s: st3,
            "manual_tune": lambda s, freq=None, mode=None: self.calls.append(("rx3 tune", freq, mode)),
            "manual_set": lambda s, **kw: self.calls.append(("rx3 set", kw)),
            "configure": lambda s, **kw: self.calls.append(("rx3 cfg", kw))})()

    def state(self):
        return {"device": "SDRplay RSP2", "freq": 1537101755, "mode": "DIG25", "gain": 57,
                "squelch": -100, "level": -61.3, "decoder": "aero"}

    def set_frequency(self, f, mode=None):
        self.calls.append(("main tune", f, mode))

    def set_gain(self, g):
        self.calls.append(("main gain", g))

    def set_squelch(self, db):
        self.calls.append(("main sq", db))


def test_same_shape():
    r = FakeRadio()
    hub = receivers.ReceiverHub(r)
    lst = hub.list()
    assert [x["id"] for x in lst] == ["lband", "meteor", "discone"]
    for x in lst:
        assert set(receivers.KEYS) <= set(x), x
    lb, met, dis = lst
    assert lb["locked"] is True and lb["freq"] == 1537101755 and lb["doing"] == "AERO"
    assert met["doing"] == "waiting for the next pass" and met["gain"] == 38
    assert dis["freq"] == 144100000 and dis["squelch"] == -45 and dis["mode"] == "scan"


def test_actions():
    r = FakeRadio()
    hub = receivers.ReceiverHub(r)
    assert hub.command("discone", "tune", freq=145500000, mode="NFM")[0]
    assert hub.command("discone", "squelch", value=-50)[0]           # scanning -> scan squelch
    assert hub.command("lband", "gain", value=40)[0]
    ok, err = hub.command("meteor", "tune", freq=137100000)
    assert not ok and "cannot be tuned" in err
    assert not hub.command("nope", "tune", freq=1)[0]
    assert ("rx3 tune", 145500000, "NFM") in r.calls
    assert ("rx3 cfg", {"scan_sq": -50.0}) in r.calls
    assert ("main gain", 40.0) in r.calls


def test_bad_receiver_does_not_hide_others():
    r = FakeRadio()
    r.satrx.status = lambda: (_ for _ in ()).throw(RuntimeError("unplugged"))
    lst = receivers.ReceiverHub(r).list()
    assert "unplugged" in lst[1]["error"] and lst[0]["freq"] == 1537101755


if __name__ == "__main__":
    test_same_shape(); test_actions(); test_bad_receiver_does_not_hide_others()
    print("receivers OK")


def test_streams_routed_by_view():
    import struct
    from andysdr import server
    Srv = [v for v in vars(server).values() if isinstance(v, type) and hasattr(v, "_broadcast_old")][0]

    class C:
        def __init__(self, view, audio=True):
            self.view, self.audio, self.got = view, audio, []

        def push(self, f, droppable=True):
            self.got.append(f)

    old, disc, lb, mute = C(None), C("discone"), C("lband"), C("discone", audio=False)
    fake = type("F", (), {})()
    fake.clients = {old, disc, lb, mute}
    fake._broadcast_old = lambda k, p, t: Srv._broadcast_old(fake, k, p, t)
    spec = {"center": 145e6, "fs": 960000.0, "freq": 145.5e6, "data": b"\x01\x02"}
    Srv._broadcast(fake, "spectrum3", spec)
    Srv._broadcast(fake, "audio3", b"\x00\x00")
    assert len(old.got) == 2 and len(disc.got) == 2 and len(lb.got) == 0 and len(mute.got) == 1
    raw = receivers.tagged("spectrum3", spec)[2]
    assert struct.unpack("<BBddd", raw[:26])[:2] == (6, 2) and raw.endswith(b"\x01\x02")
    assert receivers.tagged("state", {}) is None


def test_decoder_routing():
    r = FakeRadio()
    job = {"job": "auto"}
    r.rx3.status = lambda: dict(mode="adsb", running=True, device="rtlpos:1", manual=False, error="", **job)
    r.rx3.decoder_stop = lambda: r.calls.append(("rx3 dec stop",))
    r.rx3.decoder_off = r.rx3.decoder_stop        # OFF pressed by hand: also tells Auto ID to leave it off (test_kept_off.py)
    r.rx3.decoder_start = lambda d, sub="auto": r.calls.append(("rx3 dec", d, sub))
    r.rx3.manual_on = lambda on: r.calls.append(("rx3 manual", on))
    r.rx3.configure = lambda **kw: (job.update(kw), r.calls.append(("rx3 cfg", kw)))
    r.set_decoder = lambda d, sub="auto": r.calls.append(("main dec", d, sub))
    hub = receivers.ReceiverHub(r)
    assert hub.command("discone", "decoder", value="adsb")[0] and ("rx3 cfg", {"job": "adsb"}) in r.calls
    assert hub.command("discone", "decoder", value="")[0] and job["job"] == "adsb"      # stop: back to its idle job, ADS-B (the "auto" 406 job is gone)
    assert hub.command("discone", "decoder", value="dsd", sub="dmr")[0] and ("rx3 dec", "dsd", "dmr") in r.calls
    ok, err = hub.command("discone", "decoder", value="aero")
    assert not ok and "L-band" in err
    ok, err = hub.command("meteor", "decoder", value="dsd")
    assert not ok and "Meteor" in err
    assert hub.command("lband", "decoder", value="aero", sub="p600")[0] and ("main dec", "aero", "p600") in r.calls


def test_discone_runs_its_own_decoder():
    """A real Rx3 with a fake radio: starting a decoder parks it in manual mode and feeds its own manager."""
    import numpy as np
    from andysdr import rx3

    class Mgr:
        def __init__(self, *a, **k):
            self.active, self.fed = None, 0

        def start(self, d, sub="auto"):
            self.active = d

        def stop(self):
            self.active = None

        def feed(self, out):
            self.fed += 1

    class Dev:
        def read(self, n):
            return (np.random.randn(n) + 1j * np.random.randn(n)).astype(np.complex64) * 0.01

        def set_center(self, f):
            pass

        def set_gain(self, g):
            pass

    radio = type("R", (), {"s": {}, "_emit": lambda self, k, p: None, "decoders": type("D", (), {"active": "aero"})()})()
    x = rx3.Rx3(radio)
    x.decoders = Mgr()
    x.decoder_start("pager")
    assert x.manual and x.m_mode == "NFM" and x.decoder_active() == "pager"
    for _ in range(6):
        x._manual_block(Dev())
    assert x.decoders.fed >= 1, x.decoders.fed
    try:
        x.decoder_start("aero"); raise AssertionError("aero must be refused")
    except ValueError:
        pass
    radio.decoders.active = "dsd"
    try:
        x.decoder_start("dsd"); raise AssertionError("second dsd must be refused")
    except ValueError:
        pass
    x.manual_on(False)
    assert x.decoder_active() is None


if __name__ == "__main__":
    test_decoder_routing(); test_discone_runs_its_own_decoder()
    print("decoders OK")
    test_streams_routed_by_view()
    print("streams OK")


def test_adsb_on_rsp2_only():
    """ADS-B set to the RSP2 only (19 Dec): the discone never runs the aircraft job, the RSP2 comes back to it after a restart."""
    import calendar, time, types
    from andysdr import rx3
    from andysdr.engine import Radio
    ts = lambda s: calendar.timegm(time.strptime(s, "%Y-%m-%d %H:%M"))
    O = {"adsb_rx": "rsp2"}
    assert rx3.job_of({}) == "adsb" and rx3.job_of({"adsb_rx": "discone"}) == "adsb"
    assert rx3.job_of(O) == "vdl2" and rx3.job_of({"adsb_rx": "rsp2", "rx3_job": "auto"}) == "vdl2"
    assert rx3.wanted_mode(O, ts("2026-12-05 15:00")) == "vdl2"
    assert rx3.wanted_mode({"adsb_rx": "rsp2", "rx3_job": "showers"}, ts("2026-12-05 15:00")) == "vdl2"     # between showers
    assert rx3.wanted_mode({"adsb_rx": "rsp2", "rx3_job": "showers"}, ts("2026-12-13 22:00")) == "meteor"   # showers still run
    assert rx3.wanted_mode({"adsb_rx": "rsp2", "rx3_job": "scan"}, ts("2026-12-13 22:00")) == "scan"
    assert rx3.wanted_mode({"adsb_rx": "discone"}, ts("2026-12-05 15:00")) == "adsb"
    r = FakeRadio()
    r.s = dict(O)
    ok, err = receivers.ReceiverHub(r).command("discone", "decoder", value="adsb")
    assert not ok and "RSP2 or its own dongle" in err, (ok, err)
    # after a restart: back on the RSP2 only when nothing else runs and the main receiver is the RSP2
    def boot(s, job=None, active=None, key="sdrplay:180800E611"):
        calls = []
        me = types.SimpleNamespace(s=s, job=job, decoders=types.SimpleNamespace(active=active),
                                   dev=types.SimpleNamespace(key=key), adsb_on_rsp2=lambda on, ant="": calls.append((on, ant)))
        return Radio._adsb_boot(me), calls
    assert boot({"adsb_rx": "rsp2", "adsb_antenna": "Antenna B"}) == (True, [(True, "Antenna B")])
    assert boot({"adsb_rx": "discone"}) == (False, [])
    assert boot({"adsb_rx": "rsp2"}, job={"x": 1}) == (False, [])
    assert boot({"adsb_rx": "rsp2"}, active="aero") == (False, [])
    assert boot({"adsb_rx": "rsp2"}, key="rtlsdr:00000001") == (False, [])
