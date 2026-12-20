"""Reset a frozen RTL-SDR dongle in software - the equivalent of unplugging its USB and plugging it back in, without the
user touching anything.

A Nooelec's R820T tuner can lock up after a cold night: its gain stops having any effect and no samples come through.
Closing and reopening the device does not clear it; only a USB re-enumeration does. This module does that two ways:

1. libusb_reset_device (preferred, needs NO admin rights). libusb-1.0.dll ships beside rtlsdr.dll, and the dongle already
   uses it, so we open the matching device by its serial and call reset on it. Windows re-enumerates it.
2. pnputil /restart-device (a fallback, needs admin). Disables and re-enables the device node.

Every path is wrapped so a failure never raises into the caller: it returns (ok, detail). The device must be CLOSED by
rtlsdr before calling this (reset needs the handle to itself).
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import time
import uuid

log = logging.getLogger("andysdr.usbreset")

RTL_VID = 0x0BDA                                    # Realtek - every RTL2832U dongle
RTL_PIDS = (0x2832, 0x2838)                         # DVB-T / RTL-SDR


def reset_dongle(serial: str = "") -> tuple[bool, str]:
    """Reset the RTL dongle with this serial (or the only one, if serial is blank). Returns (ok, human-readable detail).

    Order: (1) the administrator "AndySDR Dongle Reset" task, which does what unplugging and replugging does (the Windows
    device restart that cleared the frozen Dipole by hand on 20 Dec); (2) a Windows device restart from here, if AndySDR
    itself runs as administrator; (3) a libusb reset, last: on 20 Dec it "succeeded" three times without clearing the freeze."""
    notes = []
    if serial and task_available():
        ok, detail = restart_by_task([serial])
        if ok:
            return True, detail
        notes.append(detail)
    if sys.platform.startswith("win"):
        ok, detail = _pnputil_restart(serial)
        if ok:
            return True, detail
        notes.append(detail)
    ok, detail = _libusb_reset(serial)
    if ok:
        return True, detail
    notes.append(detail)
    return False, "; ".join(n for n in notes if n)


# --------------------------------------------------------------------------------------------------------------------
def _libusb_reset(serial: str) -> tuple[bool, str]:
    """Open the matching RTL device through libusb and re-enumerate it. No admin rights needed."""
    try:
        import ctypes
        import ctypes.util
        try:
            from .devices import soapy
            soapy()                                 # put the bundled driver folder on the DLL search path
        except Exception:                           # noqa: BLE001
            pass
        names = (["libusb-1.0.dll", "libusb-1.0", "libusb"] if sys.platform.startswith("win")
                 else [ctypes.util.find_library("usb-1.0") or "libusb-1.0.so.0", "libusb-1.0.so"])
        lib = None
        for n in names:
            try:
                lib = ctypes.CDLL(n)
                break
            except OSError:
                continue
        if lib is None:
            return False, "libusb not found for a software reset"

        c_int, c_void_p, c_ubyte = ctypes.c_int, ctypes.c_void_p, ctypes.c_ubyte

        class DeviceDescriptor(ctypes.Structure):
            _fields_ = [("bLength", c_ubyte), ("bDescriptorType", c_ubyte), ("bcdUSB", ctypes.c_uint16),
                        ("bDeviceClass", c_ubyte), ("bDeviceSubClass", c_ubyte), ("bDeviceProtocol", c_ubyte),
                        ("bMaxPacketSize0", c_ubyte), ("idVendor", ctypes.c_uint16), ("idProduct", ctypes.c_uint16),
                        ("bcdDevice", ctypes.c_uint16), ("iManufacturer", c_ubyte), ("iProduct", c_ubyte),
                        ("iSerialNumber", c_ubyte), ("bNumConfigurations", c_ubyte)]

        lib.libusb_init.argtypes = [ctypes.POINTER(c_void_p)]
        lib.libusb_get_device_list.argtypes = [c_void_p, ctypes.POINTER(ctypes.POINTER(c_void_p))]
        lib.libusb_get_device_list.restype = ctypes.c_ssize_t
        lib.libusb_get_device_descriptor.argtypes = [c_void_p, ctypes.POINTER(DeviceDescriptor)]
        lib.libusb_open.argtypes = [c_void_p, ctypes.POINTER(c_void_p)]
        lib.libusb_get_string_descriptor_ascii.argtypes = [c_void_p, c_ubyte, ctypes.c_char_p, c_int]
        lib.libusb_reset_device.argtypes = [c_void_p]
        lib.libusb_close.argtypes = [c_void_p]
        lib.libusb_free_device_list.argtypes = [ctypes.POINTER(c_void_p), c_int]
        lib.libusb_exit.argtypes = [c_void_p]

        ctx = c_void_p()
        if lib.libusb_init(ctypes.byref(ctx)) != 0:
            return False, "libusb could not start"
        lst = ctypes.POINTER(c_void_p)()
        reset_ok = False
        matched = 0
        last = ""
        try:
            n = lib.libusb_get_device_list(ctx, ctypes.byref(lst))
            for i in range(n):
                dev = lst[i]
                desc = DeviceDescriptor()
                if lib.libusb_get_device_descriptor(dev, ctypes.byref(desc)) != 0:
                    continue
                if desc.idVendor != RTL_VID or desc.idProduct not in RTL_PIDS:
                    continue
                h = c_void_p()
                if lib.libusb_open(dev, ctypes.byref(h)) != 0:
                    continue
                try:
                    dev_serial = ""
                    if desc.iSerialNumber:
                        buf = ctypes.create_string_buffer(256)
                        if lib.libusb_get_string_descriptor_ascii(h, desc.iSerialNumber, buf, 256) > 0:
                            dev_serial = buf.value.decode("ascii", "replace")
                    if serial and dev_serial and dev_serial != serial:
                        continue                    # not the dongle we were asked to reset
                    matched += 1
                    if lib.libusb_reset_device(h) == 0:
                        reset_ok = True
                        last = dev_serial or "(no serial)"
                finally:
                    lib.libusb_close(h)
                if reset_ok and serial:
                    break
        finally:
            if lst:
                lib.libusb_free_device_list(lst, 1)
            lib.libusb_exit(ctx)
        if reset_ok:
            log.info("libusb reset of RTL dongle %s", last)
            return True, f"reset the dongle ({last}) in software"
        if matched == 0:
            return False, "no matching RTL dongle to reset (serial not found)"
        return False, "the software reset did not take"
    except Exception as e:                          # noqa: BLE001
        log.exception("libusb reset")
        return False, f"software reset error: {e}"


# --------------------------------------------------------------------------------------------------------------------
def _pnputil_restart(serial: str) -> tuple[bool, str]:
    """Windows device restart via pnputil (needs admin). Finds the dongle's instance id, then restarts that node."""
    try:
        inst = _find_instance_id(serial)
        if not inst:
            return False, "could not find the dongle's Windows device id"
        r = subprocess.run(["pnputil", "/restart-device", inst],
                           capture_output=True, text=True, timeout=30,
                           creationflags=0x08000000 if sys.platform.startswith("win") else 0)
        out = (r.stdout + r.stderr).strip()
        if r.returncode == 0:
            log.info("pnputil restarted %s", inst)
            return True, "restarted the dongle through Windows"
        if "access" in out.lower() or "denied" in out.lower() or r.returncode == 5:
            return False, "a Windows device restart needs AndySDR run as administrator"
        return False, f"Windows device restart failed: {out[:120]}"
    except FileNotFoundError:
        return False, "pnputil not available"
    except Exception as e:                          # noqa: BLE001
        log.exception("pnputil restart")
        return False, f"device restart error: {e}"


