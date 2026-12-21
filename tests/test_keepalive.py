"""The crash watcher: AndySDR is started again after a crash, and only then."""
import os
import sys
import tempfile
import time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from andysdr import keepalive as K  # noqa: E402

fails = []


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)


# ---- the decision
check("closed normally: stay", K.decide(0, False, False, 0)[0] == "stay")
check("exit code unknown: stay", K.decide(None, False, False, 0)[0] == "stay")
check("crash (access violation): restart", K.decide(0xC0000005, False, False, 0)[0] == "restart")
check("killed (code 1): restart", K.decide(1, False, False, 0)[0] == "restart")
check("update being installed: stay", K.decide(0xC0000005, True, False, 0)[0] == "stay")
check("another AndySDR is running: stay", K.decide(0xC0000005, False, True, 0)[0] == "stay")
check("third restart in the window is allowed", K.decide(1, False, False, 2)[0] == "restart")
check("fourth is not", K.decide(1, False, False, 3)[0] == "stay")

# ---- run() with a fake process, fake clock and fake launcher
def scenario(code, *, clean=False, update=False, busy=False, prior=0, now=1_000_000.0):
    d = tempfile.mkdtemp()
    started, slept = [], []
    if update:
        open(os.path.join(d, K.UPDATE_LOCK), "w").write("x")
        os.utime(os.path.join(d, K.UPDATE_LOCK), (now, now))
    if clean:
        K.mark_clean(d, pid=77)
    if prior:
        with open(os.path.join(d, K.LOG_NAME), "w") as f:
            for i in range(prior):
                f.write(f"{now - 60 * (i + 1):.0f} RESTART x\n")
    real_busy = K.port_busy
    K.port_busy = lambda port: busy
    try:
        res = K.run(77, ["--server"], wait=lambda pid: code, launch=lambda: started.append(1), sleep=slept.append,
                    now=lambda: now, log_dir=d, port=8045, delay=0.0)
    finally:
        K.port_busy = real_busy
    return res, started, slept, d


res, started, slept, d = scenario(0xC0000005)
check("crash: AndySDR is started once", res == "restart" and started == [1])
log = open(os.path.join(d, K.LOG_NAME)).read()
check("... and the restart is logged", " RESTART " in log)
note = K.take_note(d)
check("... and a note is left for the screen", "started again by itself" in note and not os.path.exists(os.path.join(d, K.NOTE_NAME)))
check("the note is shown once", K.take_note(d) == "")

res, started, *_ = scenario(0)
check("exit code 0: nothing started", res == "stay" and started == [])
res, started, _s, d = scenario(0xC0000005, clean=True)
check("it said it was quitting: nothing started, marker removed",
      res == "stay" and started == [] and not os.path.exists(os.path.join(d, K.CLEAN_FMT.format(pid=77))))
res, started, *_ = scenario(1, update=True)
check("update running: nothing started", res == "stay" and started == [])
res, started, *_ = scenario(1, busy=True)
check("another copy already listening: nothing started", res == "stay" and started == [])
res, started, *_ = scenario(1, prior=3)
check("three restarts in the last 30 minutes: not again", res == "stay" and started == [])
res, started, *_ = scenario(1, prior=2)
check("two earlier restarts: allowed", res == "restart" and started == [1])

# old restarts (outside the window) do not count
d = tempfile.mkdtemp()
with open(os.path.join(d, K.LOG_NAME), "w") as f:
    for i in range(5):
        f.write(f"{1_000_000 - 4000 - i:.0f} RESTART old\n")
check("restarts longer ago than 30 minutes are forgotten", K.read_restarts(os.path.join(d, K.LOG_NAME), 1_000_000.0) == [])

# an update that begins during the wait stops the restart
d = tempfile.mkdtemp()
started = []


def sleeper(_s):
    open(os.path.join(d, K.UPDATE_LOCK), "w").write("x")


real_busy = K.port_busy
K.port_busy = lambda port: False
try:
    r = K.run(5, [], wait=lambda p: 1, launch=lambda: started.append(1), sleep=sleeper, log_dir=d, port=8045, delay=0.0)
finally:
    K.port_busy = real_busy
check("an update starting during the wait stops the restart", r == "stay" and started == [])

# a launcher that fails is reported, not raised
def bad():
    raise OSError("no")
K.port_busy = lambda port: False
try:
    r = K.run(5, [], wait=lambda p: 1, launch=bad, sleep=lambda s: None, log_dir=tempfile.mkdtemp(), port=8045, delay=0.0)
finally:
    K.port_busy = real_busy
check("a failing launch does not raise", r == "failed")

# the port comes from --port
check("port from --port 9000", K._port_from(["--port", "9000"]) == 9000 and K._port_from(["--port=9100"]) == 9100)

# not on Windows / not frozen: nothing is started
check("not the installed program: start() does nothing", K.start(["x"], popen=lambda *a, **k: 1 / 0) is False)

# main() argument handling
check("main() without a pid returns 2", K.main(["AndySDR.exe", "--keepalive"]) == 2)

# the pieces are wired up
import inspect  # noqa: E402
from andysdr import main as M  # noqa: E402
src = inspect.getsource(M.main)
check("main() starts the watcher", "keepalive.start" in src and 'settings.get("keepalive", True)' in src)
check("quit_all marks a clean exit before stopping the radio",
      inspect.getsource(M).split("def quit_all():")[1].split("radio.stop()")[0].count("keepalive.mark_clean()") == 1)
check("run_andysdr.py handles --keepalive before the heavy imports",
      open(os.path.join(os.path.dirname(__file__), "..", "run_andysdr.py")).read().index("--keepalive") <
      open(os.path.join(os.path.dirname(__file__), "..", "run_andysdr.py")).read().index("andysdr.main"))
print("\nFAILED: %s" % fails if fails else "\nall passed")
sys.exit(1 if fails else 0)
