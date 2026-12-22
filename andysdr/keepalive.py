"""Starts AndySDR again by itself if it crashes.

21 Dec 2026: AndySDR died twice in one day on a hard fault in a radio driver / numpy (16:00 and 19:08).  The 19:08 one
cost the best Meteor pass of the week, because nobody was at the PC to start it again.  Until the cause is found and
proven gone, a crash should cost half a minute, not the evening.

How it works: the running AndySDR starts a small copy of itself (`AndySDR.exe --keepalive <pid> <its own arguments>`).
That copy only waits for the real one to end - it loads nothing else, so it uses a few MB - and looks at how it ended:

  * exit code 0, or AndySDR said it was quitting on purpose (closed with the window's X, or quitting itself for an
    update): it does nothing and ends;
  * anything else (a crash, or the program killed): it waits a few seconds and starts AndySDR again, unless
      - an update is being installed (the installer would be blocked),
      - another AndySDR is already listening (the person started it by hand),
      - it already did this 3 times in the last 30 minutes (a program that cannot start is not started for ever).

It never touches anything while AndySDR is healthy, and the update scripts end it with every other program in the program
folder.  Everything is a no-op off Windows and when AndySDR is run from source.  Switch it off with "keepalive": false in
settings.json.
"""
import os
import socket
import subprocess
import sys
import time

DELAY_S = 8.0                 # wait after the crash before starting again (lets USB and the SDRplay service settle)
MAX_RESTARTS = 3
WINDOW_S = 1800               # ... within this many seconds
LOG_NAME = "keepalive.log"
CLEAN_FMT = "clean_exit_{pid}.txt"      # AndySDR writes this when it is quitting on purpose
NOTE_NAME = "keepalive_note.txt"
UPDATE_LOCK = "updating.lock"           # same name as updater.UPDATE_LOCK (kept here so this stays standard-library only)
UPDATE_LOCK_MAX_AGE = 1800
DETACHED = 0x00000008 | 0x00000200      # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP: not tied to the window that started it

SYNCHRONIZE = 0x00100000
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
INFINITE = 0xFFFFFFFF


def is_windows():
    return sys.platform.startswith("win")


def available():
    """Only the installed program on Windows can do this (there is no single command to run from source)."""
    return is_windows() and bool(getattr(sys, "frozen", False)) and sys.executable.lower().endswith(".exe")


def start(app_args=None, pid=None, popen=subprocess.Popen):
    """Start the watcher for this process.  Returns True when it was started."""
    if not available():
        return False
    cmd = [os.path.abspath(sys.executable), "--keepalive", str(pid or os.getpid())] + list(app_args if app_args is not None else sys.argv[1:])
    try:
        popen(cmd, close_fds=True, creationflags=DETACHED, cwd=os.path.dirname(cmd[0]))
        return True
    except Exception:                                       # noqa: BLE001
        return False


# ------------------------------------------------------------------ the watcher (runs as `AndySDR.exe --keepalive`)
def wait_for_exit(pid):
    """Block until process `pid` has ended; its exit code, or None when it cannot be told (already gone, no rights)."""
    import ctypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = ctypes.c_void_p
    k.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    k.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    h = k.OpenProcess(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, 0, int(pid))
    if not h:
        return None
    try:
        k.WaitForSingleObject(h, INFINITE)
        code = ctypes.c_uint32(0)
        if not k.GetExitCodeProcess(h, ctypes.byref(code)):
            return None
        return int(code.value)
    finally:
        k.CloseHandle(h)


def logs_dir():
    from .config import data_dir
    return os.path.join(data_dir(), "logs")


def mark_clean(log_dir=None, pid=None):
    """AndySDR is quitting on purpose (the window was closed): tell the watcher, whatever exit code Windows ends up with."""
    try:
        d = log_dir or logs_dir()
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, CLEAN_FMT.format(pid=pid or os.getpid())), "w", encoding="utf-8") as f:
            f.write("quit\n")
    except Exception:                                       # noqa: BLE001
        pass


def update_running(log_dir, now=time.time):
    try:
        return now() - os.path.getmtime(os.path.join(log_dir, UPDATE_LOCK)) < UPDATE_LOCK_MAX_AGE
    except OSError:
        return False


def port_busy(port):
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as c:
            c.settimeout(0.5)
            return c.connect_ex(("127.0.0.1", int(port))) == 0
    except Exception:                                       # noqa: BLE001
        return False


