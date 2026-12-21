"""Helper programs left running by an earlier AndySDR are ended at start-up, and only those in the decoders folder."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from andysdr import childjob as cj

F = r"C:\Program Files\AndySDR\decoders"
assert cj._is_inside(r"C:\Program Files\AndySDR\decoders\satdump\satdump.exe", F)
assert cj._is_inside(r"c:\program files\andysdr\DECODERS\satdump\SatDump.exe", F)
assert not cj._is_inside(r"C:\Program Files\AndySDR\AndySDR.exe", F)
assert not cj._is_inside(r"C:\Program Files\AndySDR\decoders2\x.exe", F)       # a sibling with the same start
assert not cj._is_inside("", F) and not cj._is_inside(F + r"\a.exe", "")
print("ok: path test")

# the tests below use the host's separator so they also run on Linux
folder = os.path.join(os.sep, "pf", "AndySDR", "decoders")
procs = [(10, os.path.join(folder, "satdump", "satdump.exe")),
         (11, os.path.join(folder, "dsd-fme", "dsd-fme.exe")),
         (12, os.path.join(os.sep, "pf", "AndySDR", "AndySDR.exe")),
         (13, os.path.join(os.sep, "pf", "SDRPP", "sdrpp.exe")),
         (14, os.path.join(folder, "satdump", "satdump.exe"))]
killed = []
ended = cj.sweep(folder, list_fn=lambda: procs, kill_fn=lambda pid: killed.append(pid) or True, me=14)
assert killed == [10, 11], killed                      # AndySDR itself, SDR++ and this very process are left alone
assert len(ended) == 2
print("ok: sweep ends only the helpers")

# a failing listing or kill never raises
cj.sweep(folder, list_fn=lambda: (_ for _ in ()).throw(OSError("denied")), kill_fn=lambda p: True)
assert cj.sweep(folder, list_fn=lambda: procs, kill_fn=lambda pid: False, me=1) == []
print("ok: failures are swallowed")

# adopt() is a harmless no-op off Windows
if not sys.platform.startswith("win"):
    assert cj.adopt(object()) is False
print("ALL OK")
