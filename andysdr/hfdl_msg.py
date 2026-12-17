"""HFDL message layers: PDU bytes from the radio part -> MPDU / SPDU -> LPDUs -> HFNPDUs -> ACARS text.

Ported from the open-source dumphfdl by Tomasz Lemiech (GPL-3.0): the field positions, type numbers and the
aircraft-id cache come from its mpdu.c, spdu.c, lpdu.c, hfnpdu.c and util.c.  Everything it can not read yet (ADS-C
reports, reassembly of multi block ACARS, the system table body) is still shown as a labelled raw message.
"""
import time

from . import hfdl as H
from .acars import crc16 as acars_crc16, label_name, parse_block
from .hfdl_systable import STATIONS

LPDU_TYPES = {0x0D: "Unnumbered data", 0x1D: "Unnumbered ack'ed data", 0x2F: "Logon denied", 0x3F: "Logoff request",
              0x5F: "Logon resume confirm", 0x4F: "Logon resume", 0x8F: "Logon request (normal)",
              0x9F: "Logon confirm", 0xBF: "Logon request (DLS)"}
LOGOFF_REASONS = {1: "Not within slot boundaries", 2: "Downlink set in uplink slot", 3: "RLS protocol error",
                  4: "Invalid aircraft ID", 5: "Ground station does not support RLS", 6: "Other"}
LOGON_DENIED_REASONS = {1: "Aircraft ID not available", 2: "Ground station does not support RLS"}
HFNPDU_TYPES = {0xD0: "System table (partial)", 0xD1: "Performance data", 0xD2: "System table request",
                0xD5: "Frequency data", 0xDE: "Delayed echo", 0xFF: "Enveloped data"}
CHANGE_NOTES = ["None", "Channel down", "Upcoming frequency change", "Ground station down"]
FREQ_CHANGE = ["First freq. search in this flight leg", "Too many NACKs", "SPDUs no longer received", "HFDL disabled",
               "GS frequency change", "GS down / channel down", "Poor uplink channel quality", "No change"]
AC_TTL = 7200.0


def gs_name(gid):
    s = STATIONS.get(gid)
    return s[0] if s else str(gid)


def gs_freqs(gid, mask):
    """Frequencies (kHz) a 'frequencies in use' bit mask refers to."""
    fl = STATIONS.get(gid, (0, 0, 0, []))[3] if gid in STATIONS else []
    out = []
    for i in range(32):
        if (mask >> i) & 1:
            out.append(str(fl[i]) if i < len(fl) else "#%d" % i)
    return out


def icao_hex(b):
    """Three octets as sent (bit reversed) -> 24 bit ICAO address."""
    r = H.reverse_bits(bytes(b[:3]))
    return (r[0] << 16) | (r[1] << 8) | r[2]


def coordinate(c):
    c &= 0xFFFFF
    if c & 0x80000:
        c -= 0x100000
    return c * 180.0 / 0x7FFFF


