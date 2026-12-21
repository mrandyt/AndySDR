"""21 Dec 2026: the program died with an access violation inside SdrplayDevice._stream a minute after the RSP2 was closed
and opened again.  A stream call that arrives while the device is closing, or with a bad pointer or length, must be
dropped, and close() must wait for a call that is already reading the driver's buffer."""
import ctypes as C
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np
from andysdr import sdrplay as sp


def dev():
    return sp.SdrplayDevice("SER1", 2, "RSP2")


def buf(n, v=1000):
    a = (C.c_short * n)(*([v] * n))
    return a, C.cast(a, C.POINTER(C.c_short))


# 1. a normal call is queued and scaled
d = dev()
d._alive = True
ia, ip = buf(8, 16384)
qa, qp = buf(8, -16384)
d._stream(ip, qp, None, 8, 0, None)
got = d.q.get_nowait()
assert got.dtype == np.complex64 and len(got) == 8
assert abs(got[0].real - 0.5) < 1e-6 and abs(got[0].imag + 0.5) < 1e-6, got[0]
print("ok: normal call queued")

# 2. closed / not started: nothing is read (a pointer that would crash is never touched)
d = dev()
bad = C.cast(C.c_void_p(8), C.POINTER(C.c_short))          # an address that is not mapped
d._alive = False
d._stream(bad, bad, None, 1024, 0, None)
assert d.q.empty()
print("ok: call after close is dropped without reading")

# 3. bad length or null pointer is dropped while alive
d = dev()
d._alive = True
for num in (0, -5, sp.SdrplayDevice.MAX_CB_SAMPLES + 1):
    d._stream(ip, qp, None, num, 0, None)
d._stream(C.cast(None, C.POINTER(C.c_short)), qp, None, 8, 0, None)
d._stream(ip, C.cast(None, C.POINTER(C.c_short)), None, 8, 0, None)
assert d.q.empty()
print("ok: bad length / null pointer dropped")

# 4. close waits for a call that is already reading the buffer
d = dev()
d._alive = True
inside, leave = threading.Event(), threading.Event()
real_put = d.q.put_nowait


def slow_put(x):
    inside.set()
    leave.wait(5)
    real_put(x)


d.q.put_nowait = slow_put
t = threading.Thread(target=d._stream, args=(ip, qp, None, 8, 0, None), daemon=True)
t.start()
assert inside.wait(3)
done = []
c = threading.Thread(target=lambda: (d._quiesce(), done.append(time.time())), daemon=True)
c.start()
time.sleep(0.3)
assert not done, "_quiesce returned while a call was still reading the buffer"
assert d._alive is False
leave.set()
c.join(3)
t.join(3)
assert done, "_quiesce never returned"
print("ok: close waits for a running call")

# 5. a call that arrives after _quiesce is dropped
d._stream(ip, qp, None, 8, 0, None)
assert d.q.qsize() == 1          # only the one that was already running
print("ok: no call is accepted after close")

# 6. objects built without __init__ (older tests do this) can still be quiesced
x = sp.SdrplayDevice.__new__(sp.SdrplayDevice)
x._quiesce()
print("ok: bare object quiesces")
print("ALL OK")
