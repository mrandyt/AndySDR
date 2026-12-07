"""RTL dongle reader used by the discone: when a USB transfer stalls, read() must give up within about a second
instead of blocking for ever, the stream must be cancellable, and the blocking rtlsdr_read_sync (no timeout in
librtlsdr: BULK_TIMEOUT 0) must never be used.

The bug (7 Dec 2026, AndySDR 2.0.4 still froze): the discone used rtlsdr_read_sync. A stalled transfer blocked that
call for ever, freezing the receiver loop - level, waterfall, mode - and even the stall watchdog that runs in it."""
import ctypes, os, sys, threading, time, types
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import numpy as np
from andysdr import devices


class FakeLib:
    """Just enough of librtlsdr for the reader: an async loop that delivers 128 kB buffers until 'stall', then stops
    delivering but keeps running (a lost transfer), and only ends when cancelled - like the real event loop."""
    def __init__(self):
        self.stall = False
        self.cancel = threading.Event()
        self.closed = 0
        self.sync_calls = 0
        self.async_starts = 0
        lib = self

        def read_async(handle, cb, ctx, nbuf, length):
            lib.async_starts += 1
            lib.cancel.clear()
            buf = (ctypes.c_ubyte * length)()
            while not lib.cancel.is_set():
                if lib.stall:
                    lib.cancel.wait(1.0)                    # the real loop wakes every 1 s to check for cancel
                    continue
                for i in range(0, length, 997):
                    buf[i] = 127 + (i % 7)
                cb(ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)), length, None)
                time.sleep(0.01)
            return 0

        def cancel_async(handle):
            lib.cancel.set()
            return 0

        def read_sync(*a):
            lib.sync_calls += 1
            raise AssertionError("the blocking rtlsdr_read_sync was used - it can hang for ever")

        def close(handle):
            lib.closed += 1
            return 0

        # plain functions (not bound methods) so the reader can set .argtypes on them like on a real CDLL
        self.ns = types.SimpleNamespace(rtlsdr_read_async=read_async, rtlsdr_cancel_async=cancel_async,
                                        rtlsdr_read_sync=read_sync, rtlsdr_close=close)


fake = FakeLib()
devices.rtl_lib = lambda: fake.ns

d = devices.RtlNativeDevice(0, "DISCONE", "fake discone")
d.sample_rate = 960000
d.dev = ctypes.c_void_p(1234)                              # "open"
d.async_read = True
d.sync_fallback = False                                    # what rx3 now sets for the discone

# 1. streaming: samples arrive, last_sample_t moves
x = d.read(96000)
assert len(x) > 0, "no samples while streaming"
t_good = d.last_sample_t
assert time.time() - t_good < 1.0
print("streaming OK (%d samples)" % len(x))

# 2. the transfer stalls: every read returns (empty) within about a second - never blocks
fake.stall = True
time.sleep(0.3)
d.read(96000)                                              # drain whatever was already queued
worst = 0.0
for _ in range(6):
    t0 = time.time()
    y = d.read(96000)
    worst = max(worst, time.time() - t0)
    assert len(y) == 0, "samples while stalled - the fake is not stalling"
assert worst < 1.0, ("read() blocked %.2f s while the dongle was stalled" % worst)
assert time.time() - d.last_sample_t > 1.5, "last_sample_t kept moving with no samples"
assert fake.sync_calls == 0
print("stalled reads return in %.2f s at worst, last_sample_t stale OK" % worst)

# 3. close (what the watchdog's reopen does): the stream is cancelled, the thread ends, the handle is closed
t0 = time.time()
d.close()
assert time.time() - t0 < 3.0, "close() took too long - the reader did not cancel"
assert fake.closed == 1, "handle was not closed after the reader stopped"
print("close cancels the stalled reader and closes the handle in %.2f s OK" % (time.time() - t0))

# 4. reopen: the stream starts again by itself and samples flow
fake.stall = False
d.dev = ctypes.c_void_p(1234)
x = d.read(96000)
assert len(x) > 0, "no samples after reopening"
assert fake.async_starts >= 2, "the stream did not restart"
print("reopen -> samples flow again OK")

# 5. the async reader dies with an error: still never falls back to the blocking reader
def dying(handle, cb, ctx, nbuf, length):
    fake.async_starts += 1
    return -5
fake.ns.rtlsdr_read_async = dying
d.close(); d.dev = ctypes.c_void_p(1234)
t0 = time.time()
for _ in range(4):
    assert len(d.read(96000)) == 0
assert time.time() - t0 < 3.0, "reads blocked after the async reader died"
assert fake.sync_calls == 0, "fell back to the blocking reader"
assert d.async_read, "async_read was switched off"
print("dead async reader: no blocking fallback OK")

# 6. other receivers keep the old behaviour (sync_fallback defaults to True)
assert devices.RtlNativeDevice(1, "X", "other").sync_fallback is True
print("rtl async stall OK")