def _find_instance_id(serial: str) -> str:
    """The RTL dongle's Windows instance id (USB\\VID_0BDA&PID_2838\\...), matched to the serial where possible."""
    ps = (
        "$ids = Get-PnpDevice -PresentOnly | "
        "Where-Object { $_.InstanceId -match 'VID_0BDA&PID_283[28]' } | Select-Object -ExpandProperty InstanceId; "
        "$ids -join \"`n\""
    )
    r = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                       capture_output=True, text=True, timeout=20,
                       creationflags=0x08000000 if sys.platform.startswith("win") else 0)
    ids = [x.strip() for x in r.stdout.splitlines() if x.strip()]
    if not ids:
        return ""
    if serial:
        for i in ids:
            if serial.upper() in i.upper():         # the serial is the tail of the instance id
                return i
    return ids[0] if len(ids) == 1 else ""          # only auto-pick when there is exactly one


# --------------------------------------------------------------------------------------------------------------------
# The administrator restart task.  Restarting a USB device needs administrator rights.  The installer (which Windows asked
# about once, like the update task) registers a scheduled task, "AndySDR Dongle Reset", that runs "AndySDR.exe --reset-usb"
# with those rights.  AndySDR writes a small request (which dongle serials) into its data folder and starts the task; the
# task does not trust the request: it only touches RTL-SDR (Realtek 0BDA) and SDRplay (1DF7) USB devices, only by a plain
# serial, and only when exactly one connected device has that serial.

