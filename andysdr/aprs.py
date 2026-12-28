"""APRS: who is on the air, where, and what they say (Andy, 28 Dec 2026: "I have purchased a Radtel RT-950 Pro, don't know if we can incorporate it").

Packets come in from two places: the RT-950 Pro over Bluetooth (rt950.py; the handheld is the receiver and its built-in modem
hands over whole packets), and multimon-ng on any receiver tuned to 144.800 MHz (Europe) or 145.825 MHz (ISS).  Both end up in
one table of stations with a map, a packet list and the messages.  Receive only: nothing is ever transmitted from here.

Written from the published standards: AX.25 2.2, the KISS protocol (Chepponis & Karn) and the APRS Protocol Reference 1.0.1
with its 1.1 / 1.2 additions.
"""
import csv
import json
import logging
import math
import os
import re
import threading
import time
from collections import deque

from .ais import distance_nm
from .quietlog import swallowed

log = logging.getLogger("andysdr.aprs")

FEND, FESC, TFEND, TFESC = 0xC0, 0xDB, 0xDC, 0xDD
KEEP_S = 24 * 3600                                          # a station is forgotten after a day without a packet
CALL = re.compile(r"^[A-Z0-9]{1,6}(-[0-9A-Z]{1,2})?$")
TNC2 = re.compile(r"^([A-Z0-9]{1,6}(?:-[0-9A-Z]{1,2})?)>([A-Z0-9]{1,9}(?:-[0-9A-Z]{1,2})?)((?:,[A-Za-z0-9*-]{1,12})*):(.*)$", re.S)

SYMBOLS = {                                                 # the usual ones, in plain words; anything else shows as its two characters
    "/!": "Police", "/#": "Digipeater", "/$": "Phone", "/&": "Internet gateway", "/'": "Small aircraft", "/(": "Mobile satellite station",
    "/+": "Red Cross", "/,": "Scouts", "/-": "House", "/.": "X", "//": "Dot", "/:": "Fire", "/;": "Camp site", "/<": "Motorbike",
    "/=": "Train", "/>": "Car", "/?": "File server", "/@": "Hurricane", "/A": "First aid", "/E": "Eyeball", "/F": "Tractor",
    "/H": "Hotel", "/I": "Network station", "/K": "School", "/L": "PC user", "/M": "Mac user", "/O": "Balloon", "/P": "Police car",
    "/R": "Camper van", "/S": "Space shuttle", "/U": "Bus", "/X": "Helicopter", "/Y": "Yacht", "/[": "Person walking", "/\\": "Direction finder",
    "/^": "Large aircraft", "/_": "Weather station", "/`": "Dish antenna", "/a": "Ambulance", "/b": "Bicycle", "/f": "Fire engine",
    "/g": "Glider", "/h": "Hospital", "/i": "Island group", "/j": "Jeep", "/k": "Truck", "/l": "Laptop", "/n": "Node", "/r": "Repeater",
    "/s": "Power boat", "/u": "Lorry", "/v": "Van", "/w": "Water station", "/y": "House with a beam", "\\-": "House (HF)", "\\>": "Car",
    "\\k": "SUV", "\\n": "Node", "\\^": "Aircraft", "\\_": "Weather site", "\\#": "Digipeater", "\\&": "Gateway", "\\s": "Ship",
    "\\S": "Satellite", "\\u": "Lorry", "\\v": "Van", "\\r": "Restaurant", "\\0": "Voice node", "\\a": "Digital voice node", "\\j": "Works",
    "\\O": "Balloon", "\\h": "Shop", "\\m": "Milepost", "\\.": "Unsure of position", "\\[": "Person", "\\w": "Flooding", "\\b": "Dust",
}
WALK, CAR, HOUSE, WX, RELAY, AIR, BOAT = "walk", "car", "house", "wx", "relay", "air", "boat"
_GROUP = {WALK: "[be", CAR: ">jkuvUPRaf<F=", HOUSE: "-yKhH;", WX: "_", RELAY: "#&rnI0", AIR: "'^XgOS", BOAT: "sYC"}


