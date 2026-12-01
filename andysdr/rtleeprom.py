"""Give an RTL-SDR dongle its own serial number, so AndySDR can tell two of them apart (two Nooelecs both come as
00000001).  The same job as rtl_eeprom -s, done from Settings > Receivers.

The dongle's EEPROM (256 bytes, layout as in osmocom rtl_eeprom.c):
    0-1  0x28 0x32 (signature)     2-3 vendor id    4-5 product id    6  0xA5 = has a serial
    7    flags (remote wake-up, IR, the RTL-SDR Blog "force bias-T" bit ...)   8  0x02
    9..  three USB string descriptors: manufacturer, product, serial  ([length][0x03][UTF-16LE text])
Only the serial descriptor is rebuilt; every other byte is written back exactly as it was read, then the EEPROM is
read again and compared, so a bad write is reported instead of silently leaving a broken dongle.
"""
import ctypes
import logging
import re

from .devices import rtl_lib

log = logging.getLogger("andysdr.rtleeprom")

SIZE = 256
STR_OFFSET = 0x09


def parse(eeprom):
    """bytes(256) -> (manufacturer, product, serial, end of the strings).  Raises ValueError if it isn't an
    RTL2832 EEPROM in the usual layout (then nothing is written)."""
    d = bytes(eeprom)
    if len(d) < 32 or d[0] != 0x28 or d[1] != 0x32:
        raise ValueError("this dongle's memory is not in the usual RTL-SDR layout")
    pos, out = STR_OFFSET, []
    for _ in range(3):
        n = d[pos]
        if n < 2 or d[pos + 1] != 0x03 or pos + n > len(d):
            raise ValueError("the dongle's name / serial could not be read")
        out.append(d[pos + 2:pos + n].decode("utf-16-le", "replace"))
        pos += n
    return out[0], out[1], out[2], pos


def descriptor(text):
    b = text.encode("utf-16-le")
    return bytes([len(b) + 2, 0x03]) + b


def with_serial(eeprom, serial):
    """The EEPROM with only the serial changed (and the 'has serial' flag set)."""
    serial = str(serial).strip()
    if not re.fullmatch(r"[0-9A-Za-z]{1,16}", serial):
        raise ValueError("Use 1 to 16 letters or digits, e.g. 00000002")
    man, prod, _old, end = parse(eeprom)
    d = bytearray(eeprom)
    start = STR_OFFSET + len(descriptor(man)) + len(descriptor(prod))
    new = descriptor(serial)
    if start + len(new) > SIZE:
        raise ValueError("that serial is too long for this dongle")
    tail_old = d[end:]
    d[start:] = new + bytes(tail_old[:max(0, SIZE - start - len(new))])
    d = (bytes(d) + bytes(SIZE))[:SIZE]           # same size as before (a shorter serial leaves zeros at the end)
    d = bytearray(d)
    d[6] = 0xA5
    return bytes(d)


def _open(index):
    lib = rtl_lib()
    if not lib:
        raise RuntimeError("the RTL-SDR driver is not available")
    lib.rtlsdr_read_eeprom.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint8), ctypes.c_uint8, ctypes.c_uint16]
    lib.rtlsdr_write_eeprom.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint8), ctypes.c_uint8, ctypes.c_uint16]
    dev = ctypes.c_void_p()
    if lib.rtlsdr_open(ctypes.byref(dev), int(index)) != 0:
        raise RuntimeError("the dongle is busy – make sure no pass or live view is using it, then try again")
    return lib, dev


def read(index):
    lib, dev = _open(index)
    try:
        buf = (ctypes.c_uint8 * SIZE)()
        r = lib.rtlsdr_read_eeprom(dev, buf, 0, SIZE)
        if r < 0:
            raise RuntimeError(f"could not read the dongle's memory (error {r})")
        return bytes(buf)
    finally:
        lib.rtlsdr_close(dev)


def change_serial(index, serial):
    """Write the new serial to dongle number 'index'.  Returns (old, new).  The new serial is seen after the dongle
    is unplugged and plugged back in."""
    lib, dev = _open(index)
    try:
        buf = (ctypes.c_uint8 * SIZE)()
        r = lib.rtlsdr_read_eeprom(dev, buf, 0, SIZE)
        if r < 0:
            raise RuntimeError(f"could not read the dongle's memory (error {r})")
        old = bytes(buf)
        _m, _p, old_serial, _e = parse(old)
        new = with_serial(old, serial)
        wbuf = (ctypes.c_uint8 * SIZE).from_buffer_copy(new)
        r = lib.rtlsdr_write_eeprom(dev, wbuf, 0, SIZE)
        if r < 0:
            raise RuntimeError(f"writing to the dongle failed (error {r}) – nothing was changed")
        check = (ctypes.c_uint8 * SIZE)()
        lib.rtlsdr_read_eeprom(dev, check, 0, SIZE)
        if bytes(check) != new:
            raise RuntimeError("the dongle did not keep the new serial – try again; it still works as before")
        log.info("RTL-SDR #%d serial %s -> %s", index, old_serial, serial)
        return old_serial, serial.strip()
    finally:
        lib.rtlsdr_close(dev)
