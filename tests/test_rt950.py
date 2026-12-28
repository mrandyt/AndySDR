"""The Bluetooth link to the RT-950 Pro, against a pretend radio (28 Dec 2026)."""
import asyncio
import os
import sys
import tempfile
import time
import types

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from andysdr import rt950                                   # noqa: E402
from andysdr.aprs import AprsTable, kiss_frame, make_ui     # noqa: E402

NS = types.SimpleNamespace


class Settings(dict):
    def save(self):
        self.saved = True


class Radio:
    """What the tests can do to the pretend radio."""
    def __init__(self, name="walkie-talkie", service=rt950.SERVICE, on=True):
        self.name, self.on, self.address, self.client, self.adapter = name, on, "AA:BB:CC:00:11:22", None, True
        ch = NS(uuid=rt950.NOTIFY, properties=["read", "write", "notify"])
        self.services = [NS(uuid="00001800-0000-1000-8000-00805f9b34fb", characteristics=[NS(uuid="2a00", properties=["read"])]), NS(uuid=service, characteristics=[ch])]
        self.connects = 0

    def tools(self):
        me = self

        class Scanner:
            @staticmethod
            async def find_device_by_filter(fn, timeout=10):
                if not me.adapter:
                    raise OSError("No Bluetooth adapter found.")
                await asyncio.sleep(0.02)
                other = NS(name="Andy's TV", address="11:11:11:11:11:11")
                assert not fn(other, NS(local_name="Andy's TV", service_uuids=[]))
                d = NS(name=me.name, address=me.address)
                return d if me.on and fn(d, NS(local_name=me.name, service_uuids=[])) else None

            @staticmethod
            async def discover(timeout=5, return_adv=False):
                if not me.adapter:
                    raise OSError("No Bluetooth adapter found.")
                return {"a": (NS(name="Andy's TV", address="11:11:11:11:11:11"), NS(local_name="", rssi=-40, service_uuids=[])),
                        "b": (NS(name=me.name, address=me.address), NS(local_name=me.name, rssi=-60, service_uuids=[]))}

        class Client:
            def __init__(self, dev, disconnected_callback=None, timeout=20):
                self.gone, self.services, self.cb = disconnected_callback, me.services, None

            async def __aenter__(self):
                me.client, me.loop = self, asyncio.get_running_loop()
                me.connects += 1
                return self

            async def __aexit__(self, *a):
                me.client = None

            async def start_notify(self, ch, cb):
                self.cb = cb
        return Scanner, Client

    def send(self, data, n=20):
        for i in range(0, len(data), n):
            self.loop.call_soon_threadsafe(self.client.cb, None, bytearray(data[i:i + n]))

    def drop(self):
        c = self.client
        self.loop.call_soon_threadsafe(c.gone, c)


def wait(fn, s=5):
    t = time.time()
    while time.time() - t < s:
        if fn():
            return True
        time.sleep(0.01)
    return False


def link(radio, **s):
    events = []
    st = Settings(s)
    table = AprsTable(tempfile.mkdtemp(), None, None, lambda: "M7FEP")
    k = rt950.Rt950Link(st, table, lambda *a: events.append(a), bleak=radio.tools())
    k.WAIT_S = (0.05, 0.05)
    return k, table, events


UI = make_ui("M7FEP-7", "APRS", ["WIDE1-1"], "!5240.12N/00227.34W[Andy walking the dog, with a comment that needs several pieces")


def test_connects_reads_and_comes_back():
    r = Radio()
    k, table, ev = link(r)
    k.configure(on=True)
    assert wait(lambda: k.state == "connected"), k.status()
    r.send(kiss_frame(UI))
    assert wait(lambda: "M7FEP-7" in table.st)
    s = table.st["M7FEP-7"]
    assert s["mine"] and s["rx"] == "RT-950 Pro" and s["direct"] and k.packets == 1 and k.unread == 0
    r.send(b"\xc0\x00rubbish that is not a packet\xc0")
    assert wait(lambda: k.unread == 1) and k.state == "connected"
    r.drop()                                                # walked out of range: it connects again by itself
    assert wait(lambda: r.connects == 2 and k.state == "connected")
    r.send(kiss_frame(make_ui("G4ABC-9", "APRS", [], ">hello")), n=3)
    assert wait(lambda: "G4ABC-9" in table.st)
    t = time.time()
    k.configure(on=False)
    assert time.time() - t < 2 and k.state == "off" and r.client is None and not k.running() and k.s["rt950_on"] is False
    assert os.path.getsize(k.raw_path) > 100 and any(e[0] == "rt950" for e in ev)


def test_waits_for_a_radio_that_is_off():
    r = Radio(on=False)
    k, _, _ = link(r)
    k.configure(on=True)
    assert wait(lambda: k.state == "waiting" and "is it on" in k.error)
    r.on = True
    assert wait(lambda: k.state == "connected")
    k.stop()


def test_says_what_is_wrong():
    r = Radio()
    r.adapter = False
    k, _, ev = link(r)
    k.configure(on=True)
    assert wait(lambda: "no Bluetooth" in k.error), k.status()
    k.scan()
    assert wait(lambda: any(e[0] == "event" and "no Bluetooth" in e[1]["text"] for e in ev))
    k.stop()
    r = Radio(service="0000180a-0000-1000-8000-00805f9b34fb")
    k, _, _ = link(r)
    k.configure(on=True)
    assert wait(lambda: "0.28" in k.error)
    k.stop()
    k._bleak = None
    sys.modules["bleak"], keep = None, sys.modules.get("bleak")
    try:
        k.configure(on=True)
        assert wait(lambda: "missing" in k.error)
    finally:
        k.stop()
        if keep is None:
            del sys.modules["bleak"]
        else:
            sys.modules["bleak"] = keep


def test_picks_the_chosen_radio_and_lists_them():
    r = Radio(name="My handheld")
    k, _, _ = link(r)
    k.scan()
    assert wait(lambda: len(k.found) == 2 and not k.scanning) and not any(x["likely"] for x in k.found)
    k.configure(on=True, address=r.address.lower())
    assert wait(lambda: k.state == "connected")
    k.configure(address="")                                 # back to any: this name is not one it knows
    assert wait(lambda: k.state == "waiting")
    k.stop()
    assert rt950.Rt950Link.likely("walkie-talkie") and rt950.Rt950Link.likely("RT-950PRO") and not rt950.Rt950Link.likely("Andy's TV")


def test_a_real_bluetooth_library_has_what_this_uses():
    try:
        import inspect
        from bleak import BleakClient, BleakScanner
    except ImportError:
        return
    assert {"disconnected_callback", "timeout"} <= set(inspect.signature(BleakClient.__init__).parameters)
    assert "timeout" in inspect.signature(BleakScanner.find_device_by_filter).parameters
    assert "return_adv" in inspect.signature(BleakScanner.discover).parameters