def symbol_name(sym):
    if not sym or len(sym) < 2:
        return ""
    if sym in SYMBOLS:
        return SYMBOLS[sym]
    if sym[0] not in "/\\":                                 # an overlay: a letter or digit over a symbol of the second table
        base = SYMBOLS.get("\\" + sym[1])
        return f"{base} ({sym[0]})" if base else sym
    return sym


def symbol_group(sym):
    c = sym[1] if sym and len(sym) > 1 else ""
    return next((g for g, chars in _GROUP.items() if c and c in chars), "other")


# --------------------------------------------------------------------------------------------------- KISS and AX.25
class KissReader:
    """Bytes in any pieces -> whole packets.  Bluetooth hands them over 20 or so at a time, a packet is up to 330.

    Also reads text lines ("M7ABC-7>APRS,WIDE1-1:..."), which some firmware sends in place of KISS frames."""
    MAX = 1200

    def __init__(self):
        self.buf = bytearray()

    def feed(self, data):
        """-> [("kiss", bytes) or ("text", str)]"""
        self.buf += data
        out = []
        while self.buf:
            a = self.buf.find(FEND)
            if a < 0:                                       # no frame mark at all: text lines, or the middle of something
                while True:
                    n = min((i for i in (self.buf.find(10), self.buf.find(13)) if i >= 0), default=-1)
                    if n < 0:
                        break
                    self._text(self.buf[:n], out)
                    del self.buf[:n + 1]
                if len(self.buf) > self.MAX:
                    self.buf.clear()
                break
            if a > 0:                                       # text or rubbish before the frame
                for ln in re.split(rb"[\r\n]+", bytes(self.buf[:a])):
                    self._text(ln, out)
                del self.buf[:a]
            b = self.buf.find(FEND, 1)
            if b < 0:
                if len(self.buf) > self.MAX:
                    self.buf.clear()
                break
            body = bytes(self.buf[1:b])
            del self.buf[:b]                                # the closing mark may also open the next frame
            if body:
                out.append(("kiss", unescape(body)))
            elif len(self.buf) == 1:
                break
        return out

    @staticmethod
    def _text(raw, out):
        t = bytes(raw).decode("latin-1").strip("\x00\r\n ")
        if TNC2.match(t):
            out.append(("text", t))


def unescape(b):
    out, i = bytearray(), 0
    while i < len(b):
        if b[i] == FESC and i + 1 < len(b):
            out.append({TFEND: FEND, TFESC: FESC}.get(b[i + 1], b[i + 1]))
            i += 2
        else:
            out.append(b[i])
            i += 1
    return bytes(out)


def kiss_frame(payload, cmd=0):
    """The other way round (for the tests)."""
    b = bytes([cmd]) + payload
    return bytes([FEND]) + b.replace(b"\xdb", b"\xdb\xdd").replace(b"\xc0", b"\xdb\xdc") + bytes([FEND])


def _addr(b):
    call = bytes(x >> 1 for x in b[:6]).decode("latin-1").rstrip()
    ssid = (b[6] >> 1) & 15
    return (f"{call}-{ssid}" if ssid else call), bool(b[6] & 0x80), bool(b[6] & 1)


def ax25_ui(p):
    """An AX.25 frame without its check sum -> {src, dst, path, info (bytes)}, or None when it is not an APRS (UI) frame."""
    if len(p) < 16:
        return None
    if any(x & 1 for x in p[:13]):                          # only the last address has its lowest bit set
        return None
    dst, _, _ = _addr(p[0:7])
    src, _, last = _addr(p[7:14])
    i, path = 14, []
    while not last:
        if i + 7 > len(p) or len(path) >= 8 or any(x & 1 for x in p[i:i + 6]):
            return None
        c, used, last = _addr(p[i:i + 7])
        path.append(c + ("*" if used else ""))
        i += 7
    if not CALL.match(src) or not CALL.match(dst) or i + 2 > len(p) or p[i] & 0xEF != 0x03:
        return None
    return {"src": src, "dst": dst, "path": path, "info": bytes(p[i + 2:])}