TASK_NAME = "AndySDR Dongle Reset"
_ID_RE = re.compile(r"^USB\\VID_(0BDA&PID_283[28]|1DF7&PID_[0-9A-F]{4})\\[0-9A-Za-z&_.-]+$", re.I)
_SERIAL_RE = re.compile(r"^[0-9A-Za-z]{1,16}$")
_NOWIN = 0x08000000 if sys.platform.startswith("win") else 0


def _req_dir() -> str:
    from .config import data_dir
    return os.path.join(data_dir(), "usbreset")


def task_available() -> bool:
    """True when the installer has registered the administrator restart task."""
    if os.name != "nt":
        return False
    try:
        r = subprocess.run(["schtasks", "/query", "/tn", TASK_NAME], capture_output=True, timeout=15, creationflags=_NOWIN)
        return r.returncode == 0
    except Exception:                                   # noqa: BLE001
        return False


def restart_by_task(serials, wait: float = 45.0) -> tuple[bool, str]:
    """Ask the administrator task to restart the dongle(s) with these serials, and wait for its answer."""
    serials = [str(s) for s in serials if s]
    if not serials:
        return False, "no serial to restart"
    for s in serials:
        if not _SERIAL_RE.match(s):
            return False, f"'{s}' is not a plain serial (1-16 letters or digits)"
    if not task_available():
        return False, ("the administrator restart task is not set up yet - the installer adds it, so it appears after "
                       "the next AndySDR update")
    d = _req_dir()
    os.makedirs(d, exist_ok=True)
    res = os.path.join(d, "result.json")
    try:
        os.remove(res)
    except OSError:
        pass
    rid = uuid.uuid4().hex[:12]
    with open(os.path.join(d, "request.json"), "w", encoding="utf-8") as f:
        json.dump({"id": rid, "serials": serials, "time": time.time()}, f)
    r = subprocess.run(["schtasks", "/run", "/tn", TASK_NAME], capture_output=True, text=True, timeout=30,
                       creationflags=_NOWIN)
    if r.returncode != 0:
        return False, "could not start the restart task: " + (r.stdout + r.stderr).strip()[:120]
    t0 = time.time()
    while time.time() - t0 < wait:
        try:
            with open(res, encoding="utf-8") as f:
                data = json.load(f)
            if data.get("id") == rid:
                return bool(data.get("ok")), str(data.get("detail", ""))
        except (OSError, ValueError):
            pass
        time.sleep(0.5)
    return False, "the restart task did not answer in time"


def _list_instance_ids() -> list:
    """Windows instance ids of every connected RTL-SDR / SDRplay USB device (needs no special rights)."""
    ps = ("Get-PnpDevice -PresentOnly | Where-Object { $_.InstanceId -match 'VID_0BDA&PID_283[28]|VID_1DF7&' } | "
          "ForEach-Object { $_.InstanceId }")
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True, text=True,
                       timeout=30, creationflags=_NOWIN)
    return [x.strip() for x in r.stdout.splitlines() if _ID_RE.match(x.strip())]


