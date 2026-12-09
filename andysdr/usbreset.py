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

import logging
import os
import subprocess
import sys

log = logging.getLogger("andysdr.usbreset")

RTL_VID = 0x0BDA                                    # Realtek - every RTL2832U dongle
RTL_PIDS = (0x2832, 0x2838)                         # DVB-T / RTL-SDR


def reset_dongle(serial: str = "") -> tuple[bool, str]:
    """Reset the RTL dongle with this serial (or the only one, if serial is blank). Returns (ok, human-readable detail)."""
    ok, detail = _libusb_reset(serial)
    if ok:
        return True, detail
    # the driver-level reset did not take; try the Windows device restart (needs admin)
    if sys.platform.startswith("win"):
        ok2, detail2 = _pnputil_restart(serial)
        if ok2:
            return True, detail2
        return False, f"{detail}; {detail2}"
    return False, detail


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