def make_ui(src, dst, path, info):
    """For the tests: a UI frame."""
    def a(c, last, used=False):
        call, _, ssid = c.partition("-")
        return bytes(ord(x) << 1 for x in call.ljust(6)) + bytes([0x60 | (int(ssid or 0) << 1) | (0x80 if used else 0) | (1 if last else 0)])
    path = list(path)
    out = a(dst, False) + a(src, not path)
    for k, c in enumerate(path):
        out += a(c.rstrip("*"), k == len(path) - 1, c.endswith("*"))
    return out + b"\x03\xf0" + (info if isinstance(info, bytes) else info.encode("latin-1"))


def from_kiss(b):
    """The contents of one KISS frame -> a UI frame.  Allows for a modem that leaves out the type byte or leaves the check sum on."""
    for body in ([b[1:]] if b and b[0] & 15 == 0 else []) + [b]:
        f = ax25_ui(body)
        if f:
            if len(f["info"]) > 2 and _crc(body[:-2]) == body[-2] | body[-1] << 8:
                f["info"] = f["info"][:-2]
            return f
    return None


def _crc(b):
    c = 0xFFFF
    for x in b:
        c ^= x
        for _ in range(8):
            c = (c >> 1) ^ 0x8408 if c & 1 else c >> 1
    return c ^ 0xFFFF


def from_text(t):
    m = TNC2.match(t)
    if not m:
        return None
    return {"src": m[1], "dst": m[2], "path": [x for x in m[3].split(",") if x], "info": m[4].encode("latin-1", "replace")}


# --------------------------------------------------------------------------------------------------- what a packet says
_POS = re.compile(r"^([0-9 ]{4}\.[0-9 ]{2})([NSns])(.)([0-9 ]{5}\.[0-9 ]{2})([EWew])(.)", re.S)


def _deg(txt, n):
    """DDMM.hh, with blanks where the sender hides the exact place -> degrees (the middle of what is left open)."""
    t = list(txt)
    first = True
    for i, c in enumerate(t):
        if c == " ":
            t[i] = ("3" if i == n else "5") if first else "0"
            first = False
    t = "".join(t)
    d, m = int(t[:n]), float(t[n:])
    return d + m / 60 if m < 60 else None


def _pos_plain(s):
    m = _POS.match(s)
    if not m:
        return None
    try:
        la, lo = _deg(m[1], 2), _deg(m[4], 3)
    except ValueError:
        return None
    if la is None or lo is None or la > 90 or lo > 180:
        return None
    out = {"lat": -la if m[2] in "Ss" else la, "lon": -lo if m[5] in "Ww" else lo, "symbol": m[3] + m[6]}
    if " " in m[1]:
        out["vague"] = m[1].count(" ")
    return out, s[m.end():]


def _b91(s):
    v = 0
    for c in s:
        v = v * 91 + ord(c) - 33
    return v


def _pos_packed(s):
    if len(s) < 13 or not re.match(r"[/\\A-Za-j]", s[0]) or any(not 33 <= ord(c) <= 124 for c in s[1:9]):
        return None
    out = {"lat": 90 - _b91(s[1:5]) / 380926, "lon": -180 + _b91(s[5:9]) / 190463, "symbol": (chr(ord(s[0]) - 49) if "a" <= s[0] <= "j" else s[0]) + s[9]}
    c, sp, t = ord(s[10]) - 33, ord(s[11]) - 33, ord(s[12]) - 33
    if s[10] != " " and c >= 0:
        if t & 0x18 == 0x10:
            out["alt_m"] = round(1.002 ** (c * 91 + sp) * 0.3048)
        elif c < 90:
            out["cse"], out["kmh"] = (c * 4) % 360, round((1.08 ** sp - 1) * 1.852, 1)
    return out, s[13:]


def _position(s):
    return _pos_plain(s) or _pos_packed(s)


