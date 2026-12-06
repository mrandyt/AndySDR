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


if __name__ == "__main__":
    test_streams_routed_by_view()
    print("streams OK")
