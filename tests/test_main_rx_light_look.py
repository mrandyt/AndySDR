"""2.3.34: looking for the unplugged main receiver every 30 s no longer scans every driver (SDRplay API, every RTL dongle,
Soapy's HackRF / Airspy / Lime / remote / RTL modules) while the other receivers stream.  AndySDR crashed twice on 21 Dec
(16:00 and 19:08) a long time into such a spell.  Now: an RTL key costs a USB count (nothing opened), an SDRplay key
the SDRplay list, anything else a full scan at most every 5 minutes."""
import os
import sys
import time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from andysdr import devices as D  # noqa: E402
from andysdr import engine as E  # noqa: E402
from andysdr.engine import Radio as Engine  # noqa: E402

fails = []


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)


class Dev:
    def __init__(self, key):
        self.key = key


class Fake:
    SOAPY_LOOK_S = Engine.SOAPY_LOOK_S
    _main_is_present = Engine._main_is_present

    def __init__(self):
        self.s = {}


calls = []
saved = (D.list_devices, D.rtl_device_count, D.list_rtl_native)
count = [2]
rtl = [[Dev("rtlsdr:A"), Dev("rtlsdr:B")]]
D.rtl_device_count = lambda: count[0]
D.list_rtl_native = lambda with_positions=True: (calls.append(("rtl", with_positions)), list(rtl[0]))[1]
D.list_devices = lambda extra=None, soapy_scan=True: (calls.append(("full", soapy_scan)), [Dev("soapy:x")])[1]
try:
    f = Fake()
    # RTL key, dongle absent: the first look reads the names once, later looks only count
    check("first look: not there", f._main_is_present("rtlsdr:HFV4L") is False)
    check("first look reads the dongle names once", calls == [("rtl", False)])
    calls.clear()
    for _ in range(5):
        f._main_is_present("rtlsdr:HFV4L")
    check("five more looks, same count: nothing opened at all", calls == [])
    check("no full scan was used for an RTL key", all(c[0] != "full" for c in calls))

    # the dongle is plugged in: the count changes, the names are read, it is found
    count[0] = 3
    rtl[0].append(Dev("rtlsdr:HFV4L"))
    check("plugged in: found", f._main_is_present("rtlsdr:HFV4L") is True)
    check("... by reading the names once", calls == [("rtl", False)])
    calls.clear()

    # a failed switch must be retried even though the count has not changed again
    f._miss_seen = None
    check("after a reset the next look reads the names again", f._main_is_present("rtlsdr:HFV4L") is True)
    calls.clear()

    # a position key is looked up with the position twins
    f2 = Fake()
    f2._main_is_present("rtlpos:2")
    check("rtlpos key asks for the position twins", calls == [("rtl", True)])
    calls.clear()

    # no librtlsdr: nothing can be found, nothing is scanned
    D.rtl_device_count = lambda: None
    check("no RTL library: False, no scan", Fake()._main_is_present("rtlsdr:HFV4L") is False and calls == [])
    D.rtl_device_count = lambda: count[0]

    # SDRplay key: the SDRplay list only
    from andysdr import sdrplay as S
    real_list = S.list_sdrplay
    S.list_sdrplay = lambda: (calls.append(("sdrplay",)), [Dev("sdrplay:1234")])[1]
    try:
        check("sdrplay key found through the SDRplay list", Fake()._main_is_present("sdrplay:1234") is True and calls == [("sdrplay",)])
        calls.clear()
        check("sdrplay key not there", Fake()._main_is_present("sdrplay:9999") is False)
        check("no full scan for an SDRplay key", all(c[0] != "full" for c in calls))
        calls.clear()
    finally:
        S.list_sdrplay = real_list

    # anything else (Soapy HackRF etc.): a full scan, but not more often than every 5 minutes
    f3 = Fake()
    check("soapy key: found by the full scan", f3._main_is_present("soapy:x") is True and calls == [("full", True)])
    calls.clear()
    f3._main_is_present("soapy:x")
    check("... and not again within 5 minutes", calls == [])
    f3._miss_soapy_t = time.time() - 301
    f3._main_is_present("soapy:x")
    check("... but again after 5 minutes", calls == [("full", True)])
    calls.clear()
finally:
    D.list_devices, D.rtl_device_count, D.list_rtl_native = saved

# ---- the Soapy driver list: SDRplay and RTL-SDR (read directly) are never asked through Soapy
class FakeSoapy:
    def __init__(self):
        self.asked = []

        class Device:
            @staticmethod
            def enumerate(args=None):
                self.asked.append(args)
                return []
        self.Device = Device

    def listModules(self):
        return [r"C:\x\modules0.8\airspyhfSupport.dll", r"C:\x\modules0.8\airspySupport.dll", r"C:\x\modules0.8\HackRFSupport.dll",
                r"C:\x\modules0.8\LMS7Support.dll", r"C:\x\modules0.8\PlutoSDRSupport.dll", r"C:\x\modules0.8\remoteSupport.dll",
                r"C:\x\modules0.8\rtlsdrSupport.dll", r"C:\x\modules0.8\libSoapySDRPlay3.dll"] if os.name else []


S = FakeSoapy()
names = D.soapy_drivers(S, skip=("sdrplay", "rtlsdr"))
check("driver names from the module files", names == ["airspyhf", "airspy", "hackrf", "lime", "plutosdr", "remote"])
check("rtlsdr and sdrplay modules are skipped", "rtlsdr" not in names and not any("sdrplay" in n for n in names))
check("without a skip list they are all there", "rtlsdr" in D.soapy_drivers(S) and any(n.startswith("sdrplay") for n in D.soapy_drivers(S)))

# list_devices(soapy_scan=False) never loads Soapy; with soapy_scan=True it asks the drivers one by one, never rtlsdr / sdrplay
soapy_calls = []
real_soapy, real_rsp, real_rtl, real_lib, real_ok = D.soapy, None, D.list_rtl_native, D.rtl_lib, D._sdrplay_api_ok
try:
    from andysdr import sdrplay as SP
    real_rsp = SP.list_sdrplay
    SP.list_sdrplay = lambda: []
    D.list_rtl_native = lambda with_positions=True: []
    D.rtl_lib = lambda: object()
    D._sdrplay_api_ok = lambda: True
    D.soapy = lambda: (soapy_calls.append("soapy()"), S)[1]
    out = D.list_devices(soapy_scan=False)
    check("soapy_scan=False does not touch Soapy", soapy_calls == [] and S.asked == [])
    out = D.list_devices(soapy_scan=True)
    asked = [a["driver"] for a in S.asked]
    check("soapy_scan=True asks each driver by name", asked == ["airspyhf", "airspy", "hackrf", "lime", "plutosdr", "remote"])
    check("... and never an SDRplay or RTL-SDR one", "rtlsdr" not in asked and not any("sdrplay" in a for a in asked))
    check("the simulator is always last", out[-1].kind == "sim")
finally:
    D.soapy, D.list_rtl_native, D.rtl_lib, D._sdrplay_api_ok = real_soapy, real_rtl, real_lib, real_ok
    if real_rsp:
        SP.list_sdrplay = real_rsp

print("\nFAILED: %s" % fails if fails else "\nall passed")
sys.exit(1 if fails else 0)
