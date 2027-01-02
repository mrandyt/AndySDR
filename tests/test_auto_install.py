"""Updates install by themselves, but never over a pass, a recording or somebody using the radio (2 Jan 2027)."""
import os, sys, tempfile, time, types
TMP = tempfile.mkdtemp(); os.environ.update(APPDATA=TMP, HOME=TMP)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from andysdr import server, updater
fails = 0
def check(n, ok, extra=""):
    global fails; print(("PASS " if ok else "FAIL ") + n, "" if ok else extra, flush=True); fails += 0 if ok else 1
class S(dict):
    def save(self): pass
task = ["AndySDR Updater"]; updater.task_available = lambda: task[0]
def upd(mode="installer", **s):
    u = updater.Updater(S(s), lambda *a: None, lambda: None, mode=mode); u.installs = 0
    def inst(): u.installs += 1; u.state = "installing"
    u.install = inst; u.release = {"version": "9.9.9", "asset_url": "x"}; return u
u = upd(); u.state = "ready"
check("normal setting: installs without a press", u.install_by_itself() and u.installs == 1)
u.state = "ready"; check("the same version is never repeated", not u.install_by_itself() and u.installs == 1 and not u.status()["auto"])
u.release = {"version": "9.9.10", "asset_url": "x"}; check("the next version is", u.install_by_itself() and u.installs == 2)
for name, k in (("switched off", {"update_auto_install": False}), ("no automatic checks", {"update_check": False}), ("skipped version", {"update_skip": "9.9.9"})):
    u = upd(**k); u.state = "ready"; check(name + ": waits for a press", not u.install_by_itself() and not u.installs)
u = upd(); u.state = "ready"; u.task_failed = True; check("the update task failed last time: waits", not u.install_by_itself() and not u.installs)
u = upd(mode="portable"); u.state = "ready"; check("a portable copy: waits", not u.install_by_itself())
task[0] = None; u = upd(); u.state = "ready"; check("Windows would ask for permission: waits, and the box comes back", not u.install_by_itself() and not u.installs and not u.status()["auto"]); task[0] = "AndySDR Updater"
u = upd(update_auto_download=False); got = []; u.download = lambda: got.append(1); u._get_json = lambda url: {}; u._parse_release = lambda d: {"version": "99.0.0", "asset_url": "x"}
u._check(False); check("found: downloaded by itself", got == [1], (u.state, u.error))

# the waiting, with the server's own code
sleeps = []; real = time.sleep
CLS = [c for c in vars(server).values() if isinstance(c, type) and hasattr(c, "_install_when_free")][0]
def srv(u, blocker=None, touched=0.0, last=0.0, rec=None):
    o = CLS.__new__(CLS); o.updater = u; o._install_asked = False
    o.radio = types.SimpleNamespace(job=None, rec=rec, rx3=types.SimpleNamespace(rec=None, touched=touched), last_user=last, scheduler=types.SimpleNamespace(install_blocker=lambda: o.why)); o.why = blocker
    return o
server.time = types.SimpleNamespace(**{k: getattr(time, k) for k in dir(time) if not k.startswith("_")}); server.time.sleep = lambda s: real(0.01)
def wait(o, s=0.15): real(s); return o.updater.installs
u = upd(); o = srv(u, blocker="the ISS pass is due"); u.on_ready = o._update_ready; u._set("ready")
check("a pass is due: it waits", wait(o) == 0); o.why = None; check("the pass is over: it installs", wait(o) == 1)
u = upd(); o = srv(u, last=time.time()); u.on_ready = o._update_ready; u._set("ready"); check("you are using the radio: it waits", wait(o) == 0)
o.radio.last_user = time.time() - 400; check("... and installs 5 minutes later", wait(o) == 1)
u = upd(); o = srv(u, touched=time.time()); u.on_ready = o._update_ready; u._set("ready"); check("you are using the discone: it waits", wait(o) == 0)
o._install_when_free(asked=True); check("you press install: no need to be idle", wait(o) == 1)
u = upd(); o = srv(u, rec=object()); u.on_ready = o._update_ready; u._set("ready"); check("a recording on the main radio: it waits", wait(o) == 0)
u.s["update_auto_install"] = False; o.radio.rec = None; check("switched off while waiting: nothing happens", wait(o) == 0)
u = upd(update_auto_install=False); o = srv(u); u.on_ready = o._update_ready; u._set("ready"); check("switched off: no waiting thread", wait(o) == 0 and getattr(o, "_install_wait", None) is None)
print("ALL PASS" if not fails else f"{fails} FAILED"); sys.exit(1 if fails else 0)
