"""Changing an RTL-SDR dongle's serial: only the serial changes, everything else stays as it was."""
import os
import sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from andysdr.rtleeprom import parse, with_serial, descriptor  # noqa: E402

fails = []


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)


def make(man="Nooelec", prod="NESDR SMArTee v5", ser="00000001", flags=0x14):
    d = bytearray([0x28, 0x32, 0xDA, 0x0B, 0x83, 0x28, 0xA5, flags, 0x02])
    for t in (man, prod, ser):
        d += descriptor(t)
    tail = bytes([0xFF]) * (256 - len(d))
    return bytes(d + tail)


e = make()
check("reads manufacturer, product and serial", parse(e)[:3] == ("Nooelec", "NESDR SMArTee v5", "00000001"))
n = with_serial(e, "00000002")
check("new serial read back", parse(n)[2] == "00000002" and len(n) == 256)
check("header, ids and flags untouched", n[:9] == e[:9])
check("names untouched", parse(n)[:2] == parse(e)[:2])
n2 = with_serial(make(flags=0x15), "SMARTEE1")
check("RTL-SDR Blog force-bias-T style flag byte kept", n2[7] == 0x15 and parse(n2)[2] == "SMARTEE1")
n3 = with_serial(make(ser=""), "2")
check("a dongle with no serial gets one, flagged", parse(n3)[2] == "2" and n3[6] == 0xA5)
for bad in ("", "has space", "x" * 17, "ünï"):
    try:
        with_serial(e, bad)
        ok = False
    except ValueError:
        ok = True
    check(f"refuses serial {bad!r}", ok)
try:
    parse(bytes(256))
    ok = False
except ValueError:
    ok = True
check("not an RTL EEPROM: refused, nothing written", ok)
print("FAILED: " + ", ".join(fails) if fails else "ALL PASS")
sys.exit(1 if fails else 0)
