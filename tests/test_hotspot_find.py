"""13 Dec: Settings > Receivers 'Find the dongle' - which COM port answers as a hotspot modem, which is in use."""
import sys
sys.path.insert(0, ".")
from andysdr import mmdvm

class P:
    def __init__(s, dev, desc, hw=""): s.device, s.description, s.manufacturer, s.hwid = dev, desc, "", hw

class FakeModem:
    def __init__(s): s.q = b""
    def write(s, b):
        if b == mmdvm.frame(mmdvm.GET_VERSION):
            name = b"MMDVM_HS_Hat-v1.5.2"
            s.q += bytes([0xE0, 4 + len(name) + 1, 0x00, 1]) + name + b"\x00"
    def read(s, n): out, s.q = s.q[:n], s.q[n:]; return out
    def close(s): pass

class Silent(FakeModem):
    def write(s, b): pass

def opener(port):
    if port == "COM12": return FakeModem()
    if port == "COM9": raise OSError("could not open port 'COM9': PermissionError(13, 'Access is denied.')")
    return Silent()

ports = [P("COM1", "Communications Port"), P("COM9", "USB Serial Device", "USB VID:PID=0483:5740"),
         P("COM12", "USB Serial Device", "USB VID:PID=0483:5740"), P("COM13", "USB-SERIAL CH340"), P("COM5", "GPS")]
r = mmdvm.find_dongles(skip=["COM5"], opener=opener, list_fn=lambda: ports, wait=0)
k = {e["port"]: e for e in r}
assert r[0]["port"] == "COM12" and k["COM12"]["kind"] == "modem" and "MMDVM_HS" in k["COM12"]["detail"], r[0]
assert k["COM9"]["kind"] == "busy" and "BlueDV" in k["COM9"]["detail"]
assert k["COM13"]["kind"] == "other" and k["COM5"]["kind"] == "andysdr"
print("hotspot find ok")
