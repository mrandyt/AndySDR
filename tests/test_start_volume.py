"""22 Dec 2026 (Andy): the volume knob always starts at 15 % when AndySDR opens or restarts."""
import os
import re
import tempfile

ROOT = os.path.join(os.path.dirname(__file__), "..")
js = open(os.path.join(ROOT, "andysdr", "web", "app.js"), encoding="utf-8").read()
ok = True


def check(name, cond):
    global ok
    print(("PASS " if cond else "FAIL ") + name)
    ok = ok and bool(cond)


m = re.search(r"const START_VOL = (\d+);", js)
check("START_VOL is 15", m and m.group(1) == "15")
check("the volume knob opens at START_VOL", re.search(r'vol: new Knob\(\$\("kVol"\).*?value: START_VOL', js))
check("the saved level is never read back (it is only written)", "getItem(\"andysdr_vol\")" not in js)
check("the player starts at the knob's level", "vol: knobs.vol.value / 100" in js)

css = open(os.path.join(ROOT, "andysdr", "web", "style.css"), encoding="utf-8").read()
m2 = re.search(r"\.imgview img \{([^}]*)\}", css)
check("a picture opened in the viewer fits the window (no max-width: none)", m2 and "max-width: calc(100vw" in m2.group(1) and "max-height: calc(100vh" in m2.group(1) and "max-width: none" not in m2.group(1))

import sys
sys.path.insert(0, ROOT)
from andysdr import keepalive as K
d = tempfile.mkdtemp()
K.run(4321, [], wait=lambda pid: 0, log_dir=d, port=1, sleep=lambda s: None, now=lambda: 1000.0)
log = open(os.path.join(d, K.LOG_NAME)).read()
check("the watcher writes a WATCHING line when it starts", "WATCHING pid 4321" in log)
check("a WATCHING line is not counted as a restart", K.read_restarts(os.path.join(d, K.LOG_NAME), 1000.0) == [])
print("all passed" if ok else "FAILED")
raise SystemExit(0 if ok else 1)