def _restart_instance(inst: str) -> tuple[bool, str]:
    """Disable then enable one device (what the hand-run PowerShell did); pnputil if that is refused."""
    if not _ID_RE.match(inst):
        return False, "not an RTL-SDR / SDRplay device"
    env = dict(os.environ, ANDYSDR_USB_ID=inst)         # passed in the environment: never pasted into a command line
    cmd = ("$ErrorActionPreference='Stop'; Disable-PnpDevice -InstanceId $env:ANDYSDR_USB_ID -Confirm:$false; "
           "Start-Sleep 3; Enable-PnpDevice -InstanceId $env:ANDYSDR_USB_ID -Confirm:$false")
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", cmd],
                       capture_output=True, text=True, timeout=60, env=env, creationflags=_NOWIN)
    if r.returncode == 0:
        return True, "restarted"
    why1 = ((r.stderr or r.stdout).strip().splitlines() or ["refused"])[0][:100]
    r2 = subprocess.run(["pnputil", "/restart-device", inst], capture_output=True, text=True, timeout=60,
                        creationflags=_NOWIN)
    if r2.returncode == 0:
        return True, "restarted (pnputil)"
    subprocess.run(["pnputil", "/enable-device", inst], capture_output=True, text=True, timeout=30,
                   creationflags=_NOWIN)                # never leave it switched off
    why2 = ((r2.stdout + r2.stderr).strip().splitlines() or ["refused"])[-1][:100]
    return False, f"Windows refused: {why1} / {why2}"


def run_task() -> int:
    """Run as the elevated scheduled task ("AndySDR.exe --reset-usb").  Writes result.json for the app to read."""
    from .config import data_dir
    logs = os.path.join(data_dir(), "logs")
    os.makedirs(logs, exist_ok=True)
    logging.basicConfig(filename=os.path.join(logs, "reset-task.log"), level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    d = _req_dir()
    res = os.path.join(d, "result.json")

    def done(rid, ok, detail, restarted=()):
        log.info("result ok=%s %s %s", ok, detail, list(restarted))
        try:
            os.makedirs(d, exist_ok=True)
            with open(res, "w", encoding="utf-8") as f:
                json.dump({"id": rid, "ok": bool(ok), "detail": detail, "restarted": list(restarted)}, f)
        except OSError:
            log.exception("could not write the result")
        return 0 if ok else 1

    try:
        with open(os.path.join(d, "request.json"), encoding="utf-8") as f:
            req = json.load(f)
        rid = str(req.get("id", ""))
        serials = [str(s) for s in req.get("serials", [])][:4]
        stamp = float(req.get("time", 0))
    except (OSError, ValueError, TypeError, AttributeError):
        return done("", False, "no readable request")
    if not serials or not all(_SERIAL_RE.match(s) for s in serials):
        return done(rid, False, "the request had no plain serial")
    if time.time() - stamp > 300:
        return done(rid, False, "the request was too old to act on")
    try:
        ids = _list_instance_ids()
    except Exception as e:                              # noqa: BLE001
        log.exception("listing devices")
        return done(rid, False, f"could not list the USB devices: {e}")
    targets = []
    for s in serials:
        hits = [i for i in ids if i.rsplit("\\", 1)[-1].upper() == s.upper()]
        if len(hits) != 1:
            return done(rid, False, f"{len(hits)} connected devices have serial {s} (needs exactly 1)")
        targets.append(hits[0])
    restarted, errs = [], []
    for inst in targets:
        log.info("restarting %s", inst)
        ok, why = _restart_instance(inst)
        (restarted if ok else errs).append(inst if ok else f"{inst}: {why}")
    if errs:
        return done(rid, False, "; ".join(errs), restarted)
    return done(rid, True, "restarted " + ", ".join(t.rsplit("\\", 1)[-1] for t in targets), restarted)
