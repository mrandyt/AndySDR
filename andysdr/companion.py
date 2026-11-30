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


def start(settings, platform=sys.platform, opener=None, runner=subprocess.run):
    """Start BlueDV if the setting is on.  Returns a short message for the log, or ''."""
    if not settings.get("start_bluedv") or not platform.startswith("win"):
        return ""
    if settings.get("hotspot_modem_port"):
        return "BlueDV not started: AndySDR is running the hotspot dongle itself"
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