def _extras(out, rest):
    """Course and speed, weather, altitude: taken out of the text that follows a position."""
    if out.get("symbol", "  ")[1:] == "_":
        wx, rest = weather(rest)
        if wx:
            out["wx"] = wx
    else:
        m = re.match(r"^(\d{3})/(\d{3})", rest)
        if m:
            if int(m[1]) <= 360:
                out["cse"], out["kmh"] = int(m[1]) % 360, round(int(m[2]) * 1.852, 1)
            rest = rest[7:]
        elif re.match(r"^PHG\d{4}", rest):
            rest = rest[7:].lstrip("/")
    m = re.search(r"/A=(-?\d{5,6})", rest)
    if m:
        out["alt_m"] = round(int(m[1]) * 0.3048)
        rest = rest[:m.start()] + rest[m.end():]
    rest = re.sub(r"![\x21-\x7b][\x20-\x7b]{2}!", "", rest)       # the extra decimals (DAO)
    c = _clean(rest.lstrip("/ "))
    if c:
        out["comment"] = c
    return out


def weather(s):
    """-> ({temp_c, hum, press, wind_dir, wind_kmh, gust_kmh, rain_mm, rain24_mm}, the text that is left)"""
    m = re.match(r"^(?:(\d{3}|\.{3}|   )/(\d{3}|\.{3}|   )|c(\d{3}|\.{3}|   )s(\d{3}|\.{3}|   ))", s)
    if not m:
        return None, s
    out, num = {}, lambda v: int(v) if v and v.strip(" .").lstrip("-").isdigit() else None
    d, w = num(m[1] or m[3]), num(m[2] or m[4])
    if d is not None:
        out["wind_dir"] = d % 360
    if w is not None:
        out["wind_kmh"] = round(w * 1.609)
    i = m.end()
    for k, n in iter(lambda: ((lambda q: (q[1], q[2]) if q else None)(re.match(r"([gtrpPhbLlsS#])(-?\d{1,6}|\.{2,6}| {2,6})", s[i:])) or (None, None)), (None, None)):
        width = {"g": 3, "t": 3, "r": 3, "p": 3, "P": 3, "h": 2, "b": 5, "L": 3, "l": 3, "s": 3, "S": 3, "#": 3}[k]
        n = n[:width]
        i += 1 + len(n)
        v = num(n)
        if v is None:
            continue
        if k == "g":
            out["gust_kmh"] = round(v * 1.609)
        elif k == "t":
            out["temp_c"] = round((v - 32) / 1.8, 1)
        elif k == "r":
            out["rain_mm"] = round(v * 0.254, 1)
        elif k == "p":
            out["rain24_mm"] = round(v * 0.254, 1)
        elif k == "h":
            out["hum"] = v or 100
        elif k == "b":
            out["press"] = round(v / 10, 1)
    return (out or None), s[i:]


_MSG = {7: "Off duty", 6: "En route", 5: "In service", 4: "Returning", 3: "Committed", 2: "Special", 1: "Priority", 0: "EMERGENCY"}


