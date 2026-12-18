"""AIS (ship transponders, VHF marine channels 87B / 88B) receiver, built in.

Ships send short GMSK bursts at 9600 baud on two channels 50 kHz apart:  AIS 1 = 161.975 MHz and AIS 2 = 162.025 MHz.
A burst is:   training 0101.. | flag 0x7E | data | CRC-16 | flag 0x7E     (NRZI coded, HDLC bit stuffing).
The data is a 6-bit-text / bit-field message (ITU-R M.1371): position reports (types 1 2 3, 18 19), the ship's name,
call sign, type and destination (5, 24), base stations (4), aids to navigation (21) and search-and-rescue aircraft (9).

Written from the published standard.  The input is the dongle's IQ (960 kS/s) with 162.000 MHz inside it; both
channels are taken out at once.  Each burst is found by its power, frequency-demodulated, and decoded at five sample
phases (48 kS/s is exactly five samples a symbol), so no clock recovery is needed: the CRC says which phase was right.
"""
import math
import threading
import time

import numpy as np
from scipy import signal as sps

AIS1, AIS2 = 161975000, 162025000
MID = 162000000
FS_IN = 960000
AIS_CENTRE = 162100000                 # the dongle sits 100 kHz above the two channels, clear of its DC spike
FS_MID = 240000
FS_CH = 48000
BAUD = 9600
SPS = 5
FLAG = "01111110"
MIN_BITS, MAX_BITS = 96, 1008          # shortest / longest message (without the CRC) worth looking at

_S1 = sps.firwin(65, 45000, fs=FS_IN).astype(np.float32)
_S2 = sps.firwin(97, 10500, fs=FS_MID).astype(np.float32)

# ------------------------------------------------------------------------------------------------ frame layer
def crc16_bits(bits):
    """HDLC / X.25 frame check over a string of '0'/'1' in transmission order. A good frame (CRC included) gives 0xF0B8."""
    crc = 0xFFFF
    for ch in bits:
        crc = (crc >> 1) ^ 0x8408 if ((crc ^ (ch == "1")) & 1) else crc >> 1
    return crc


def fcs_bits(payload):
    """The 16 bits to send after ``payload`` (transmission order: low bit first)."""
    crc = crc16_bits(payload) ^ 0xFFFF
    return "".join("1" if (crc >> i) & 1 else "0" for i in range(16))


def stuff(bits):
    out, ones = [], 0
    for ch in bits:
        out.append(ch)
        if ch == "1":
            ones += 1
            if ones == 5:
                out.append("0")
                ones = 0
        else:
            ones = 0
    return "".join(out)


def hdlc_frames(stream):
    """Every frame (without flags, unstuffed, CRC still attached) between two flags that passes the CRC."""
    out = []
    pos = stream.find(FLAG)
    while pos >= 0:
        nxt = stream.find(FLAG, pos + 7)
        if nxt < 0:
            break
        raw = stream[pos + 8:nxt]
        if MIN_BITS + 16 <= len(raw) <= (MAX_BITS + 16) * 1.2 and "111111" not in raw:
            u = raw.replace("111110", "11111")
            if MIN_BITS + 16 <= len(u) <= MAX_BITS + 16 and crc16_bits(u) == 0xF0B8:
                out.append(u[:-16])
        pos = nxt
    return out


# ------------------------------------------------------------------------------------------------ message layer
SHIP_TYPES = {20: "Wing-in-ground", 30: "Fishing", 31: "Towing", 32: "Towing (large)", 33: "Dredger", 34: "Diving ops",
              35: "Military", 36: "Sailing", 37: "Pleasure craft", 50: "Pilot", 51: "Search & rescue", 52: "Tug",
              53: "Port tender", 54: "Anti-pollution", 55: "Law enforcement", 58: "Medical", 59: "Non-combatant"}
