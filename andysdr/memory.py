"""Memory channels (10 banks x 100 channels, like a PRO-2045) and RadioReference CSV import."""
import csv
import io
import json
import time
import os
import re
import threading

from .config import data_dir

BANKS = 10
CHANNELS_PER_BANK = 100

# RadioReference mode text -> (AndySDR mode, decoder id)
RR_MODES = {
    "FM": ("FM", ""), "FMN": ("NFM", ""), "NFM": ("NFM", ""), "AM": ("AM", ""),
    "WFM": ("WFM", ""), "USB": ("USB", ""), "LSB": ("LSB", ""), "CW": ("CW", ""),
    "DMR": ("DIG", "dsd"), "DMRN": ("DIG", "dsd"), "TRBO": ("DIG", "dsd"),
    "P25": ("DIG", "dsd"), "APCO25": ("DIG", "dsd"), "P25P2": ("DIG", "dsd"),
    "NXDN": ("DIG", "dsd"), "NXDN48": ("DIG", "dsd"), "NXDN96": ("DIG", "dsd"),
    "DPMR": ("DIG", "dsd"), "DSTAR": ("DIG", "dsd"), "D-STAR": ("DIG", "dsd"),
    "YSF": ("DIG", "dsd"), "C4FM": ("DIG", "dsd"), "M17": ("DIG", "dsd"),
    "TETRA": ("DIG25", "tetra"), "TETRAPOL": ("DIG", "tetrapol"), "POCSAG": ("DIG", "pager"), "FLEX": ("DIG", "pager"),
    "PAGER": ("DIG", "pager"), "DATA": ("DIG", ""), "TELEMETRY": ("DIG", ""),
    "FMN/DMR": ("DIG", "dsd"), "FM/DMR": ("DIG", "dsd"), "WEFAX": ("USB", "wefax"),
    "FAX": ("USB", "wefax"),
}


def _norm(h):
    return re.sub(r"[^a-z0-9]", "", (h or "").lower())


def _find_col(headers, *names, contains=None):
    nh = [_norm(h) for h in headers]
    for name in names:
        n = _norm(name)
        if n in nh:
            return nh.index(n)
    if contains:
        for i, h in enumerate(nh):
            if any(c in h for c in contains):
                return i
    return None


def parse_frequency(text):
    """'145.5000' (MHz), '145500000', '145.500 MHz', '446.00625' -> Hz. Returns None if not a freq."""
    if text is None:
        return None
    t = str(text).strip().upper().replace(",", "")
    m = re.search(r"(\d+(?:\.\d+)?)\s*(GHZ|MHZ|KHZ|HZ)?", t)
    if not m:
        return None
    v = float(m.group(1))
    unit = m.group(2)
    if unit == "GHZ":
        v *= 1e9
    elif unit == "MHZ":
        v *= 1e6
    elif unit == "KHZ":
        v *= 1e3
    elif unit == "HZ":
        pass
    else:
        # bare number: guess
        if v < 30000:          # looks like MHz (RadioReference lists MHz)
            v *= 1e6
        elif v < 3e7 and "." not in m.group(1):   # kHz
            v *= 1e3
    if v < 9e3 or v > 7e9:
        return None
    return int(round(v))


def map_mode(text):
    t = (text or "").strip().upper().replace(" ", "")
    if t in RR_MODES:
        return RR_MODES[t]
    for k, v in RR_MODES.items():
        if k in t:
            return v
    return ("NFM", "")


