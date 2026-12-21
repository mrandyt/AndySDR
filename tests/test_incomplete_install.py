"""An update that stopped half way (new program, old screens) is noticed (21 Dec 2026)."""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from andysdr import updater as U

d = tempfile.mkdtemp()
os.makedirs(os.path.join(d, "web"))
exe = os.path.join(d, "AndySDR.exe")
page = os.path.join(d, "web", "index.html")
open(exe, "w").close()
open(page, "w").close()
U.install_mode = lambda: "installer"
U.app_dir = lambda: d
U.resource_dir = lambda: d


def stamp(exe_t, page_t):
    os.utime(exe, (exe_t, exe_t))
    os.utime(page, (page_t, page_t))


t = 1_800_000_000
stamp(t, t - 20)                   # one build: written seconds apart
assert U.incomplete_install() == ""
stamp(t, t - 600)                  # a slow build
assert U.incomplete_install() == ""
stamp(t, t - 11 * 3600)            # 21 Dec: program 17:06, screens 05:40
msg = U.incomplete_install()
assert "stopped half way" in msg and "setup.log" in msg, msg
stamp(t - 40, t)                   # screens a little newer than the program is fine
assert U.incomplete_install() == ""
U.install_mode = lambda: "portable"
stamp(t, t - 11 * 3600)
assert U.incomplete_install() == ""        # only an installed copy is judged
U.install_mode = lambda: "installer"
os.remove(page)
assert U.incomplete_install() == ""        # missing file: say nothing rather than guess
print("ALL OK")