def _mic_e(dst, s):
    """The short form handhelds and mobiles use: half of the position is hidden in the destination address."""
    d = dst.split("-")[0]
    if len(d) != 6 or len(s) < 9:
        return None
    dig, bits, blank = [], 0, 0
    for k, c in enumerate(d):
        if "0" <= c <= "9":
            dig.append(int(c))
        elif "A" <= c <= "J":
            dig.append(ord(c) - 65)
        elif "P" <= c <= "Y":
            dig.append(ord(c) - 80)
        elif c in "KLZ":
            dig.append((3 if k == 2 else 5) if not blank else 0)
            blank += 1
        else:
            return None
        if k < 3:
            bits = bits * 2 + (0 if c <= "9" or c == "L" else 1)
    la = dig[0] * 10 + dig[1] + (dig[2] * 10 + dig[3] + (dig[4] * 10 + dig[5]) / 100) / 60
    a = [ord(c) - 28 for c in s[1:7]]
    lo = a[0] + (100 if d[4] >= "P" else 0)
    lo -= 80 if 180 <= lo <= 189 else 190 if 190 <= lo <= 199 else 0
    mi = a[1] - 60 if a[1] >= 60 else a[1]
    lo += (mi + a[2] / 100) / 60
    if not (0 <= la <= 90 and 0 <= lo <= 180 and 0 <= mi < 60 and 0 <= a[2] <= 99):
        return None
    sp, cse = a[3] * 10 + a[4] // 10, (a[4] % 10) * 100 + a[5]
    sp -= 800 if sp >= 800 else 0
    cse -= 400 if cse >= 400 else 0
    out = {"lat": la if d[3] >= "P" else -la, "lon": -lo if d[5] >= "P" else lo, "symbol": s[8] + s[7], "status": _MSG[bits], "mic_e": True}
    if blank:
        out["vague"] = blank
    if 0 <= sp < 670 and 0 <= cse <= 360:
        out["kmh"], out["cse"] = round(sp * 1.852, 1), cse % 360
    rest = s[9:]
    if rest[:1] in ("`", "'", ">", "]") or rest[:1] == " ":
        rest = rest[1:]                                     # which make of radio it is
    m = re.match(r"^(.{0,2}?)([\x21-\x7b]{3})\}", rest, re.S)
    if m:
        out["alt_m"] = _b91(m[2]) - 10000
        rest = rest[m.end():]
    rest = re.sub(r"(_[ \"#$%&'()*+0-9:;<=>?@A-Z^\-]|=|\^|~|\|.|\\.)$", "", rest.rstrip())
    c = _clean(rest)
    if c:
        out["comment"] = c
    return out


def _clean(s):
    try:
        s = s.encode("latin-1").decode("utf-8")
    except (UnicodeDecodeError, UnicodeEncodeError):
        pass
    s = re.sub(r"\|[\x21-\x7b]{4,14}\|", "", s)             # numbers for a chart, packed into the text
    return "".join(c for c in s if c.isprintable()).strip()[:200]


def parse(f, depth=0):
    """A UI frame -> what it says.  Always has "kind": position, object, item, message, bulletin, status, weather, telemetry, query, text."""
    s = f["info"].decode("latin-1")
    out = {"src": f["src"], "dst": f["dst"], "path": f["path"], "kind": "text"}
    if not s:
        return dict(out, text="")
    t = s[0]
    if t in "!=/@":
        body = s[8:] if t in "/@" else s[1:]
        p = _position(body)
        if p:
            return dict(out, kind="position", **_extras(*p))
        if t == "!" and s[1:2] == "!":                      # an old weather station
            return dict(out, kind="weather", text=_clean(s))
    if t in "`'\x1c\x1d":
        p = _mic_e(f["dst"], s)
        if p:
            return dict(out, kind="position", **p)
    if t == ";" and len(s) > 18 and s[10] in "*_":
        name = _clean(s[1:10])
        p = _position(s[18:])
        if name and p:
            return dict(out, kind="object", name=name, gone=s[10] == "_", **_extras(*p))
    if t == ")":
        m = re.match(r"^\)([^!_]{3,9})([!_])", s, re.S)
        p = _position(s[m.end():]) if m else None
        if p and _clean(m[1]):
            return dict(out, kind="item", name=_clean(m[1]), gone=m[2] == "_", **_extras(*p))
    if t == ":" and len(s) > 10 and s[10] == ":":
        to, body = s[1:10].strip(), s[11:]
        if re.match(r"^(PARM|UNIT|EQNS|BITS)\.", body):
            return dict(out, kind="telemetry", text=_clean(body))
        m = re.match(r"^(ack|rej)([A-Za-z0-9]{1,5})", body)
        if m:
            return dict(out, kind="ack", to=to, text=("received " if m[1] == "ack" else "refused ") + m[2])
        m = re.search(r"\{([A-Za-z0-9]{1,5}(?:\}[A-Za-z0-9]{0,2})?)\s*$", body)
        text = _clean(body[:m.start()] if m else body)
        return dict(out, kind="bulletin" if to.startswith(("BLN", "NWS")) else "message", to=to, text=text, num=m[1] if m else "")
    if t == ">":
        return dict(out, kind="status", text=_clean(re.sub(r"^\d{6}z", "", s[1:])))
    if t == "_":
        wx, rest = weather(s[9:])
        if wx:
            return dict(out, kind="weather", wx=wx, comment=_clean(rest))
    if t == "T":
        return dict(out, kind="telemetry", text=_clean(s))
    if t == "}" and depth == 0:                             # passed on from somewhere else, often the internet
        q = from_text(s[1:].strip("\r\n"))
        if q:
            return dict(parse(q, 1), relayed_by=f["src"])
    if t == "$":
        m = re.match(r"^\$G.RMC,[\d.]*,A,(\d{2})([\d.]+),([NS]),(\d{3})([\d.]+),([EW]),([\d.]*),([\d.]*)", s)
        if m:
            la, lo = int(m[1]) + float(m[2]) / 60, int(m[4]) + float(m[5]) / 60
            q = {"lat": -la if m[3] == "S" else la, "lon": -lo if m[6] == "W" else lo, "symbol": "/>"}
            if m[7] and m[8]:
                q["kmh"], q["cse"] = round(float(m[7]) * 1.852, 1), round(float(m[8])) % 360
            return dict(out, kind="position", **q)
    if t == "?":
        return dict(out, kind="query", text=_clean(s))
    i = s.find("!", 0, 40)                                  # some old digipeaters put words before the position
    p = _position(s[i + 1:]) if i > 0 else None
    if p:
        return dict(out, kind="position", **_extras(*p))
    return dict(out, text=_clean(s))