def parse_radioreference_csv(raw_text):
    """Parse a RadioReference (UK or any country) export / copied table.

    Works with the standard RR CSV columns (Frequency Output / Frequency / Alpha Tag /
    Description / Mode / Tag / PL Tone / Tone) and with tab-separated tables copied straight
    from the radioreference.com web pages. Trunked talkgroup exports (Decimal/Alpha Tag)
    are returned separately as talkgroups.
    """
    text = raw_text.lstrip("﻿")
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",\t;|")
    except csv.Error:
        dialect = csv.excel_tab if sample.count("\t") > sample.count(",") else csv.excel
    rows = list(csv.reader(io.StringIO(text), dialect))
    rows = [r for r in rows if any(c.strip() for c in r)]
    if not rows:
        return {"channels": [], "talkgroups": [], "skipped": 0, "duplicates": 0}

    # find header row (first row containing a "freq" or "decimal" column)
    hdr_i = 0
    for i, r in enumerate(rows[:10]):
        joined = " ".join(_norm(c) for c in r)
        if "freq" in joined or "decimal" in joined:
            hdr_i = i
            break
    headers = rows[hdr_i]
    body = rows[hdr_i + 1:]

    c_freq = _find_col(headers, "Frequency Output", "Frequency", "Freq", "Output", contains=("freq",))
    c_dec = _find_col(headers, "Decimal", "DEC", "TGID")
    c_alpha = _find_col(headers, "Alpha Tag", "AlphaTag", "Alpha", "Name", "Callsign", "Licensee", "User")
    c_desc = _find_col(headers, "Description", "Desc", "Agency", "Agency/Category", "Place", "Location",
                       contains=("desc",))
    c_mode = _find_col(headers, "Mode", "Type", "Modulation", contains=("mode",))
    c_tag = _find_col(headers, "Tag", "Service Tag", "Category", "Group")
    c_tone = _find_col(headers, "PL Tone", "Tone", "CTCSS", "CTCSS/DCS", "CC/RAN/NAC", "CC", "Color Code", "NAC", "RAN",
                       contains=("tone",))

    c_dist = _find_col(headers, "Distance", "Dist")
    c_bear = _find_col(headers, "Bearing")

    def cell(r, c):
        return r[c].strip() if c is not None and c < len(r) else ""

    def num(t):
        try:
            return float(t)
        except (TypeError, ValueError):
            return None

    channels, talkgroups, skipped = [], [], 0
    if c_freq is None and c_dec is not None:
        for r in body:
            dec = cell(r, c_dec)
            if not dec.isdigit():
                skipped += 1
                continue
            talkgroups.append({"tgid": int(dec), "name": cell(r, c_alpha) or cell(r, c_desc),
                               "description": cell(r, c_desc), "mode": cell(r, c_mode),
                               "tag": cell(r, c_tag)})
        return {"channels": [], "talkgroups": talkgroups, "skipped": skipped, "duplicates": 0}

    for r in body:
        f = parse_frequency(cell(r, c_freq if c_freq is not None else 0))
        if not f:
            skipped += 1
            continue
        mode, decoder = map_mode(cell(r, c_mode))
        name = cell(r, c_alpha) or cell(r, c_desc)[:24]
        channels.append({
            "freq": f, "mode": mode, "decoder": decoder,
            "name": name[:32], "description": cell(r, c_desc)[:120],
            "tag": cell(r, c_tag), "tone": cell(r, c_tone),
            "rr_mode": cell(r, c_mode),
        })
        d = num(cell(r, c_dist))
        if d is not None:                                # miles from the postcode searched (Radio Reference UK)
            channels[-1]["dist"] = d
            b = num(cell(r, c_bear))
            if b is not None:
                channels[-1]["bearing"] = int(b)
    # one entry per frequency: the nearest station wins, then sort nearest first (when distances are given)
    best = {}
    for ch in channels:
        k = round(ch["freq"] / 10.0)
        if k not in best or ch.get("dist", 1e9) < best[k].get("dist", 1e9):
            best[k] = ch
    dupes = len(channels) - len(best)
    channels = list(best.values())
    if any("dist" in ch for ch in channels):
        channels.sort(key=lambda ch: ch.get("dist", 1e9))
    return {"channels": channels, "talkgroups": talkgroups, "skipped": skipped, "duplicates": dupes}


