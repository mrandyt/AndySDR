"""AndySDR as hotspot software: the MMDVM modem driver and the DMR burst adjustments."""
import os
import sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from andysdr import mmdvm as M  # noqa: E402
from andysdr.netdmr import NetDmr, config_packet, golay2008  # noqa: E402

fails = []


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)


class FakeSerial:
    def __init__(self, proto=1, nak_freq=False):
        self.proto, self.nak_freq, self.out, self.inbox, self.closed = proto, nak_freq, [], bytearray(), False

    def write(self, b):
        self.out.append(bytes(b))
        cmd = b[2]
        if cmd == M.GET_VERSION:
            if self.proto == 1:
                self.inbox += M.frame(0, bytes([1]) + b"MMDVM_HS_Dual_Hat-v1.6.0\x00")
            else:
                self.inbox += M.frame(0, bytes([2, 0x02, 0, 2]) + bytes(16) + b"MMDVM_HS v2")
        elif cmd == M.SET_FREQ and self.nak_freq:
            self.inbox += M.frame(M.NAK, b"\x04\x01")
        elif cmd in (M.SET_CONFIG, M.SET_FREQ):
            self.inbox += M.frame(M.ACK, bytes([cmd]))

    def read(self, n):
        b = bytes(self.inbox[:n]); del self.inbox[:n]; return b

    def close(self):
        self.closed = True


# --- codes
check("QR(16,7) matches MMDVMHost's table", [M.qr1676(i) for i in (1, 12, 64, 127)] == [0x0273, 0x182B, 0x804F, 0xFE5B])
burst = bytes(range(33))
b = M._bits(M.fix_burst(burst, 2, 1, 7))
check("data burst: mobile data sync", M._get(b, 108, 48) == M.MS_DATA_SYNC)
st = b[98:108] + b[156:166]
check("data burst: slot type carries our colour code", st == golay2008([0, 1, 1, 1, 0, 0, 0, 1]))
check("payload untouched", M._get(b, 0, 98) == M._get(M._bits(burst), 0, 98))
b = M._bits(M.fix_burst(burst, 1, 0, 1))
check("voice A: mobile voice sync", M._get(b, 108, 48) == M.MS_VOICE_SYNC)
src = M._bits(burst)
b = M._bits(M.fix_burst(burst, 0, 2, 3))
emb = (M._get(b, 108, 8) << 8) | M._get(b, 148, 8)
old = (M._get(src, 108, 8) << 8) | M._get(src, 148, 8)
check("voice B-F: EMB has our CC and keeps PI/LCSS", emb >> 12 == 3 and (emb >> 9) & 7 == (old >> 9) & 7 and emb == M.qr1676(emb >> 9))
check("voice B-F: embedded signalling untouched", M._get(b, 116, 32) == M._get(src, 116, 32))

# --- modem
for proto in (1, 2):
    fs = FakeSerial(proto)
    m = M.Modem("COM9", 434300000, cc=1, rf_level=20, serial_factory=lambda p, fs=fs: fs)
    desc = m.open(); m._run = False
    cfg = [f for f in fs.out if f[2] == M.SET_CONFIG][0]
    fq = [f for f in fs.out if f[2] == M.SET_FREQ][0]
    check(f"protocol {proto}: opens and reads the description", m.protocol == proto and "MMDVM_HS" in desc)
    check(f"protocol {proto}: config length {len(cfg)}", len(cfg) == (26 if proto == 1 else 40) and cfg[1] == len(cfg))
    check(f"protocol {proto}: simplex, DMR only, CC 1", cfg[3] == 0x80 and cfg[4] == 0x02 and cfg[9 if proto == 1 else 29] == 1)
    check(f"protocol {proto}: frequency 434.300 both ways", int.from_bytes(fq[4:8], "little") == 434300000 == int.from_bytes(fq[8:12], "little"))
