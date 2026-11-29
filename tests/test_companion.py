"""Start BlueDV with AndySDR: only when switched on, only on Windows, never a second copy."""
import os, sys, tempfile, types
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from andysdr import companion as C
ok = True
def check(n, c, extra=""):
    global ok
    print(("PASS " if c else "FAIL ") + n + ("" if c else " " + str(extra))); ok = ok and c
exe = os.path.join(tempfile.mkdtemp(), "BlueDV.exe"); open(exe, "w").close()
started = []
op = lambda argv, **kw: started.append(argv)
none = lambda *a, **k: types.SimpleNamespace(stdout="INFO: No tasks are running")
busy = lambda *a, **k: types.SimpleNamespace(stdout="BlueDV.exe   1234 Console  1  50,000 K")
check("off: nothing happens", C.start({"start_bluedv": False, "bluedv_path": exe}, "win32", op, none) == "" and not started)
check("not Windows: nothing happens", C.start({"start_bluedv": True, "bluedv_path": exe}, "linux", op, none) == "" and not started)
check("on: BlueDV is started", C.start({"start_bluedv": True, "bluedv_path": exe}, "win32", op, none) == "BlueDV started" and started == [[exe]])
check("already running: left alone", C.start({"start_bluedv": True, "bluedv_path": exe}, "win32", op, busy) == "BlueDV is already running" and len(started) == 1)
check("not installed: clear message", "not found" in C.start({"start_bluedv": True, "bluedv_path": "/nope/BlueDV.exe"}, "win32", op, none))
print("ALL PASS" if ok else "SOME FAILED")