class MemoryBank:
    def __init__(self):
        self.path = os.path.join(data_dir(), "memory.json")
        self.lock = threading.Lock()
        self.data = {"banks": {str(b): {"name": f"BANK {b}", "enabled": True, "channels": {}}
                               for b in range(BANKS)},
                     "talkgroups": []}
        if os.path.exists(self.path):
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                self.data.update(loaded)
            except Exception:
                pass
        if not os.path.exists(self.path):
            self._seed()
        self._fix_known_offsets()
        self.save()

    def _seed(self):
        demo = [
            (145500000, "NFM", "2m Calling", "Amateur"),
            (145550000, "NFM", "2m Simplex S22", "Amateur"),
            (446006250, "NFM", "PMR446 Ch1", "PMR"),
            (446093750, "NFM", "PMR446 Ch8", "PMR"),
            (156800000, "NFM", "Marine Ch16", "Marine"),
            (121500000, "AM", "Air Distress", "Aviation"),
            (118700000, "AM", "Airband sample", "Aviation"),
            (98500000, "WFM", "FM broadcast", "Broadcast"),
            (153350000, "DIG", "Pager sample", "Paging"),
            (8038100, "USB", "WEFAX Northwood", "Weather"),
            (137900000, "DIG25", "Meteor-M LRPT", "Weather Sat"),
        ]
        ch = {}
        for i, (f, m, n, t) in enumerate(demo):
            dec = "wefax" if "WEFAX" in n else ("pager" if "Pager" in n else
                                                ("lrpt" if "Meteor" in n else ""))
            ch[str(i)] = {"freq": f, "mode": m, "name": n, "tag": t, "decoder": dec,
                          "lockout": False, "delay": True, "description": "", "tone": ""}
        self.data["banks"]["0"]["channels"] = ch
        self.data["banks"]["0"]["name"] = "STARTER"

    # Stations whose stored carrier was wrong in an earlier release. Matched on
    # the channel name and the old frequency, so anything Andy has renamed or
    # retuned himself is left alone.
    KNOWN_FIXES = {"WEFAX Northwood": (8040000, 8038100)}

    def _fix_known_offsets(self):
        changed = False
        for bank in self.data.get("banks", {}).values():
            for ch in bank.get("channels", {}).values():
                fix = self.KNOWN_FIXES.get(ch.get("name"))
                if fix and ch.get("freq") == fix[0]:
                    ch["freq"] = fix[1]
                    changed = True
        return changed

    def save(self):
        with self.lock:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, indent=1)
            os.replace(tmp, self.path)

    def all(self):
        return self.data

    def store(self, bank, ch, entry):
        bank, ch = str(int(bank)), int(ch)
        e = {"freq": int(entry["freq"]), "mode": entry.get("mode", "NFM"),
             "name": entry.get("name", "")[:32], "tag": entry.get("tag", ""),
             "decoder": entry.get("decoder", ""), "lockout": bool(entry.get("lockout", False)),
             "delay": bool(entry.get("delay", True)), "description": entry.get("description", ""),
             "tone": entry.get("tone", "")}
        if entry.get("sub"):
            e["sub"] = str(entry["sub"])                # the decoder's speed (L-band: p600, p1200, p10500, stdc)
        self.data["banks"][bank]["channels"][str(ch)] = e
        self.save()
        return e

    def delete(self, bank, ch):
        self.data["banks"][str(int(bank))]["channels"].pop(str(int(ch)), None)
        self.save()

    def update(self, bank, ch, fields):
        c = self.data["banks"][str(int(bank))]["channels"].get(str(int(ch)))
        if c:
            for k in ("lockout", "delay", "name", "mode", "decoder", "tag"):
                if k in fields:
                    if k == "decoder" and fields[k] != c.get("decoder"):
                        c.pop("sub", None)              # the speed belonged to the other decoder
                    c[k] = fields[k]
            self.save()
        return c

    def set_bank(self, bank, fields):
        b = self.data["banks"][str(int(bank))]
        if "name" in fields:
            b["name"] = str(fields["name"])[:16]
        if "enabled" in fields:
            b["enabled"] = bool(fields["enabled"])
        self.save()

    def clear_bank(self, bank):
        self.data["banks"][str(int(bank))]["channels"] = {}
        self.data["banks"][str(int(bank))].pop("source", None)
        self.save()

    def free_slot(self, bank, start=0):
        used = self.data["banks"][str(int(bank))]["channels"]
        for i in range(start, CHANNELS_PER_BANK):
            if str(i) not in used:
                return i
        return None

    def import_channels(self, bank, channels, replace=False, bank_name=None, max_banks=1, source=None):
        """Put `channels` into `bank` (100 channels per bank).  By default that is all it uses: whatever does not
        fit is counted as overflow.  With max_banks > 1 it carries on into the following banks, but only into
        banks that are completely empty (or are being replaced), so banks you have set up are never touched."""
        first = int(bank)
        max_banks = max(1, min(BANKS, int(max_banks or 1)))
        allowed = list(range(first, min(BANKS, first + max_banks)))
        if replace:
            for k in allowed:
                self.data["banks"][str(k)]["channels"] = {}
        if bank_name:
            self.data["banks"][str(first)]["name"] = bank_name[:16]
        added, overflow = 0, 0
        stamp = None
        if source:                                       # which file this came from, and when - shown beside the bank
            stamp = {"file": str(source.get("file") or "")[:120], "file_date": source.get("file_date") or "",
                     "imported": time.strftime("%Y-%m-%d %H:%M")}
            self.data["banks"][str(first)]["source"] = stamp
        pos = 0                                          # index into `allowed`
        have = {round(e["freq"] / 10.0) for bk in self.data["banks"].values()
                for e in bk["channels"].values() if e.get("freq")}
        self.last_dupes = 0
        for c in channels:
            if round(c["freq"] / 10.0) in have:          # already in memory (any bank): never add it twice
                self.last_dupes += 1
                continue
            have.add(round(c["freq"] / 10.0))
            slot = self.free_slot(allowed[pos])
            while slot is None:                          # this bank is full: move on to the next empty allowed bank
                pos += 1
                while pos < len(allowed) and self.data["banks"][str(allowed[pos])]["channels"]:
                    pos += 1
                if pos >= len(allowed):
                    break
                nb = allowed[pos]
                if bank_name:
                    self.data["banks"][str(nb)]["name"] = f"{bank_name[:13]} {pos + 1}"
                if stamp:
                    self.data["banks"][str(nb)]["source"] = stamp
                slot = self.free_slot(nb)
            if slot is None:
                overflow += 1
                pos = len(allowed) - 1
                continue
            entry = dict(c)
            entry.setdefault("lockout", False)
            entry.setdefault("delay", True)
            self.data["banks"][str(allowed[pos])]["channels"][str(slot)] = entry
            added += 1
        self.save()
        return added, overflow

    def import_talkgroups(self, tgs):
        known = {t["tgid"] for t in self.data.get("talkgroups", [])}
        for t in tgs:
            if t["tgid"] not in known:
                self.data.setdefault("talkgroups", []).append(t)
        self.save()

    def scan_list(self, only_bank=None):
        """Channels to scan, in bank/channel order, skipping lockouts and disabled banks.  With only_bank, just that
        one bank (even if it is switched off for the normal scan)."""
        out = []
        for b in range(BANKS):
            if only_bank is not None and b != int(only_bank):
                continue
            bank = self.data["banks"][str(b)]
            if only_bank is None and not bank.get("enabled", True):
                continue
            for k in sorted(bank["channels"], key=lambda s: int(s)):
                c = bank["channels"][k]
                if not c.get("lockout"):
                    out.append((b, int(k), c))
        return out

    def export_csv(self):
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["Bank", "Channel", "Frequency", "Mode", "Alpha Tag", "Description", "Tag",
                    "Tone", "Decoder", "Lockout"])
        for b in range(BANKS):
            for k, c in sorted(self.data["banks"][str(b)]["channels"].items(), key=lambda kv: int(kv[0])):
                w.writerow([b, k, f"{c['freq'] / 1e6:.5f}", c.get("mode"), c.get("name"),
                            c.get("description", ""), c.get("tag", ""), c.get("tone", ""),
                            c.get("decoder", ""), "Y" if c.get("lockout") else ""])
        return buf.getvalue()
