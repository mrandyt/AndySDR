"""BrandMeister network listener: FEC matches DSD-FME, the audio decodes back to the same bits, login works."""
import os, sys, hashlib, struct, socket, threading, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np
from andysdr import netdmr as N
ok = True
def check(n, c, extra=""):
    global ok
    print(("PASS " if c else "FAIL ") + n + ("" if c else " " + str(extra))); ok = ok and c

# parity-check matrices copied from DSD-FME src/fec.c: a codeword DSD-FME accepts has a zero syndrome
HAM_H = [[1,1,1,0,1,0,0],[0,1,1,1,0,1,0],[1,1,0,1,0,0,1]]
GOL_H = [[0,1,0,0,1,1,1,1,1,0,0,0,0,0,0,0,0,0,0,0],[0,1,1,0,1,0,0,0,0,1,0,0,0,0,0,0,0,0,0,0],
         [1,0,1,1,0,1,0,0,0,0,1,0,0,0,0,0,0,0,0,0],[1,1,0,1,1,0,1,0,0,0,0,1,0,0,0,0,0,0,0,0],
         [1,1,1,0,1,1,0,1,0,0,0,0,1,0,0,0,0,0,0,0],[1,0,1,1,1,0,0,1,0,0,0,0,0,1,0,0,0,0,0,0],
         [0,0,0,1,0,0,1,1,0,0,0,0,0,0,1,0,0,0,0,0],[1,1,0,0,0,1,1,0,0,0,0,0,0,0,0,1,0,0,0,0],
         [1,1,1,0,0,0,1,1,0,0,0,0,0,0,0,0,1,0,0,0],[0,0,1,1,1,1,1,0,0,0,0,0,0,0,0,0,0,1,0,0],
         [1,0,0,1,1,1,1,1,0,0,0,0,0,0,0,0,0,0,1,0],[0,1,1,1,0,1,0,1,0,0,0,0,0,0,0,0,0,0,0,1]]
syn = lambda H, c: [sum(h[i] * c[i] for i in range(len(c))) % 2 for h in H]
check("TACT codewords pass DSD-FME's Hamming check", all(not any(syn(HAM_H, N.hamming74([a, b, c, d])))
      for a in (0, 1) for b in (0, 1) for c in (0, 1) for d in (0, 1)))
check("slot-type codewords pass DSD-FME's Golay check", all(not any(syn(GOL_H, N.golay2008([(v >> (7 - i)) & 1 for i in range(8)]))) for v in range(256)))

# de-interleave the CACH the way DSD-FME does and read the slot back
for slot in (0, 1):
    tx = N.cach_bits(slot); cach = [0] * 24
    for k in range(24): cach[N.CACH_IL[k]] = tx[k]
    check(f"CACH says slot {slot + 1}", cach[1] == slot and cach[0] == 1 and not any(syn(HAM_H, cach[:7])))

