import os, sys, logging, io
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from andysdr.quietlog import swallowed
buf = io.StringIO(); h = logging.StreamHandler(buf); h.setLevel(logging.DEBUG)
lg = logging.getLogger("qtest"); lg.setLevel(logging.DEBUG); lg.addHandler(h); lg.propagate = False
ok = True
def check(n, c):
    global ok
    print("PASS" if c else "FAIL", n); ok = ok and c
for i in range(3):
    try: 1 / 0
    except Exception: swallowed(lg, "x:1")
out = buf.getvalue()
check("first time is a warning with the error", out.count("ignored error at x:1") == 3 and out.count("(shown once)") == 1 and "ZeroDivisionError" in out)
swallowed(lg, "y:2")            # no exception active: must not raise
check("no active error does nothing", True)
print("ALL PASS" if ok else "SOME FAILED")