def utc_time(v):
    return "%02d:%02d:%02d" % (v // 3600, v % 3600 // 60, v % 60)


def le16(b, i):
    return b[i] | (b[i + 1] << 8)


def _text(b):
    return "".join(chr(c) if 32 <= c < 127 else "." for c in b)


class Hfdl:
    """Keeps what has to be remembered between PDUs (which aircraft id is which ICAO address)."""

    def __init__(self):
        self.ac = {}                                    # (freq, id) -> (icao, time)
        self.stats = {"mpdu": 0, "spdu": 0, "lpdu": 0, "bad": 0, "acars": 0}

    # ----------------------------------------------------------------------------------------- aircraft ids
    def ac_name(self, freq, aid):
        e = self.ac.get((freq, aid))
        if e and time.time() - e[1] < AC_TTL:
            return "%d (%06X)" % (aid, e[0])
        return "AC %d" % aid if aid != 255 else "all aircraft"

    def _ac_set(self, freq, aid, icao):
        for k in [k for k, v in self.ac.items() if v[0] == icao]:
            del self.ac[k]
        self.ac[(freq, aid)] = (icao, time.time())

    def _ac_del(self, icao):
        for k in [k for k, v in self.ac.items() if v[0] == icao]:
            del self.ac[k]

    # ----------------------------------------------------------------------------------------------- PDUs
    def decode(self, pdu, freq=0, now=None):
        """pdu: bytes out of the radio part.  freq: channel frequency in kHz (for aircraft id lookups).
        Returns a list of message dicts (empty when the FCS is wrong)."""
        now = time.time() if now is None else now
        pdu = bytes(pdu)
        if not pdu:
            return []
        if pdu[0] & 1:
            return self._mpdu(pdu, freq, now)
        return self._spdu(pdu, freq, now)

    def _msg(self, now, freq, **kw):
        m = {"ts": now, "freq": freq, "dir": "", "src": "", "dst": "", "type": "", "lines": [], "acars": None,
             "pos": None, "flight": ""}
        m.update(kw)
        return m

    def _spdu(self, b, freq, now):
        if len(b) < 66 or not H.fcs_ok(b, 64):
            return []
        self.stats["spdu"] += 1
        src = b[1] & 0x7F
        ver, rls, iso, cn = (b[0] >> 2) & 3, bool(b[0] & 2), bool(b[0] & 0x20), (b[0] & 0xC0) >> 6
        gs = [(src, bool(b[1] & 0x80), b[54] >> 4 | b[55] << 4 | b[56] << 12),
              (b[57] & 0x7F, bool(b[57] & 0x80), b[58] | b[59] << 8 | (b[60] & 0xF) << 16),
              (b[60] >> 4 | (b[61] & 7) << 4, bool(b[61] & 8), b[61] >> 4 | b[62] << 4 | b[63] << 12)]
        lines = ["Squitter v%d  RLS %s  ISO8208 %s" % (ver, "yes" if rls else "no", "yes" if iso else "no"),
                 "Change note: %s" % CHANGE_NOTES[cn],
                 "TDMA frame %d offset %d  min priority %d  system table v%d" % (
                     b[2] | (b[3] & 0xF) << 8, b[3] >> 4, b[52] & 0xF, b[53] | (b[54] & 0xF) << 8)]
        for gid, utc, mask in gs:
            lines.append("%s%s: %s kHz" % (gs_name(gid), " (UTC sync)" if utc else "", ", ".join(gs_freqs(gid, mask)) or "-"))
        return [self._msg(now, freq, dir="up", src=gs_name(src), dst="all", type="Squitter (SPDU)", lines=lines,
                          gs=src)]

    def _mpdu(self, b, freq, now):
        hl = H.mpdu_header_len(b)
        if hl is None or len(b) < hl + 2 or not H.fcs_ok(b, hl):
            return []
        self.stats["mpdu"] += 1
        data = hl + 2
        out = []
        if b[0] & 0x02:                                 # downlink
            n = (b[0] >> 2) & 0xF
            src, dst = self.ac_name(freq, b[2]), gs_name(b[1] & 0x7F)
            sizes = [b[6 + i] + 1 for i in range(n)]
            for ln in sizes:
                if data + ln > len(b):
                    break
                out += self._lpdu(b[data:data + ln], "down", src, dst, freq, now)
                data += ln
            if not out and not n:
                out.append(self._msg(now, freq, dir="down", src=src, dst=dst, type="MPDU (no data)"))
        else:
            na = ((b[0] & 0x70) >> 4) + 1
            src = gs_name(b[1] & 0x7F)
            p = 2
            for _ in range(na):
                aid = b[p]
                n = b[p + 1] >> 4
                sizes = [b[p + 2 + i] + 1 for i in range(n)]
                p += 2 + n
                dst = self.ac_name(freq, aid)
                for ln in sizes:
                    if data + ln > len(b):
                        break
                    out += self._lpdu(b[data:data + ln], "up", src, dst, freq, now)
                    data += ln
                if not n:
                    out.append(self._msg(now, freq, dir="up", src=src, dst=dst, type="MPDU (no data)"))
        return out

    # ---------------------------------------------------------------------------------------------- LPDU
    def _lpdu(self, b, direction, src, dst, freq, now):
        self.stats["lpdu"] += 1
        if len(b) < 3 or not H.fcs_ok(b, len(b) - 2):
            self.stats["bad"] += 1
            return []
        body = b[:-2]
        t = body[0]
        m = self._msg(now, freq, dir=direction, src=src, dst=dst, type=LPDU_TYPES.get(t, "LPDU 0x%02X" % t))
        used = len(body)
        if t in (0x0D, 0x1D):
            used = 1
        elif t in (0x2F, 0x3F) and len(body) >= 5:
            used = 5
            icao, rc = icao_hex(body[1:4]), body[4]
            self._ac_del(icao)
            reason = (LOGON_DENIED_REASONS if t == 0x2F else LOGOFF_REASONS).get(rc, "code %d" % rc)
            m["lines"].append("ICAO %06X  %s" % (icao, reason))
        elif t in (0x9F, 0x5F) and len(body) >= 8:
            used = 8
            icao, aid = icao_hex(body[1:4]), body[4]
            self._ac_set(freq, aid, icao)
            m["lines"].append("ICAO %06X is now aircraft %d" % (icao, aid))
        elif t in (0x4F, 0x8F, 0xBF) and len(body) >= 4:
            used = 4
            m["lines"].append("ICAO %06X" % icao_hex(body[1:4]))
        elif t not in LPDU_TYPES:
            m["lines"].append("raw: " + body.hex())
        out = [m]
        if used < len(body):
            out += self._hfnpdu(body[used:], direction, m, freq, now)
        return out

    # -------------------------------------------------------------------------------------------- HFNPDU
    def _hfnpdu(self, b, direction, parent, freq, now):
        if b[0] != 0xFF or len(b) < 2:
            parent["lines"].append("data: " + b.hex())
            return []
        t = b[1]
        parent["type"] += " / " + HFNPDU_TYPES.get(t, "HFNPDU 0x%02X" % t)
        L = parent["lines"]
        if t == 0xD1 and len(b) >= 47:
            fid = _text(b[2:8]).strip(".")
            lat = coordinate(b[8] | b[9] << 8 | (b[10] & 0xF) << 16)
            lon = coordinate((b[10] & 0xF0) >> 4 | b[11] << 4 | b[12] << 12)
            gid = b[17] & 0x7F
            fr = gs_freqs(gid, 1 << b[18])
            parent["pos"] = (lat, lon)
            parent["flight"] = fid
            L.append("Flight %s  %.4f, %.4f  %s UTC" % (fid, lat, lon, utc_time(2 * le16(b, 13))))
            L.append("Leg %d  GS %s  freq %s kHz  searches this leg %d  HFDL disabled %d s" % (
                b[16], gs_name(gid), ", ".join(fr), le16(b, 21), le16(b, 25)))
            L.append("MPDUs rx 300/600/1200/1800 bps: %d/%d/%d/%d  errors %d/%d/%d/%d" % (
                b[30], b[29], b[28], b[27], b[34], b[33], b[32], b[31]))
            fc = b[46] & 0xF
            L.append("Last frequency change: %s" % (FREQ_CHANGE[fc] if fc < len(FREQ_CHANGE) else fc))
        elif t == 0xD5 and len(b) >= 15:
            fid = _text(b[2:8]).strip(".")
            lat = coordinate(b[8] | b[9] << 8 | (b[10] & 0xF) << 16)
            lon = coordinate((b[10] & 0xF0) >> 4 | b[11] << 4 | b[12] << 12)
            parent["pos"] = (lat, lon)
            parent["flight"] = fid
            L.append("Flight %s  %.4f, %.4f  %s UTC" % (fid, lat, lon, utc_time(2 * le16(b, 13))))
            for p in range(15, min(len(b) - 5, 15 + 6 * 6), 6):
                gid = b[p] & 0x7F
                prop = b[p + 1] | b[p + 2] << 8 | (b[p + 3] & 0xF) << 16
                tuned = (b[p + 3] & 0xF0) >> 4 | b[p + 4] << 4 | b[p + 5] << 12
                L.append("%s: propagating %s kHz, tuned %s kHz" % (
                    gs_name(gid), ", ".join(gs_freqs(gid, prop)) or "-", ", ".join(gs_freqs(gid, tuned)) or "-"))
        elif t == 0xD2 and len(b) >= 4:
            L.append("Request data 0x%04X" % le16(b, 2))
        elif t == 0xD0 and len(b) >= 5:
            L.append("System table version %d, part %d of %d" % (b[3] >> 4 | b[4] << 4, (b[2] & 0xF) + 1, (b[2] >> 4) + 1))
        elif t == 0xFF:
            return self._acars(b[2:], direction, parent)
        return []

    def _acars(self, b, direction, parent):
        if not b or b[0] != 1:
            parent["lines"].append("data: " + b.hex())
            return []
        a = b[1:]
        if len(a) >= 16 and a[-1] == 0x7F and acars_crc16(a[:-1], 0) == 0:
            raw = a[:-3]
            bcs = True
        else:
            raw = a[:-1] if a and a[-1] == 0x7F else a
            bcs = False
        m = parse_block(raw) if len(raw) >= 13 else None
        if not m:
            parent["lines"].append("ACARS (unreadable): " + a.hex())
            return []
        m["bcs"] = bcs
        parent["acars"] = m
        parent["flight"] = parent["flight"] or m["flight"]
        self.stats["acars"] += 1
        nm = label_name(m["label"])
        parent["lines"].append("ACARS %s  reg %s  label %s%s  block %s%s" % (
            "downlink" if m["down"] else "uplink", m["reg"], m["label"], " (%s)" % nm if nm else "", m["bid"],
            "  (more blocks follow)" if m["more"] else ""))
        if m["flight"]:
            parent["lines"].append("flight %s  msg %s" % (m["flight"], m["msgno"]))
        if m["text"]:
            parent["lines"].append(m["text"])
        return []


def summary(m):
    """One line for a message list."""
    s = "%s \u2192 %s  %s" % (m["src"], m["dst"], m["type"])
    if m.get("acars") and m["acars"].get("text"):
        s += "  |  " + " ".join(m["acars"]["text"].split())[:120]
    elif m["lines"]:
        s += "  |  " + m["lines"][0][:120]
    return s