SHIP_GROUPS = {2: "Wing-in-ground", 4: "High-speed craft", 6: "Passenger", 7: "Cargo", 8: "Tanker", 9: "Other"}
NAV_STATUS = ["Under way (engine)", "At anchor", "Not under command", "Restricted manoeuvrability", "Constrained by draught",
              "Moored", "Aground", "Fishing", "Under way (sailing)", "HSC", "WIG", "Towing astern", "Pushing / towing",
              "(reserved)", "AIS-SART", "Not defined"]
AID_TYPES = {1: "Reference point", 2: "RACON", 3: "Fixed structure", 4: "Spare", 5: "Light, no sectors", 6: "Light, sectors",
             7: "Leading light front", 8: "Leading light rear", 9: "Beacon, cardinal N", 10: "Beacon, cardinal E",
             11: "Beacon, cardinal S", 12: "Beacon, cardinal W", 13: "Beacon, port hand", 14: "Beacon, starboard hand",
             15: "Beacon, preferred ch. port", 16: "Beacon, preferred ch. stbd", 17: "Beacon, isolated danger",
             18: "Beacon, safe water", 19: "Beacon, special mark", 20: "Cardinal mark N", 21: "Cardinal mark E",
             22: "Cardinal mark S", 23: "Cardinal mark W", 24: "Port hand mark", 25: "Starboard hand mark",
             26: "Preferred channel port", 27: "Preferred channel stbd", 28: "Isolated danger", 29: "Safe water",
             30: "Special mark", 31: "Light vessel / LANBY"}
_FLAGS = {}
for _c, _r in {"UK": [232, 233, 234, 235], "Ireland": [250], "France": [226, 227, 228], "Germany": [211, 218],
               "Netherlands": [244, 245, 246], "Belgium": [205], "Denmark": [219, 220], "Norway": [257, 258, 259],
               "Sweden": [265, 266], "Finland": [230], "Spain": [224, 225], "Italy": [247], "Greece": [237, 239, 240, 241],
               "Portugal": [255, 263], "USA": [338, 366, 367, 368, 369], "Canada": [316], "Russia": [273],
               "Liberia": [636, 637], "Panama": [351, 352, 353, 354, 355, 356, 357, 370, 371, 372, 373], "Marshall Is.": [538],
               "Malta": [215, 229, 248, 249, 256], "Cyprus": [209, 210, 212], "Bahamas": [308, 309, 311], "China": [412, 413, 414],
               "Hong Kong": [477], "Japan": [431, 432], "Singapore": [563, 564, 565, 566], "Poland": [261],
               "Estonia": [276], "Latvia": [275], "Lithuania": [277], "Gibraltar": [236], "Luxembourg": [253],
               "Switzerland": [269], "Turkey": [271], "Antigua": [304, 305], "Barbados": [314]}.items():
    for _m in _r:
        _FLAGS[_m] = _c


def mmsi_country(mmsi):
    s = "%09d" % mmsi
    mid = int(s[:3])
    if s.startswith("111") or s.startswith("970") or s.startswith("972") or s.startswith("974"):
        mid = int(s[3:6])                           # SAR aircraft / SART / MOB / EPIRB carry the country after the prefix
    elif s.startswith("99"):
        mid = int(s[2:5])                           # aids to navigation
    elif s.startswith("00"):
        mid = int(s[2:5])                           # base stations
    elif s.startswith("0"):
        return ""                                   # a group call
    return _FLAGS.get(mid, "")


