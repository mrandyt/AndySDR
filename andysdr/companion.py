"""Start a companion program (BlueDV) when AndySDR starts, so one click opens both.

Only on Windows, only when switched on in Settings, and never a second copy: if the program is already running it is
left alone.  AndySDR does not close it when AndySDR closes.
"""
import logging
import os
import subprocess
import sys

log = logging.getLogger("andysdr.companion")

BLUEDV_PATHS = [
    r"C:\Program Files (x86)\BlueDV\BlueDVWindows\BlueDV.exe",
    r"C:\Program Files\BlueDV\BlueDVWindows\BlueDV.exe",
]


def find_bluedv(custom=""):
    for p in ([custom] if custom else []) + BLUEDV_PATHS:
        if p and os.path.isfile(p):
            return p
    return None


def running(exe_name, runner=subprocess.run):
    """Is a program with this file name running?  (Windows tasklist; False if that cannot be asked.)"""
    try:
        out = runner(["tasklist", "/FI", f"IMAGENAME eq {exe_name}", "/NH"], capture_output=True, text=True,
                     timeout=8, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        return exe_name.lower() in (out or "").lower()
    except Exception:     # noqa: BLE001
        return False


def start(settings, platform=sys.platform, opener=None, runner=subprocess.run, force=False):
    """Start BlueDV if the setting is on (or force: the hotspot network picker asked for it).
    Returns a short message for the log, or ''."""
    if not (settings.get("start_bluedv") or force) or not platform.startswith("win"):
        return ""
    if settings.get("hotspot_mode") == "freedmr" and not force:
        return "BlueDV not started: the hotspot is set to FreeDMR, so AndySDR runs the dongle"
    if settings.get("hotspot_mode") == "off" and not force:
        return "BlueDV not started: the hotspot is switched off"
    exe = find_bluedv(str(settings.get("bluedv_path") or "").strip())
    if not exe:
        return "BlueDV was not found - set its location in Settings > Decoders"
    if running(os.path.basename(exe), runner):
        return "BlueDV is already running"
    try:
        (opener or subprocess.Popen)([exe], cwd=os.path.dirname(exe), close_fds=True)
        return "BlueDV started"
    except OSError as e:
        return f"BlueDV could not be started: {e}"


def stop(settings, platform=sys.platform, runner=subprocess.run, sleep=None, tries=10):
    """Ask BlueDV to close (as if its window's X was clicked) so AndySDR can use the dongle.  Returns a message."""
    if not platform.startswith("win"):
        return ""
    name = os.path.basename(find_bluedv(str(settings.get("bluedv_path") or "").strip()) or "BlueDV.exe")
    if not running(name, runner):
        return ""
    import time
    try:
        runner(["taskkill", "/IM", name], capture_output=True, text=True, timeout=8,
               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception as e:     # noqa: BLE001
        return f"BlueDV could not be closed: {e}"
    for _ in range(tries):
        if not running(name, runner):
            return "BlueDV closed"
        (sleep or time.sleep)(0.5)
    return "BlueDV is still open - close it yourself so AndySDR can use the dongle"