# a voice burst with the real BS voice sync in the middle
VS = 0x755FD7DF75F7
burst = bytearray(np.random.default_rng(1).integers(0, 256, 33, dtype=np.uint8).tobytes())
bb = N.bytes_to_bits(bytes(burst)); bb[108:156] = [(VS >> (47 - i)) & 1 for i in range(48)]
burst = bytes(int("".join(map(str, bb[i:i + 8])), 2) for i in range(0, 264, 8))
pcm = np.frombuffer(N.timeslot_pair(burst, 1), "<i2").astype(float)
check("60 ms of audio per burst", len(pcm) == 2 * 144 * N.SPS)
sym = pcm[N.SPS // 2::N.SPS]
lv = {1: 3, 0: 1, 2: -1, 3: -3}
amp = np.max(np.abs(sym))
dib = [min(lv, key=lambda d: abs(lv[d] * amp / 3 - s)) for s in sym]
bits = [b for d in dib for b in ((d >> 1) & 1, d & 1)]
second = bits[288 + 24:]
check("the network burst comes out bit for bit", second == bb, sum(a != b for a, b in zip(second, bb)))
sync_syms = dib[144 + 12 + 54:144 + 12 + 78]
DSD_VOICE = "131111333113313313113313"            # DSD-FME's DMR_BS_VOICE_SYNC ('1' = +3, '3' = -3)
check("voice sync matches DSD-FME's pattern", "".join("1" if d == 1 else "3" if d == 3 else "?" for d in sync_syms) == DSD_VOICE)
idle = bits[24:288]
DSD_DATA = "313333111331131131331131"
check("idle slot carries DSD-FME's data sync", "".join("1" if d == 1 else "3" if d == 3 else "?" for d in dib[12 + 54:12 + 78]) == DSD_DATA)
st = idle[98:108] + idle[156:166]
check("idle slot type is valid and says idle", not any(syn(GOL_H, st)) and st[4:8] == [1, 0, 0, 1])

# DMRD parsing
pkt = b"DMRD" + bytes([7]) + (2345678).to_bytes(3, "big") + (235).to_bytes(3, "big") + struct.pack(">I", 1) + bytes([0x80 | 0x10]) + struct.pack(">I", 99) + burst + b"\x00\x00"
d = N.parse_dmrd(pkt)
check("DMRD read: source, talkgroup, slot 2, voice sync", d["src"] == 2345678 and d["dst"] == 235 and d["slot"] == 1 and d["ftype"] == 1 and not d["private"])
check("config packet is the standard 302 bytes", len(N.config_packet(234567801, "M7FEP")) == 302)

# a pretend BrandMeister master on this PC: salt, password check, config, ping, one call
srv = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); srv.bind(("127.0.0.1", 0)); port = srv.getsockname()[1]
PW, SALT, seen = "secret123", b"\x01\x02\x03\x04", []
def master():
    srv.settimeout(5)
    try:
        while True:
            m, a = srv.recvfrom(2048); seen.append(m[:7])
            if m.startswith(b"RPTL"): srv.sendto(b"RPTACK" + SALT, a)
            elif m.startswith(b"RPTK"):
                good = m[8:40] == hashlib.sha256(SALT + PW.encode()).digest()
                srv.sendto(b"RPTACK" + m[4:8] if good else b"MSTNAK" + m[4:8], a)
            elif m.startswith(b"RPTC"):
                srv.sendto(b"RPTACK" + m[4:8], a)
                srv.sendto(pkt, a)
            elif m.startswith(b"RPTPING"): srv.sendto(b"MSTPONG" + m[7:11], a)
            elif m.startswith(b"RPTCL"): return
    except socket.timeout:
        return
threading.Thread(target=master, daemon=True).start()
audio, states = [], []
s = {"bm_host": "127.0.0.1", "bm_port": port, "bm_id": "234567801", "bm_password": PW, "bm_callsign": "M7FEP"}
n = N.NetDmr(s, audio.append, lambda st: states.append(st["state"]))
n.start()
for _ in range(60):
    if audio: break
    time.sleep(0.05)
check("logs in with the hashed password", "connected" in states, states)
check("a call arrives as audio", len(audio) >= 1 and n.calls == 1 and n.last["dst"] == 235)
check("nothing but login, pings and close is ever sent (never DMRD)", all(not x.startswith(b"DMRD") for x in seen), seen)
n.stop(); time.sleep(0.2)
check("disconnects politely", any(x.startswith(b"RPTCL") for x in seen))
st = []; b2 = N.NetDmr(dict(s, bm_password=""), audio.append, lambda x: st.append(x)); b2.sock = None
b2.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
check("...not a login attempt", b2._login() is False and "hotspot password" in b2.error); b2.sock.close()

# decoder manager: while BrandMeister is on, the radio's own audio is not sent to DSD-FME
from andysdr.decoders import DecoderManager, DSD_MODES
check("sub-mode bm runs DSD-FME as DMR", DSD_MODES["bm"] == ["-fs"])
events = []
dm = DecoderManager({}, lambda k, p: events.append((k, p)))
class FakeTcp:
    def __init__(self): self.sent = []; self.clients = [1]
    def send(self, pcm): self.sent.append(pcm)
dm.active = "dsd"; dm.tcp = FakeTcp(); dm.netdmr = object(); dm.dsd_ring = __import__("collections").deque(maxlen=5)
dm.feed({"disc": np.zeros(2400, np.float32), "squelch_open": True})
check("radio audio is held back while BrandMeister feeds the decoder", dm.tcp.sent == [])
dm._bm_status({"state": "error", "error": "BrandMeister refused the password", "calls": 0, "last": None})
check("connection news reaches the screens and the log", any(k == "bm_status" for k, _ in events) and any(k == "decoder_log" or "refused" in str(p) for k, p in events))
print("ALL PASS" if ok else "SOME FAILED")