def describe(p):
    """One plain line about a packet, for the list."""
    k, bits = p["kind"], []
    if k in ("position", "object", "item"):
        bits.append({"object": "Object ", "item": "Item "}.get(k, "") + (p.get("name", "") + (" removed" if p.get("gone") else "") if k != "position" else symbol_name(p.get("symbol")) or "Position"))
        if p.get("kmh"):
            bits.append(f"{p['kmh']:.0f} km/h")
        if p.get("alt_m") is not None:
            bits.append(f"{p['alt_m']} m up")
    elif k in ("message", "bulletin", "ack"):
        bits.append(f"To {p.get('to', '')}: {p.get('text', '')}")
    if p.get("wx"):
        w = p["wx"]
        bits += [x for x in (f"{w['temp_c']:g} °C" if "temp_c" in w else "", f"wind {w['wind_kmh']} km/h" if "wind_kmh" in w else "",
                             f"{w['press']:g} hPa" if "press" in w else "", f"{w['hum']}%" if "hum" in w else "") if x]
    if p.get("status") and p["status"] != "Off duty":
        bits.append(p["status"])
    if k not in ("message", "bulletin", "ack") and (p.get("comment") or p.get("text")):
        bits.append(p.get("comment") or p.get("text"))
    return " · ".join(b for b in bits if b) or k.capitalize()