def read_restarts(path, now, window=WINDOW_S):
    """Times (epoch seconds) of the restarts logged in the last `window` seconds."""
    out = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 2 and parts[1] == "RESTART":
                    try:
                        t = float(parts[0])
                    except ValueError:
                        continue
                    if now - t <= window:
                        out.append(t)
    except OSError:
        pass
    return out


def decide(code, update, busy, recent, max_restarts=MAX_RESTARTS):
    """('restart', why) or ('stay', why): what to do about a process that ended with `code`."""
    if code is None:
        return "stay", "could not tell how AndySDR ended"
    if code == 0:
        return "stay", "AndySDR was closed normally"
    if update:
        return "stay", "an update is being installed"
    if busy:
        return "stay", "another AndySDR is already running"
    if recent >= max_restarts:
        return "stay", f"already restarted {recent} times in the last {WINDOW_S // 60} minutes - not again"
    return "restart", f"AndySDR ended with code {code:#x}"


def _note(log_dir, text, now=time.time):
    try:
        os.makedirs(log_dir, exist_ok=True)
        with open(os.path.join(log_dir, LOG_NAME), "a", encoding="utf-8") as f:
            f.write(f"{now():.0f} {text}\n")
    except OSError:
        pass


def run(pid, app_args, *, wait=wait_for_exit, launch=None, sleep=time.sleep, now=time.time, log_dir=None,
        port=None, delay=DELAY_S):
    """Watch process `pid`; start AndySDR with `app_args` again if it crashes.  Returns what was done (for the tests)."""
    log_dir = log_dir or logs_dir()
    exe = os.path.abspath(sys.executable)
    launch = launch or (lambda: subprocess.Popen([exe] + list(app_args), close_fds=True, creationflags=DETACHED,
                                                 cwd=os.path.dirname(exe)))
    _note(log_dir, f"WATCHING pid {pid}", now)             # 22 Dec: proof in the log that the watcher is really there
    code = wait(pid)
    marker = os.path.join(log_dir, CLEAN_FMT.format(pid=pid))
    if os.path.exists(marker):                              # it said it was quitting: whatever Windows reports is not a crash
        code = 0
        try:
            os.remove(marker)
        except OSError:
            pass
    path = os.path.join(log_dir, LOG_NAME)
    recent = len(read_restarts(path, now()))
    port = port if port is not None else _port_from(app_args)
    action, why = decide(code, update_running(log_dir, now), False, recent)
    if action != "restart":
        _note(log_dir, f"STAY {why} (code {code})", now)
        return action
    sleep(delay)
    # look again after the wait: an update may have begun, or the person may have started AndySDR by hand
    action, why = decide(code, update_running(log_dir, now), port_busy(port), recent)
    if action != "restart":
        _note(log_dir, f"STAY {why} (code {code})", now)
        return action
    _note(log_dir, f"RESTART {why} - starting AndySDR again", now)
    try:
        with open(os.path.join(log_dir, NOTE_NAME), "w", encoding="utf-8") as f:
            f.write(time.strftime("%H:%M", time.localtime(now())) + "\n" + why + "\n")
    except OSError:
        pass
    try:
        launch()
    except Exception as e:                                  # noqa: BLE001
        _note(log_dir, f"FAILED could not start AndySDR: {e}", now)
        return "failed"
    return "restart"


def _port_from(app_args):
    """The network port AndySDR will listen on: --port if the arguments have one, else the saved setting, else 8045."""
    args = list(app_args or [])
    for i, a in enumerate(args):
        if a == "--port" and i + 1 < len(args) and args[i + 1].isdigit():
            return int(args[i + 1])
        if a.startswith("--port=") and a.split("=", 1)[1].isdigit():
            return int(a.split("=", 1)[1])
    try:
        from .config import Settings
        return int(Settings()["server_port"])
    except Exception:                                       # noqa: BLE001
        return 8045


def take_note(log_dir=None):
    """The text the watcher left when it restarted AndySDR (then removed), or "".  Shown once as an alert on screen."""
    path = os.path.join(log_dir or logs_dir(), NOTE_NAME)
    try:
        with open(path, encoding="utf-8") as f:
            lines = [x.strip() for x in f.read().splitlines() if x.strip()]
        os.remove(path)
    except OSError:
        return ""
    if not lines:
        return ""
    when = lines[0]
    return (f"AndySDR stopped unexpectedly and was started again by itself at {when}. "
            "Anything that was recording at that moment was lost; the log folder's crash.txt says where it failed.")


def main(argv):
    """`AndySDR.exe --keepalive <pid> [AndySDR's own arguments]` - the watcher."""
    try:
        pid = int(argv[2])
    except (IndexError, ValueError):
        return 2
    run(pid, argv[3:])
    return 0
