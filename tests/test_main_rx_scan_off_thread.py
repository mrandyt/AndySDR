"""A missing main receiver is looked for off the radio thread: the 30 s scan of every USB radio used to run on the thread
that plays the sound and draws the waterfall, freezing both for a few seconds each time."""
import inspect
import os
import sys
import threading
import time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from andysdr import engine as E  # noqa: E402
from andysdr.engine import Radio as Engine  # noqa: E402

fails = []


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)


src = inspect.getsource(Engine._health_tick)
check("the health tick no longer scans the USB radios itself", "list_devices" not in src)
check("the scan is started on its own thread", "_look_for_main" in src and "threading.Thread" in src)


class Dev:
    def __init__(self, key):
        self.key = key


class Fake:
    def __init__(self, found, delay):
        self.s = {}
        self.calls = []
        self._miss_busy = True
        self.found, self.delay = found, delay

    _main_is_present = Engine._main_is_present      # 2.3.34: the look itself is the light one (see test_main_rx_light_look.py)
    SOAPY_LOOK_S = Engine.SOAPY_LOOK_S

    def _main_is_back(self, miss):
        pass

    def call(self, fn, *a, **k):
        self.calls.append((fn.__name__, a))


real = E.devices.list_devices, E.devices.rtl_device_count, E.devices.list_rtl_native
try:
    # a slow scan (2 s) that finds the dongle: the caller is not held up, and the switch is queued for the radio thread
    f = Fake(True, 2.0)
    E.devices.rtl_device_count = lambda: 2
    E.devices.list_rtl_native = lambda with_positions=True: (time.sleep(f.delay), [Dev("rtlsdr:A"), Dev("rtlsdr:HFV4L")])[1]
    t0 = time.time()
    th = threading.Thread(target=Engine._look_for_main, args=(f, "rtlsdr:HFV4L"))
    th.start()
    check("starting the scan returns at once", time.time() - t0 < 0.3)
    th.join()
    check("dongle back: the switch is queued onto the radio thread", f.calls == [("_main_is_back", ("rtlsdr:HFV4L",))])
    check("the busy flag is cleared afterwards", f._miss_busy is False)

    # not there: nothing queued
    f = Fake(False, 0.0)
    E.devices.rtl_device_count = lambda: 1
    E.devices.list_rtl_native = lambda with_positions=True: [Dev("rtlsdr:A")]
    Engine._look_for_main(f, "rtlsdr:HFV4L")
    check("dongle still missing: nothing queued", f.calls == [] and f._miss_busy is False)

    # a scan that blows up must not leave the flag stuck on
    f = Fake(False, 0.0)

    def boom(*a, **k):
        raise RuntimeError("usb")
    E.devices.rtl_device_count = lambda: 3
    E.devices.list_rtl_native = boom
    Engine._look_for_main(f, "rtlsdr:HFV4L")
    check("a failing scan still clears the busy flag", f._miss_busy is False and f.calls == [])
finally:
    E.devices.list_devices, E.devices.rtl_device_count, E.devices.list_rtl_native = real

# _main_is_back ignores a stale request (receiver already changed, or a job is running)
class Stale:
    _dev_missing = None
    job = None
    s = {}
    def refresh_devices(self): raise AssertionError("must not run")
    def _open_device(self, k): raise AssertionError("must not run")
Engine._main_is_back(Stale(), "rtlsdr:HFV4L")
check("a request for a receiver that is no longer 'missing' is ignored", True)

print("\nFAILED: %s" % fails if fails else "\nall passed")
sys.exit(1 if fails else 0)