# --------------------------------------------------------------------------------------------------- multimon-ng's lines
class MultimonLines:
    """multimon-ng writes a packet as two lines: "AFSK1200: fm M7ABC-7 to APRS-0 via WIDE1-1,WIDE2-1 UI pid=F0", then the text."""
    HEAD = re.compile(r"AFSK1200: fm ([A-Z0-9]+)-(\d+) to ([A-Z0-9]+)-(\d+)(?: via ((?:[A-Z0-9]+-\d+\*?,?)+))?\s+UI\S*\s+pid=F0", re.I)

    def __init__(self, on_frame):
        self.on_frame, self.head = on_frame, None

    def line(self, text):
        m = self.HEAD.search(text)
        if m:
            def c(call, ssid):
                return call if ssid == "0" else f"{call}-{ssid}"
            path = [c(*x.rstrip("*").split("-")) + ("*" if x.endswith("*") else "") for x in (m[5] or "").split(",") if x]
            self.head = {"src": c(m[1], m[2]), "dst": c(m[3], m[4]), "path": path}
            return
        if self.head:
            h, self.head = self.head, None
            info = re.sub(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(\.\d+)?: ", "", text)
            if info[:1] in "`'" and "." in info[1:9]:       # it prints a dot for bytes it cannot show: half of the position is lost
                info = ">(position not readable through multimon-ng)"
            self.on_frame(dict(h, info=info.encode("latin-1", "replace")))


# --------------------------------------------------------------------------------------------------- the table
class AprsTable:
    """Every station heard in the last day, the newest packets, and the messages.  Kept over a restart; every packet also goes into a daily CSV."""
    PACKETS, MESSAGES, TRAIL = 300, 200, 120

    def __init__(self, folder, emit=None, pos_fn=None, call_fn=None):
        self.folder = os.path.join(folder, "aprs")
        self.emit = emit or (lambda *a: None)
        self.pos_fn, self.call_fn = pos_fn or (lambda: None), call_fn or (lambda: "")
        self.lock = threading.RLock()
        self.st, self.packets, self.messages = {}, deque(maxlen=self.PACKETS), deque(maxlen=self.MESSAGES)
        self.n = self.n_today = 0
        self.day = ""
        self._seen = {}                                     # the same packet again from another repeater, or from the second receiver
        self._saved = 0.0
        self._load()

    # -- files
    def _load(self):
        try:
            with open(os.path.join(self.folder, "stations.json"), encoding="utf-8") as f:
                d = json.load(f)
            now = time.time()
            self.st = {k: v for k, v in d.get("stations", {}).items() if now - v.get("last", 0) < KEEP_S}
            self.packets.extend(p for p in d.get("packets", []) if now - p.get("t", 0) < KEEP_S)
            self.messages.extend(d.get("messages", []))
        except FileNotFoundError:
            pass
        except Exception:                                   # noqa: BLE001 - a damaged file must not stop AndySDR
            log.exception("aprs: reading the saved stations")

    def save(self, force=False):
        now = time.time()
        if not force and now - self._saved < 60:
            return
        self._saved = now
        try:
            os.makedirs(self.folder, exist_ok=True)
            p = os.path.join(self.folder, "stations.json")
            with self.lock:
                d = json.dumps({"stations": self.st, "packets": list(self.packets), "messages": list(self.messages)}, ensure_ascii=False)
            with open(p + ".tmp", "w", encoding="utf-8") as f:
                f.write(d)
            os.replace(p + ".tmp", p)
        except Exception:                                   # noqa: BLE001
            swallowed(log, "aprs:save")

    def _csv(self, row):
        try:
            os.makedirs(self.folder, exist_ok=True)
            p = os.path.join(self.folder, time.strftime("aprs_%Y-%m-%d.csv", time.localtime(row["t"])))
            new = not os.path.exists(p)
            with open(p, "a", newline="", encoding="utf-8-sig" if new else "utf-8") as f:
                w = csv.writer(f)
                if new:
                    w.writerow(["time", "from", "to", "path", "kind", "what", "lat", "lon", "heard_on", "raw"])
                w.writerow([time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(row["t"])), row["src"], row["dst"], ",".join(row["path"]), row["kind"],
                            row["text"], row.get("lat"), row.get("lon"), row["rx"], row["raw"]])
        except Exception:                                   # noqa: BLE001
            swallowed(log, "aprs:csv")

    # -- packets
    def add(self, frame, rx="", t=None):
        """A UI frame from any receiver.  Returns the parsed packet, or None when it is a repeat."""
        t = t or time.time()
        p = parse(frame)
        key = (frame["src"], frame["dst"], frame["info"].rstrip(b"\r\n "))
        with self.lock:
            for k in [k for k, v in self._seen.items() if t - v[0] > 30]:
                del self._seen[k]
            again = self._seen.get(key)
            self._seen[key] = (t, rx)
            used = [c.rstrip("*") for c in frame["path"] if c.endswith("*") and not re.match(r"^(WIDE|TRACE|RELAY)\d?", c)]
            if again:                                       # already in the list: only count it
                s = self.st.get(p.get("name") or p["src"])
                if s:
                    s["n"] += 1
                    s["last"] = t
                    if not used and rx != "internet":
                        s["direct"] = True
                self._send()
                return None
            day = time.strftime("%Y-%m-%d", time.localtime(t))
            if day != self.day:
                self.day, self.n_today = day, 0
            self.n += 1
            self.n_today += 1
            row = {"t": t, "src": p["src"], "dst": p["dst"], "path": p["path"], "kind": p["kind"], "text": describe(p), "rx": rx,
                   "raw": "".join(c if c.isprintable() else "." for c in frame["info"].decode("latin-1"))[:300]}
            if p.get("lat") is not None:
                row["lat"], row["lon"] = round(p["lat"], 5), round(p["lon"], 5)
            self.packets.append(row)
            self._station(p, t, rx, used)
            if p["kind"] in ("message", "bulletin"):
                self.messages.append({"t": t, "src": p["src"], "to": p["to"], "text": p["text"], "kind": p["kind"], "rx": rx, "mine": self.mine(p["to"])})
        self._csv(row)
        self._send()
        self.save()
        return p

    def mine(self, call):
        me = str(self.call_fn() or "").upper().split("-")[0]
        return bool(me) and str(call or "").upper().split("-")[0] == me

    def _station(self, p, t, rx, used):
        thing = p["kind"] in ("object", "item")
        key = p["name"] if thing else p["src"]
        if thing and p.get("gone"):
            self.st.pop(key, None)
            return
        s = self.st.setdefault(key, {"call": key, "kind": "object" if thing else "station", "first": t, "n": 0, "trail": []})
        s["n"] += 1
        s["last"], s["rx"], s["mine"] = t, rx, self.mine(key)
        s["via"] = used[-1] if used else ""
        if thing:
            s["by"] = p["src"]
        if p.get("relayed_by"):
            s["via"] = p["relayed_by"] + " (relayed)"
        elif not used:
            s["direct"] = True
        if p.get("lat") is not None:
            la, lo = round(p["lat"], 5), round(p["lon"], 5)
            if s.get("lat") is not None and (abs(la - s["lat"]) > 0.0002 or abs(lo - s["lon"]) > 0.0003):
                s["trail"] = (s["trail"] + [[s["lat"], s["lon"], int(s.get("t_pos", t))]])[-self.TRAIL:]
            s.update(lat=la, lon=lo, t_pos=t, symbol=p.get("symbol", ""), sname=symbol_name(p.get("symbol", "")), group=symbol_group(p.get("symbol", "")),
                     vague=p.get("vague", 0), kmh=p.get("kmh"), cse=p.get("cse"), alt_m=p.get("alt_m", s.get("alt_m")))
        for k in ("comment", "wx"):
            if p.get(k):
                s[k] = p[k]
        if p["kind"] == "status" or p.get("status"):
            s["status"] = p.get("status") or p.get("text", "")

    def _send(self):
        self.emit("aprs", self.snapshot())

    def snapshot(self, now=None):
        now = now or time.time()
        try:
            me = self.pos_fn()
        except Exception:                                   # noqa: BLE001
            me = None
        out = []
        with self.lock:
            for k in [k for k, v in self.st.items() if now - v["last"] > KEEP_S]:
                del self.st[k]
            for s in self.st.values():
                r = dict(s, age=round(now - s["last"]))
                if me and s.get("lat") is not None:
                    d, b = distance_nm(me[0], me[1], s["lat"], s["lon"])
                    r["km"], r["brg"] = round(d * 1.852, 1), b
                out.append(r)
            out.sort(key=lambda r: r["age"])
            return {"stations": out[:600], "packets": list(self.packets)[-120:], "messages": list(self.messages)[-80:], "today": self.n_today,
                    "with_pos": sum(1 for r in out if r.get("lat") is not None), "call": str(self.call_fn() or "").upper()}

    def clear(self):
        with self.lock:
            self.st.clear()
            self.packets.clear()
            self.messages.clear()
        self.save(True)
        self._send()
