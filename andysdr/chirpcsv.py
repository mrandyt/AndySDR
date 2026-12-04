"""AndySDR memories -> a CHIRP CSV, to program a handheld (Quansheng TK-11, UV-K5 etc.) with the same channels.

Only analogue voice channels go in (FM / NFM / AM / WFM) - a handheld cannot decode the digital ones.
Transmit is left on only inside the 2 m and 70 cm amateur bands; every other channel is written with
Duplex "off", which tells the radio it may listen there but never transmit.  UK 2 m repeater outputs
(145.600-145.7875 MHz) get the standard -600 kHz input shift.  CTCSS tones ("88.5", "88.5 PL") become Tone
squelch; DCS codes ("D023") become DTCS.
"""
import csv
import io
import re

HEAD = ["Location", "Name", "Frequency", "Duplex", "Offset", "Tone", "rToneFreq", "cToneFreq", "DtcsCode",
        "DtcsPolarity", "RxDtcsCode", "CrossMode", "Mode", "TStep", "Skip", "Power", "Comment", "URCALL",
        "RPT1CALL", "RPT2CALL", "DVCODE"]
MODES = {"NFM": "NFM", "FM": "FM", "AM": "AM", "WFM": "WFM"}
HAM = ((144e6, 146e6), (430e6, 440e6))
TONES = [67.0, 69.3, 71.9, 74.4, 77.0, 79.7, 82.5, 85.4, 88.5, 91.5, 94.8, 97.4, 100.0, 103.5, 107.2, 110.9, 114.8,
         118.8, 123.0, 127.3, 131.8, 136.5, 141.3, 146.2, 151.4, 156.7, 159.8, 162.2, 165.5, 167.9, 171.3, 173.8,
         177.3, 179.9, 183.5, 186.2, 189.9, 192.8, 196.6, 199.5, 203.5, 206.5, 210.7, 218.1, 225.7, 229.1, 233.6,
         241.8, 250.3, 254.1]


def _tone(t):
    """('Tone', 88.5, None) / ('DTCS', None, '023') / ('', None, None)"""
    t = (t or "").strip().upper()
    m = re.match(r"^D?(\d{3})[NI]?$", t) if t.startswith("D") else None
    if m:
        return "DTCS", None, m.group(1)
    m = re.search(r"(\d{2,3}(?:\.\d)?)", t)
    if m:
        v = float(m.group(1))
        best = min(TONES, key=lambda x: abs(x - v))
        if abs(best - v) <= 0.2:
            return "Tone", best, None
    return "", None, None


def channels(bank_data):
    """[(name, freq, mode, tone, comment)] from MemoryBank.data, in bank/channel order."""
    out = []
    for b in sorted(bank_data.get("banks", {}), key=int):
        bank = bank_data["banks"][b]
        for k, c in sorted(bank.get("channels", {}).items(), key=lambda kv: int(kv[0])):
            mode = MODES.get(str(c.get("mode", "")).upper())
            f = int(c.get("freq") or 0)
            if not mode or not 18e6 <= f <= 1300e6:
                continue
            out.append((c.get("name") or "", f, mode, c.get("tone", ""), f"{bank.get('name', 'BANK ' + b)} {k}"))
    return out


def export(bank_data, limit=999):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(HEAD)
    for i, (name, f, mode, tone, comment) in enumerate(channels(bank_data)[:limit], start=1):
        ham = any(lo <= f <= hi for lo, hi in HAM)
        duplex, offset = ("", 0.0) if ham else ("off", 0.0)
        if 145.6e6 <= f <= 145.7875e6:                      # UK 2 m repeater output: input 600 kHz below
            duplex, offset = "-", 0.6
        kind, ctcss, dcs = _tone(tone)
        tf = f"{ctcss:.1f}" if ctcss else "88.5"
        w.writerow([i, re.sub(r"[^\w .\-/]", "", name)[:12], f"{f / 1e6:.6f}", duplex, f"{offset:.6f}", kind, tf, tf,
                    dcs or "023", "NN", dcs or "023", "Tone->Tone", mode, "12.50" if mode == "NFM" else "5.00", "", "",
                    comment + ("" if ham else " (listen only)"), "", "", "", ""])
    return buf.getvalue()