m.send_dmr(burst, 1, 0)
sent = fs.out[-1]
check("a burst goes out as DMR_DATA2 (37 bytes) after switching to DMR mode",
      fs.out[-2] == M.frame(M.SET_MODE, [M.MODE_DMR]) and sent[2] == M.DMR_DATA2 and len(sent) == 37 and sent[1] == 37)
fs = FakeSerial(1, nak_freq=True)
m = M.Modem("COM9", 434300000, serial_factory=lambda p: fs)
try:
    m.open(); ok = False
except RuntimeError as e:
    ok = "frequency" in str(e) and fs.closed
check("a refused frequency is explained and the port closed", ok)


def boom(p):
    raise OSError("Access is denied")


m = M.Modem("COM9", 434300000, serial_factory=boom)
try:
    m.open(); ok = False
except OSError as e:
    ok = "Close BlueDV" in str(e)
check("port in use: tells you to close BlueDV", ok)

# --- BrandMeister side
pkt = config_packet(235618401, "M7FEP", 434300000, cc=1, power=1, description="AndySDR hotspot", package="MMDVM_HS_Dual_Hat")
check("RPTC is 302 bytes with the real colour code and dongle", len(pkt) == 302 and b"AndySDR hotspot" in pkt and b"MMDVM_HS_Dual_Hat" in pkt)
st = {"hotspot_modem_port": "COM9", "hotspot_freq": 434300000, "hotspot_cc": 1}
n = NetDmr(st, lambda a: None)
check("no dongle answering: the reason is shown", n._open_modem(lambda *a, **k: M.Modem("COM9", 434300000, serial_factory=boom)) is False
      and "Close BlueDV" in n.error)
fs = FakeSerial(1)
n = NetDmr(st, lambda a: None)
n._open_modem(lambda port, f, **k: M.Modem(port, f, serial_factory=lambda p: fs, **k))
n.modem._run = False
d = b"DMRD" + bytes([1]) + (2356184).to_bytes(3, "big") + (2350).to_bytes(3, "big") + bytes(4) + bytes([0x80 | 0x10]) + bytes(4) + burst
n.handle_dmrd(d)
check("network voice goes to the dongle", fs.out[-1][2] == M.DMR_DATA2)

from andysdr.netdmr import freedmr_options  # noqa: E402
check("FreeDMR options string", freedmr_options("2350, 23426,x,2350") == "TS2=2350,23426;DIAL=0;VOICE=0;TIMER=0")
n = NetDmr({"hotspot_modem_port": "COM9", "bm_id": "235618401", "bm_callsign": "M7FEP"}, lambda a: None)
check("with the dongle it logs in to FreeDMR UK", n.free and n._addr() == ("hotspot.uk.freedmr.link", 62031) and n.net == "FreeDMR")
class FakeSock:
    def __init__(self):
        self.sent, self.replies = [], [b"RPTACK\x01\x02\x03\x04", b"RPTACK", b"RPTACK", b"RPTACK"]

    def sendto(self, b, addr):
        self.sent.append(b)

    def settimeout(self, t):
        pass

    def recvfrom(self, n):
        return self.replies.pop(0), None


n = NetDmr({"hotspot_modem_port": "COM9", "bm_id": "235618401", "bm_callsign": "M7FEP", "freedmr_tgs": "2350"}, lambda a: None)
n.sock = FakeSock()
import hashlib  # noqa: E402
ok = n._login()
kinds = [b[:4] for b in n.sock.sent]
check("FreeDMR login: RPTL, RPTK with passw0rd, RPTC, RPTO with the talkgroups",
      ok and kinds == [b"RPTL", b"RPTK", b"RPTC", b"RPTO"]
      and n.sock.sent[1][8:] == hashlib.sha256(b"\x01\x02\x03\x04passw0rd").digest()
      and n.sock.sent[3].endswith(b"TS2=2350;DIAL=0;VOICE=0;TIMER=0") and n.state == "connected")
check("without the dongle it is BrandMeister as before", not NetDmr({}, lambda a: None).free)

print("FAILED: " + ", ".join(fails) if fails else "ALL PASS")
sys.exit(1 if fails else 0)
