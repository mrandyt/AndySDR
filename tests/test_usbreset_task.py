"""usbreset: the administrator restart task (request -> task -> result), run on Linux with the Windows bits replaced."""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HOME = tempfile.mkdtemp()
os.environ["HOME"] = HOME
os.environ["APPDATA"] = HOME
from andysdr import usbreset as U

FAIL = 0


def check(name, cond):
    global FAIL
    print(("ok   " if cond else "FAIL ") + name)
    FAIL += 0 if cond else 1


IDS = [r"USB\VID_0BDA&PID_2838\DIPOLE", r"USB\VID_0BDA&PID_2838\DISCONE", r"USB\VID_0BDA&PID_2838\00000001",
       r"USB\VID_0BDA&PID_2838\5&31546CBD&0&7", r"USB\VID_1DF7&PID_3020\180800E611"]

# --- what the elevated task will touch
check("RTL id accepted", bool(U._ID_RE.match(IDS[0])))
check("port-style id accepted", bool(U._ID_RE.match(IDS[3])))
check("SDRplay id accepted", bool(U._ID_RE.match(IDS[4])))
check("a keyboard is refused", not U._ID_RE.match(r"USB\VID_046D&PID_C31C\6&2A1B&0&2"))
check("shell characters refused", not U._ID_RE.match(r"USB\VID_0BDA&PID_2838\DIPOLE; calc"))
check("plain serial ok", bool(U._SERIAL_RE.match("DIPOLE")) and bool(U._SERIAL_RE.match("HFV4L")))
check("serial with a quote refused", not U._SERIAL_RE.match("a'b") and not U._SERIAL_RE.match("") and not U._SERIAL_RE.match("x" * 17))

restarted = []
U._list_instance_ids = lambda: list(IDS)
U._restart_instance = lambda inst: (restarted.append(inst) or (True, "restarted"))


def write_req(**kw):
    d = U._req_dir()
    os.makedirs(d, exist_ok=True)
    req = {"id": "abc", "serials": ["DIPOLE"], "time": __import__("time").time()}
    req.update(kw)
    json.dump(req, open(os.path.join(d, "request.json"), "w"))
    return os.path.join(d, "result.json")


def result():
    return json.load(open(os.path.join(U._req_dir(), "result.json")))


write_req()
check("task restarts the one matching dongle", U.run_task() == 0 and restarted == [IDS[0]])
r = result()
check("result carries the request id and ok", r["id"] == "abc" and r["ok"] and "DIPOLE" in r["detail"])

restarted.clear()
write_req(serials=["dipole"])
check("serial matches without regard to case", U.run_task() == 0 and restarted == [IDS[0]])

restarted.clear()
write_req(serials=["NOPE"])
check("unknown serial restarts nothing", U.run_task() == 1 and not restarted and not result()["ok"])

IDS.append(r"USB\VID_0BDA&PID_2838\DIPOLE")
restarted.clear()
write_req(serials=["DIPOLE"])
check("two devices with one serial: restarts nothing", U.run_task() == 1 and not restarted and "needs exactly 1" in result()["detail"])
IDS.pop()

restarted.clear()
write_req(serials=["x; calc"])
check("bad serial restarts nothing", U.run_task() == 1 and not restarted)
write_req(time=1.0)
check("stale request restarts nothing", U.run_task() == 1 and not restarted and "too old" in result()["detail"])
write_req(serials=[])
check("empty request restarts nothing", U.run_task() == 1 and not restarted)

U._restart_instance = lambda inst: (False, "Windows refused: Generic failure")
write_req(serials=["DIPOLE"])
check("a refused restart is reported, not hidden", U.run_task() == 1 and "Generic failure" in result()["detail"])
U._restart_instance = lambda inst: (restarted.append(inst) or (True, "restarted"))

# --- the app side: write the request, start the task, read the answer (the "task" is run inline)
class P:
    returncode = 0
    stdout = ""
    stderr = ""


calls = []


def fake_run(cmd, *a, **k):
    calls.append(cmd)
    if cmd[:2] == ["schtasks", "/run"]:
        U.run_task()
    return P()


U.task_available = lambda: True
U.subprocess.run = fake_run
restarted.clear()
ok, why = U.restart_by_task(["DIPOLE"], wait=5)
check("restart_by_task: ok through the task", ok and restarted == [IDS[0]] and ["schtasks", "/run", "/tn", U.TASK_NAME] in calls)
ok, why = U.restart_by_task(["a b"], wait=1)
check("restart_by_task refuses a bad serial", not ok and "plain serial" in why)
ok, why = U.restart_by_task([], wait=1)
check("restart_by_task refuses an empty list", not ok)
U.task_available = lambda: False
ok, why = U.restart_by_task(["DIPOLE"], wait=1)
check("no task yet: says so", not ok and "not set up" in why)

# --- reset_dongle order: the task first, libusb only when nothing else worked
order = []
U.task_available = lambda: True
U.restart_by_task = lambda s, wait=45.0: (order.append("task") or (True, "restarted DIPOLE"))
U._libusb_reset = lambda s: (order.append("libusb") or (True, "libusb"))
check("reset_dongle uses the task first", U.reset_dongle("DIPOLE") == (True, "restarted DIPOLE") and order == ["task"])
order.clear()
U.restart_by_task = lambda s, wait=45.0: (order.append("task") or (False, "Windows refused"))
sys.platform = "linux"
ok, why = U.reset_dongle("DIPOLE")
check("task failed: falls back to libusb and says both", ok and order == ["task", "libusb"])
order.clear()
check("blank serial skips the task", U.reset_dongle("") == (True, "libusb") and order == ["libusb"])

# --- wiring
main = open(os.path.join(os.path.dirname(__file__), "..", "andysdr", "main.py"), encoding="utf-8").read()
iss = open(os.path.join(os.path.dirname(__file__), "..", "installer.iss"), encoding="utf-8").read()
check("main handles --reset-usb", "--reset-usb" in main and "run_task" in main)
check("installer registers and removes the task", "AndySDR Dongle Reset" in iss and "--reset-usb" in iss and "ResetTaskMissing" in iss
      and 'delete /f /tn ""AndySDR Dongle Reset""' in iss)

print("ALL OK" if not FAIL else f"{FAIL} FAILED")
sys.exit(1 if FAIL else 0)