def ship_type_name(t):
    if not t:
        return ""
    return SHIP_TYPES.get(t) or (SHIP_GROUPS.get(t // 10, "") + (" ship" if t // 10 in (6, 7, 8) else ""))


def _u(b, a, z):
    return int(b[a:z], 2)


def _s(b, a, z):
    v = int(b[a:z], 2)
    return v - (1 << (z - a)) if v >= 1 << (z - a - 1) else v


def _txt(b, a, z):
    out = []
    for i in range(a, z - 5, 6):
        v = int(b[i:i + 6], 2)
        out.append(chr(v + 64) if v < 32 else chr(v))
    s = "".join(out)
    cut = s.find("@")
    if cut >= 0:
        s = s[:cut]
    return s.strip()


def _lonlat(b, la, lz, oa, oz):
    lon = _s(b, la, lz) / 600000.0
    lat = _s(b, oa, oz) / 600000.0
    if abs(lon) > 180 or abs(lat) > 90:
        return None, None
    return round(lat, 5), round(lon, 5)


def _sog(v, div=10.0):
    return None if v == 1023 else round(v / div, 1)


def _cog(v):
    return None if v >= 3600 else round(v / 10.0, 1)


def _hdg(v):
    return None if v >= 360 else v


def _dims(b, a):
    bow, stern, port, stbd = _u(b, a, a + 9), _u(b, a + 9, a + 18), _u(b, a + 18, a + 24), _u(b, a + 24, a + 30)
    if not (bow or stern or port or stbd):
        return None, None
    return bow + stern, port + stbd


def parse(bits):
    """Message bits -> dict, or None for a type / length this decoder does not know (that is how rubbish is thrown out)."""
    n = len(bits)
    if n < 38:
        return None
    t = _u(bits, 0, 6)
    ok = {1: n == 168, 2: n == 168, 3: n == 168, 4: n == 168, 5: 416 <= n <= 432, 9: n == 168, 18: n == 168,
          19: n == 312, 21: 272 <= n <= 360, 24: 160 <= n <= 176}
    if not ok.get(t):
        return None
    mmsi = _u(bits, 8, 38)
    if not 1000000 <= mmsi < 1000000000:
        return None
    m = {"type": t, "mmsi": mmsi}
    if t in (1, 2, 3):
        m.update(status=_u(bits, 38, 42), sog=_sog(_u(bits, 50, 60)), cog=_cog(_u(bits, 116, 128)),
                 hdg=_hdg(_u(bits, 128, 137)), cls="A")
        m["lat"], m["lon"] = _lonlat(bits, 61, 89, 89, 116)
    elif t == 4:
        m["cls"] = "Base"
        m["lat"], m["lon"] = _lonlat(bits, 79, 107, 107, 134)
    elif t == 5:
        m.update(imo=_u(bits, 40, 70), callsign=_txt(bits, 70, 112), name=_txt(bits, 112, 232), shiptype=_u(bits, 232, 240),
                 draught=_u(bits, 294, 302) / 10.0, dest=_txt(bits, 302, 422), cls="A")
        m["length"], m["beam"] = _dims(bits, 240)
    elif t == 9:
        m.update(alt=_u(bits, 38, 50), sog=_sog(_u(bits, 50, 60), 1.0), cog=_cog(_u(bits, 116, 128)), cls="SAR")
        m["lat"], m["lon"] = _lonlat(bits, 61, 89, 89, 116)
    elif t == 18:
        m.update(sog=_sog(_u(bits, 46, 56)), cog=_cog(_u(bits, 112, 124)), hdg=_hdg(_u(bits, 124, 133)), cls="B")
        m["lat"], m["lon"] = _lonlat(bits, 57, 85, 85, 112)
    elif t == 19:
        m.update(sog=_sog(_u(bits, 46, 56)), cog=_cog(_u(bits, 112, 124)), hdg=_hdg(_u(bits, 124, 133)), cls="B",
                 name=_txt(bits, 143, 263), shiptype=_u(bits, 263, 271))
        m["lat"], m["lon"] = _lonlat(bits, 57, 85, 85, 112)
        m["length"], m["beam"] = _dims(bits, 271)
    elif t == 21:
        m.update(aid=_u(bits, 38, 43), name=_txt(bits, 43, 163), cls="AtoN")
        if n > 272:
            m["name"] = (m["name"] + _txt(bits, 272, n - (n - 272) % 6)).strip()
        m["lat"], m["lon"] = _lonlat(bits, 164, 192, 192, 219)
    elif t == 24:
        m["cls"] = "B"
        if _u(bits, 38, 40) == 0:
            m["name"] = _txt(bits, 40, 160)
        else:
            m.update(shiptype=_u(bits, 40, 48), callsign=_txt(bits, 90, 132))
            m["length"], m["beam"] = _dims(bits, 132)
    return m


def encode(msg):
    """Inverse of parse() for the types the tests and the self-test use (1, 5, 18, 21, 24). Returns the message bits."""
    def u(v, n):
        return format(int(v) & ((1 << n) - 1), "0%db" % n)

    def txt(s, chars):
        s = (s or "").upper()[:chars].ljust(chars, "@")
        return "".join(u(ord(c) - 64 if ord(c) >= 64 else ord(c), 6) for c in s)

    t = msg["type"]
    head = u(t, 6) + u(0, 2) + u(msg["mmsi"], 30)
    lo = lambda v, n: u(round((v if v is not None else 181) * 600000), n)       # noqa: E731
    la = lambda v, n: u(round((v if v is not None else 91) * 600000), n)        # noqa: E731
    if t in (1, 2, 3):
        return (head + u(msg.get("status", 0), 4) + u(-128, 8) + u(round((msg.get("sog") or 0) * 10), 10) + "0"
                + lo(msg.get("lon"), 28) + la(msg.get("lat"), 27) + u(round((msg.get("cog") or 0) * 10), 12)
                + u(msg.get("hdg", 511), 9) + u(30, 6) + u(0, 2) + u(0, 3) + u(0, 1) + u(0, 19))
    if t == 5:
        return (head + u(0, 2) + u(msg.get("imo", 0), 30) + txt(msg.get("callsign"), 7) + txt(msg.get("name"), 20)
                + u(msg.get("shiptype", 0), 8) + u(msg.get("bow", 0), 9) + u(msg.get("stern", 0), 9) + u(msg.get("port", 0), 6)
                + u(msg.get("stbd", 0), 6) + u(1, 4) + u(0, 4) + u(0, 5) + u(24, 5) + u(60, 6)
                + u(round(msg.get("draught", 0) * 10), 8) + txt(msg.get("dest"), 20) + u(0, 1) + u(0, 1))
    if t == 18:
        return (head + u(0, 8) + u(round((msg.get("sog") or 0) * 10), 10) + "0" + lo(msg.get("lon"), 28)
                + la(msg.get("lat"), 27) + u(round((msg.get("cog") or 0) * 10), 12) + u(msg.get("hdg", 511), 9) + u(30, 6)
                + u(0, 2) + u(0, 7) + u(0, 20))
    if t == 21:
        return (head + u(msg.get("aid", 1), 5) + txt(msg.get("name"), 20) + "0" + lo(msg.get("lon"), 28)
                + la(msg.get("lat"), 27) + u(0, 9) + u(0, 9) + u(0, 6) + u(0, 6) + u(1, 4) + u(60, 6) + u(0, 1) + u(0, 8)
                + u(0, 1) + u(0, 1) + u(0, 1) + u(0, 1))
    if t == 24:
        if msg.get("part", 0) == 0:
            return head + u(0, 2) + txt(msg.get("name"), 20) + u(0, 8)
        return (head + u(1, 2) + u(msg.get("shiptype", 0), 8) + u(0, 42) + txt(msg.get("callsign"), 7)
                + u(msg.get("bow", 0), 9) + u(msg.get("stern", 0), 9) + u(msg.get("port", 0), 6) + u(msg.get("stbd", 0), 6)
                + u(0, 6))
    raise ValueError("cannot encode type %s" % t)


def frame_bits(msg_bits):
    """training + flag + stuffed(data + CRC) + flag, ready for NRZI / modulation."""
    body = msg_bits + fcs_bits(msg_bits)
    return "01" * 12 + FLAG + stuff(body) + FLAG + "0" * 8


# ------------------------------------------------------------------------------------------------ the ship table
class AisTable:
    """Every ship / base station / aid heard, kept by MMSI. Thread-safe; snapshot() is what the screen gets."""
    KEEP_S = 3 * 3600

    def __init__(self, pos_fn=None):
        self.ships = {}
        self.pos_fn = pos_fn
        self.lock = threading.Lock()
        self.total = 0
        self.by_type = {}
        self.chan = {1: 0, 2: 0}
        self.t0 = time.time()
        self._recent = []

    def clear(self):
        with self.lock:
            self.ships.clear()
            self.total = 0
            self.by_type = {}
            self.chan = {1: 0, 2: 0}
            self._recent = []

    def update(self, msg, chan, now=None, db=None):
        now = now or time.time()
        with self.lock:
            self.total += 1
            self.by_type[msg["type"]] = self.by_type.get(msg["type"], 0) + 1
            self.chan[chan] = self.chan.get(chan, 0) + 1
            self._recent.append(now)
            s = self.ships.get(msg["mmsi"])
            if s is None:
                s = self.ships[msg["mmsi"]] = {"mmsi": msg["mmsi"], "first": now, "n": 0, "trail": []}
                s["country"] = mmsi_country(msg["mmsi"])
            s["n"] += 1
            s["last"] = now
            s["chan"] = chan
            if db is not None:
                s["db"] = round(db, 1)
            for k in ("cls", "name", "callsign", "dest", "shiptype", "imo", "length", "beam", "draught", "status", "aid", "alt"):
                if msg.get(k) not in (None, "", 0) or (k == "status" and k in msg):
                    s[k] = msg[k]
            if msg.get("lat") is not None:
                s["lat"], s["lon"], s["pos_t"] = msg["lat"], msg["lon"], now
                tr = s["trail"]
                if not tr or abs(tr[-1][0] - msg["lat"]) + abs(tr[-1][1] - msg["lon"]) > 0.0003:
                    tr.append((msg["lat"], msg["lon"]))
                    del tr[:-40]
            for k in ("sog", "cog", "hdg"):
                if k in msg:
                    s[k] = msg[k]
            return s

    def prune(self, now=None):
        now = now or time.time()
        with self.lock:
            for k in [k for k, s in self.ships.items() if now - s["last"] > self.KEEP_S]:
                del self.ships[k]
            self._recent = [t for t in self._recent if now - t < 60]

    def stats(self, now=None):
        now = now or time.time()
        with self.lock:
            rate = len([t for t in self._recent if now - t < 60]) / 60.0
            return {"ships": len(self.ships), "with_pos": sum(1 for s in self.ships.values() if "lat" in s),
                    "msgs": self.total, "rate": round(rate, 2), "ch1": self.chan.get(1, 0), "ch2": self.chan.get(2, 0),
                    "types": dict(self.by_type)}

    def snapshot(self, now=None):
        now = now or time.time()
        me = None
        try:
            me = self.pos_fn() if self.pos_fn else None
        except Exception:                                   # noqa: BLE001
            me = None
        out = []
        with self.lock:
            for s in self.ships.values():
                r = {k: v for k, v in s.items() if k not in ("trail", "first", "pos_t")}
                r["age"] = round(now - s["last"])
                r["tname"] = AID_TYPES.get(s.get("aid", 0), "") if s.get("cls") == "AtoN" else ship_type_name(s.get("shiptype", 0))
                if s.get("status") is not None and s.get("cls") == "A":
                    r["sname"] = NAV_STATUS[s["status"] & 15]
                if "lat" in s and me:
                    r["dist"], r["brg"] = distance_nm(me[0], me[1], s["lat"], s["lon"])
                r["trail"] = [[round(a, 4), round(b, 4)] for a, b in s["trail"][-25:]]
                out.append(r)
        out.sort(key=lambda r: r["age"])
        return out[:1500]


def distance_nm(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    d = 2 * 3440.065 * math.asin(min(1.0, math.sqrt(a)))
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return round(d, 1), round((math.degrees(math.atan2(y, x)) + 360) % 360)


# ------------------------------------------------------------------------------------------------ the radio side
class _Chan:
    """One AIS channel at 48 kS/s complex: finds bursts by power and decodes each one."""
    HIST = 14400                    # 0.3 s kept
    GAP = 96                        # a dip shorter than 2 ms does not end a burst
    MINLEN = 560                    # bursts shorter than ~12 ms are noise

    def __init__(self, num, on_msg):
        self.num = num
        self.on_msg = on_msg
        self.hist = np.zeros(0, np.complex64)
        self.base = 0                # absolute index of hist[0]
        self.done = 0                # absolute index up to which bursts have been handled
        self.floor = None
        self.bursts = 0
        self.decoded = 0
        self.rejected = 0
        self.last_db = None

    def feed(self, y):
        self.hist = np.concatenate((self.hist, y.astype(np.complex64)))
        if len(self.hist) > self.HIST:
            cut = len(self.hist) - self.HIST
            self.hist = self.hist[cut:]
            self.base += cut
        p = (self.hist.real ** 2 + self.hist.imag ** 2).astype(np.float32)
        env = np.convolve(p, np.full(24, 1 / 24, np.float32), "same")
        fl = float(np.percentile(env, 25)) + 1e-12
        if self.floor is None or fl < self.floor * 3:
            self.floor = fl if self.floor is None else 0.9 * self.floor + 0.1 * fl
        act = env > self.floor * 3.0
        if not act.any():
            return
        d = np.diff(np.concatenate(([0], act.view(np.int8), [0])))
        starts, ends = np.nonzero(d == 1)[0], np.nonzero(d == -1)[0]
        segs = []
        for a, b in zip(starts, ends):
            if segs and a - segs[-1][1] < self.GAP:
                segs[-1][1] = b
            else:
                segs.append([a, b])
        n = len(self.hist)
        for a, b in segs:
            if b >= n - self.GAP:                       # still going: wait for the next block
                if b - a > 8000:                        # ...unless it never stops (a carrier): ignore it
                    self.done = max(self.done, self.base + b)
                continue
            if self.base + a < self.done or b - a < self.MINLEN:
                continue
            self.done = self.base + b
            self.bursts += 1
            seg = self.hist[max(0, a - 72):min(n, b + 72)]
            self.last_db = round(float(10 * np.log10(np.mean(np.abs(seg) ** 2) / self.floor + 1e-9)), 1)
            self._decode(seg)

    def _decode(self, seg):
        d = np.angle(seg[1:] * np.conj(seg[:-1]))
        core = np.clip(d[60:-60] if len(d) > 200 else d, -1.0, 1.0)
        dc = float((np.percentile(core, 15) + np.percentile(core, 85)) / 2)
        db = np.convolve(d, np.full(SPS, 1.0 / SPS), "full")[:len(d)]
        seen = set()
        for ph in range(SPS):
            s = db[SPS - 1 + ph::SPS]
            if len(s) < 150:
                continue
            hi = s > dc
            bits = ~(hi[1:] ^ hi[:-1])                  # NRZI: no change = 1
            text = (bits.astype(np.uint8) + 48).tobytes().decode()
            for payload in hdlc_frames(text):
                if payload in seen:
                    continue
                seen.add(payload)
                m = parse(payload)
                if m is None:
                    self.rejected += 1
                    continue
                self.decoded += 1
                m["chan"] = self.num
                try:
                    self.on_msg(m, self.num, self.last_db)
                except Exception:                       # noqa: BLE001
                    pass


class AisDecoder:
    """Both AIS channels out of one IQ stream. process(iq) -> None; messages go to on_msg(msg, chan, db).
    The stream may run at any multiple of 240 kS/s (960 kS/s for the dongle, 2.4 MS/s for the RSP2); ``centre`` is the
    hardware centre frequency."""

    def __init__(self, on_msg, centre=AIS_CENTRE, fs_in=FS_IN):
        self.centre = int(centre)
        self.fs_in = int(fs_in)
        if self.fs_in % FS_MID or self.fs_in < FS_MID:
            raise ValueError(f"AIS needs a sample rate that is a multiple of {FS_MID} (got {self.fs_in})")
        self.dec1 = self.fs_in // FS_MID
        self.s1 = _S1 if self.fs_in == FS_IN else sps.firwin(16 * self.dec1 + 1, 45000, fs=self.fs_in)
        self.n0 = 0
        self.n1 = 0
        self.n2 = 0
        self.zi1 = np.zeros(len(self.s1) - 1, np.complex64)
        self.zi2 = [np.zeros(len(_S2) - 1, np.complex64) for _ in range(2)]
        self.k1 = 0                  # samples already used by the first decimator
        self.k2 = [0, 0]
        self.ch = [_Chan(1, on_msg), _Chan(2, on_msg)]
        self.fch = (AIS1 - MID, AIS2 - MID)

    @staticmethod
    def _phasor(f, n0, n, fs):
        k = (np.arange(n, dtype=np.int64) + n0) * int(f) % int(fs)
        return np.exp(-2j * np.pi * k / fs).astype(np.complex64)

    def process(self, x):
        x = np.asarray(x, np.complex64)
        if not len(x):
            return
        y = x * self._phasor(MID - self.centre, self.n0, len(x), self.fs_in)
        self.n0 = (self.n0 + len(x)) % self.fs_in
        y, self.zi1 = sps.lfilter(self.s1, 1.0, y, zi=self.zi1)
        first = (-self.k1) % self.dec1
        y = y[first::self.dec1]
        self.k1 = (self.k1 + len(x)) % self.dec1
        if not len(y):
            return
        for i, f in enumerate(self.fch):
            z = y * self._phasor(f, self.n2, len(y), FS_MID)
            z, self.zi2[i] = sps.lfilter(_S2, 1.0, z, zi=self.zi2[i])
            first = (-self.k2[i]) % 5
            self.ch[i].feed(z[first::5])
            self.k2[i] = (self.k2[i] + len(y)) % 5
        self.n2 = (self.n2 + len(y)) % FS_MID

    def stats(self):
        return {"bursts": [c.bursts for c in self.ch], "decoded": [c.decoded for c in self.ch],
                "rejected": [c.rejected for c in self.ch], "db": [c.last_db for c in self.ch]}


# ------------------------------------------------------------------------------------------------ test signal
def modulate(bits, fs=FS_CH, dev=2400.0, bt=0.4, ramp_ms=1.0):
    """AIS GMSK burst at ``fs`` (a multiple of 9600): NRZI, Gaussian-filtered, +-dev Hz. Used by the tests and the self-test."""
    sps_ = int(round(fs / BAUD))
    lvl, out = 1.0, []
    for b in bits:
        if b == "0":
            lvl = -lvl
        out.append(lvl)
    x = np.repeat(np.array(out, np.float64), sps_)
    t = np.arange(-2 * sps_, 2 * sps_ + 1) / sps_
    sig = math.sqrt(math.log(2)) / (2 * math.pi * bt)
    g = np.exp(-t * t / (2 * sig * sig))
    g /= g.sum()
    x = np.convolve(np.concatenate((np.full(2 * sps_, x[0]), x, np.full(2 * sps_, x[-1]))), g, "same")[2 * sps_:-2 * sps_]
    ph = 2 * np.pi * np.cumsum(x * dev) / fs
    iq = np.exp(1j * ph)
    r = max(2, int(fs * ramp_ms / 1000))
    env = np.ones(len(iq))
    env[:r] = 0.5 - 0.5 * np.cos(np.pi * np.arange(r) / r)
    env[-r:] = env[:r][::-1]
    return (iq * env).astype(np.complex64)
