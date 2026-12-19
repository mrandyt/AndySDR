"""24-hour HF survey report: one line per station, what it probably is, and when it was heard.

The band survey (Sweep & log) records every peak it sees on every sweep.  Turned into a report that would be hundreds of
lines for the same frequency, so this module does the tidying:

  * hits on neighbouring steps are one station (a drifting carrier lands on f and f+5 kHz in different sweeps; a strong
    station's splatter shows up 5 kHz either side) - they are folded into the strongest one,
  * each station gets ONE row, with a count of how many sweeps it was heard in (not a list of every time),
  * the hours it was heard in are shown as ranges ("06-09, 18-22") and as a 24-cell strip,
  * the type is a best guess from the HF band plan, the known utility channels and how often it was on air.

Pure functions only - no radio needed - so the whole thing is tested without hardware.
"""
import csv
import html
import io
import time

# (from kHz, to kHz, label, kind) - kind is the broad type shown in the report
BROADCAST = [
    (153, 279, "LW broadcast"), (531, 1602, "MW broadcast"), (2300, 2495, "120 m broadcast"),
    (3200, 3400, "90 m broadcast"), (3900, 4000, "75 m broadcast"), (4750, 5060, "60 m broadcast"),
    (5900, 6200, "49 m broadcast"), (7200, 7450, "41 m broadcast"), (9400, 9900, "31 m broadcast"),
    (11600, 12100, "25 m broadcast"), (13570, 13870, "22 m broadcast"), (15100, 15800, "19 m broadcast"),
    (17480, 17900, "16 m broadcast"), (18900, 19020, "15 m broadcast"), (21450, 21850, "13 m broadcast"),
    (25670, 26100, "11 m broadcast"),
]
AMATEUR = [
    (1810, 2000, "160 m amateur"), (3500, 3800, "80 m amateur"), (5258, 5406, "60 m amateur"),
    (7000, 7200, "40 m amateur"), (10100, 10150, "30 m amateur"), (14000, 14350, "20 m amateur"),
    (18068, 18168, "17 m amateur"), (21000, 21450, "15 m amateur"), (24890, 24990, "12 m amateur"),
    (28000, 29700, "10 m amateur"),
]
AERO = [(2850, 3155), (3400, 3500), (4650, 4750), (5450, 5730), (6525, 6765), (8815, 9040), (10005, 10100),
        (11175, 11400), (13200, 13360), (15010, 15100), (17900, 18030), (21870, 22000)]
MARINE = [(2065, 2107), (2170, 2194), (4000, 4438), (6200, 6525), (8100, 8815), (12230, 13200), (16360, 17410),
          (18780, 18900), (19680, 19800), (22000, 22855), (25070, 25210), (26100, 26175)]
CB = (26965, 27405)
CB_UK = (27600, 27992)         # the UK 27/81 CB band (40 FM channels 27.60125-27.99125 MHz)

# known single channels: (centre kHz, tolerance kHz, type)
CHANNELS = [
    (2618.5, 3, "Weather fax (Northwood)"), (4610, 3, "Weather fax (Northwood)"), (8040, 3, "Weather fax (Northwood)"),
    (11086.5, 3, "Weather fax (Northwood)"), (3855, 3, "Weather fax (DWD)"), (7880, 3, "Weather fax (DWD)"),
    (13882.5, 3, "Weather fax (DWD)"),
    (4583, 3, "Weather teletype (DWD RTTY)"), (7646, 3, "Weather teletype (DWD RTTY)"), (10100.8, 3, "Weather teletype (DWD RTTY)"),
    (3413, 3, "VOLMET (aircraft weather)"), (5505, 3, "VOLMET (aircraft weather)"), (8957, 3, "VOLMET (aircraft weather)"),
    (13264, 3, "VOLMET (aircraft weather)"), (5450, 3, "VOLMET (aircraft weather)"), (11253, 3, "VOLMET (aircraft weather)"),
    (2500, 2, "Time signal"), (5000, 2, "Time signal"), (10000, 2, "Time signal"), (15000, 2, "Time signal"), (20000, 2, "Time signal"),
    (518, 2, "NAVTEX (ship safety text)"), (490, 2, "NAVTEX (ship safety text)"), (4209.5, 2, "NAVTEX (ship safety text)"),
    (2182, 3, "Marine distress / calling"), (2187.5, 2, "Marine distress (DSC)"),
]
# IARU Region 1 band plan, rough: (from kHz, to kHz, what is normally on it) inside each amateur band
AMATEUR_MODES = [
    (1810, 1838, "CW"), (1838, 1843, "Data"), (1843, 2000, "Voice"),
    (3500, 3570, "CW"), (3570, 3600, "Data"), (3600, 3800, "Voice"),
    (7000, 7040, "CW"), (7040, 7060, "Data"), (7060, 7200, "Voice"),
    (10100, 10130, "CW"), (10130, 10150, "Data"),
    (14000, 14070, "CW"), (14070, 14099, "Data"), (14099, 14101, "Beacon"), (14101, 14350, "Voice"),
    (18068, 18095, "CW"), (18095, 18109, "Data"), (18111, 18168, "Voice"),
    (21000, 21070, "CW"), (21070, 21110, "Data"), (21150, 21450, "Voice"),
    (24890, 24915, "CW"), (24915, 24931, "Data"), (24931, 24990, "Voice"),
    (28000, 28070, "CW"), (28070, 28190, "Data"), (28190, 28225, "Beacon"), (28225, 29700, "Voice"),
]
FT8_DIALS = [1840, 3573, 5357, 7074, 10136, 14074, 18100, 21074, 24915, 28074]   # kHz; FT8 sits 0.2-3 kHz above


def _inside(khz, table):
    for t in table:
        if t[0] <= khz <= t[1]:
            return t
    return None


NOISE_TYPE = "Probably local noise (steady line)"
COMB_TYPE = "Probably local noise (broadband hump)"
NOISE_PCT = 90.0           # a line in no service's band, heard in this % of sweeps and round the clock, is not a station
NOISE_HOURS = 0.85         # ... "round the clock" = heard in this fraction of the hours the survey covered
COMB_PCT = 40.0            # a hump of equally steady lines may be on air less often than that
COMB_RUN = 4               # ... at least this many lines in a row,
COMB_GAP_STEPS = 3         # ... each within this many steps of the next,
COMB_PEAK_SPREAD_DB = 6.0  # ... all at about the same level,
COMB_COUNT_RATIO = 1.3     # ... and heard in about the same number of sweeps: that is one noise source, not 4+ stations


def classify(freq, pct=0.0, sweeps=1, width=0, hours_frac=1.0):
    """(type, band) for a station at freq Hz heard in pct % of sweeps.  Best guess - the report says so."""
    khz = freq / 1000.0
    for c, tol, kind in CHANNELS:
        if abs(khz - c) <= tol:
            return kind, _band(khz)
    for d in FT8_DIALS:
        if d - 0.5 <= khz <= d + 3.2:
            return "FT8 digital (amateur)", _band(khz)
    for lo, hi in AERO:
        if lo <= khz <= hi:
            return ("Aircraft data / voice (HFDL, VOLMET, ATC)" if pct < 90 else "Aeronautical (continuous)"), _band(khz)
    b = _inside(khz, BROADCAST)
    if b:
        return ("AM broadcast station" if sweeps < 5 or pct >= 10 else "Weak AM broadcast / carrier"), b[2]
    a = _inside(khz, AMATEUR)
    if a:
        if pct >= 90 and sweeps >= 5:
            return "Beacon / carrier (amateur band)", a[2]
        return "Amateur radio (SSB / CW / digital)", a[2]
    if CB[0] <= khz <= CB[1]:
        return "CB radio (27 MHz)", "CB 27 MHz"
    if CB_UK[0] <= khz <= CB_UK[1]:
        return "CB radio (UK 27/81)", "CB 27/81 MHz"
    for lo, hi in MARINE:
        if lo <= khz <= hi:
            return "Maritime (coast / ship, voice or data)", _band(khz)
    if pct >= NOISE_PCT and sweeps >= 5 and hours_frac >= NOISE_HOURS:
        return NOISE_TYPE, _band(khz)
    return "Utility / unidentified", _band(khz)


def mode_of(freq, kind, pct=0.0, sweeps=1):
    """What is being sent: Voice / Data / RTTY / CW / Fax / Time signal / Beacon / Music + voice (AM) ..."""
    khz = freq / 1000.0
    k = kind.lower()
    if k.startswith("probably local noise"):
        return "Interference"
    if k.startswith("weather fax"):
        return "Fax (weather chart)"
    if "rtty" in k:
        return "RTTY (text)"
    if k.startswith("volmet"):
        return "Voice (automated)"
    if k.startswith("time signal"):
        return "Time signal"
    if k.startswith("navtex"):
        return "Data (text)"
    if k.startswith("ft8"):
        return "Data (FT8)"
    if k.startswith("marine distress"):
        return "Voice / data (DSC)"
    if k.startswith("aircraft") or k.startswith("aeronautical"):
        return "Data (HFDL) or voice"
    if "broadcast" in k:
        return "Music + voice (AM)"
    if k.startswith("cb radio"):
        return "Voice"
    if k.startswith("maritime"):
        return "Voice or data"
    if k.startswith("beacon") or k.startswith("constant"):
        return "Carrier / beacon"
    if k.startswith("amateur"):
        for lo, hi, m in AMATEUR_MODES:
            if lo <= khz <= hi:
                return {"CW": "CW (Morse)", "Data": "Data (digital modes)", "Voice": "Voice (SSB)", "Beacon": "Beacon"}[m]
        return "Voice / CW / data"
    return "Unknown"


def strength(peak, top, bottom):
    """(0-4 bars, label) relative to the strongest and weakest signal in the report - the dB figures are uncalibrated."""
    span = max(1.0, top - bottom)
    frac = (peak - bottom) / span
    if peak >= top - 12:
        return 4, "Strong"
    if frac >= 0.5:
        return 3, "Good"
    if frac >= 0.25:
        return 2, "Fair"
    return 1, "Weak"


def _band(khz):
    for lo, hi, name in BROADCAST + AMATEUR:
        if lo <= khz <= hi:
            return name
    if khz < 3000:
        return "LF / MF"
    return f"{int(khz // 1000)}-{int(khz // 1000) + 1} MHz (other services)"


def merge_stations(rows, step, spurs=()):
    """rows: [{freq, count, peak, first, last, hours[24], name?}] - one per frequency step - folded to one per station.

    The strongest remaining peak wins.  A clearly smaller neighbour one step away (6+ dB lower, or heard in half as
    many sweeps) is the same station drifting and is absorbed; a neighbour of similar strength and activity is a real
    second station and stays.  A weak one 1.5 steps away that is 10+ dB lower is splatter and is dropped.
    Returns (stations, dropped) where dropped counts the folded / splatter rows."""
    pool = sorted((r for r in rows if r["freq"] not in spurs), key=lambda r: -r["peak"])
    taken, out, dropped = set(), [], 0
    for r in pool:
        if id(r) in taken:
            continue
        taken.add(id(r))
        s = dict(r)
        s["hours"] = list(r.get("hours") or [0] * 24)
        for o in pool:
            if id(o) in taken:
                continue
            d = abs(o["freq"] - r["freq"])
            weak = o["peak"] <= r["peak"] - 6 or o["count"] <= 0.5 * r["count"]    # clearly the smaller of the two
            if (d <= step * 1.01 and weak) or (d <= step * 1.51 and o["peak"] <= r["peak"] - 10):
                taken.add(id(o))
                dropped += 1
                if d <= step * 1.01:                       # same station drifting: combine what it did
                    s["count"] = max(s["count"], o["count"])
                    s["first"], s["last"] = min(s["first"], o["first"]), max(s["last"], o["last"])
                    s["hours"] = [max(a, b) for a, b in zip(s["hours"], o.get("hours") or [0] * 24)]
                    s["name"] = s.get("name") or o.get("name", "")
        out.append(s)
    out.sort(key=lambda x: x["freq"])
    return out, dropped


def _heard_hours(s):
    return sum(1 for h in (s.get("hours") or []) if h > 0)


def hours_covered(t0, t1):
    """How many different clock hours the survey ran through (1-24)."""
    hrs, t = set(), t0
    while t < t1:
        hrs.add(time.localtime(t).tm_hour)
        t += 900
    # the last second the survey ran: a report made at exactly 08:00 did not cover any of hour 08
    hrs.add(time.localtime(max(t0, t1 - 1)).tm_hour)
    return max(1, len(hrs))


def fold_noise_combs(stations, sweeps, step, covered):
    """A run of steady lines side by side at the same level (e.g. 1.43-1.50 MHz, every line at -48 dB, each heard in the
    same number of sweeps, round the clock) is one noise source - a power supply, a PC, the receiver - not eight stations.
    Folds each such run into ONE row marked noise_kind = "comb" (the range goes in its name).  Real stations differ in
    strength and come and go with the hour, and broadcasters are not on every 5 kHz step, so they do not match.
    Returns (stations, number of rows folded away)."""
    sweeps = max(1, sweeps)

    def steady(s):
        return 100.0 * s["count"] / sweeps >= COMB_PCT and _heard_hours(s) >= NOISE_HOURS * covered

    st = sorted(stations, key=lambda s: s["freq"])
    out, folded, i = [], 0, 0
    while i < len(st):
        j = i
        if steady(st[i]):
            while j + 1 < len(st) and steady(st[j + 1]) and st[j + 1]["freq"] - st[j]["freq"] <= step * (COMB_GAP_STEPS + 0.01):
                j += 1
        run = st[i:j + 1]
        if len(run) >= COMB_RUN:
            peaks = [r["peak"] for r in run]
            counts = [max(1, r["count"]) for r in run]
            if max(peaks) - min(peaks) <= COMB_PEAK_SPREAD_DB and max(counts) <= COMB_COUNT_RATIO * min(counts):
                lo, hi = run[0]["freq"], run[-1]["freq"]
                m = dict(run[len(run) // 2])
                m.update(count=max(counts), peak=max(peaks), first=min(r["first"] for r in run),
                         last=max(r["last"] for r in run), noise_kind="comb",
                         name=f"{lo / 1e6:.3f}-{hi / 1e6:.3f} MHz, {len(run)} lines",
                         hours=[max(h) for h in zip(*[(r.get("hours") or [0] * 24) for r in run])])
                out.append(m)
                folded += len(run) - 1
                i = j + 1
                continue
        out.append(st[i])
        i += 1
    return out, folded


def hour_ranges(hours):
    """[0,0,3,2,...] (counts per local hour) -> '06-09, 18-22' - the hours it was heard in, as ranges."""
    on = [h for h in range(24) if hours[h] > 0]
    if not on:
        return ""
    ranges, a, b = [], on[0], on[0]
    for h in on[1:]:
        if h == b + 1:
            b = h
        else:
            ranges.append((a, b))
            a = b = h
    ranges.append((a, b))
    return ", ".join(f"{x:02d}:00" if x == y else f"{x:02d}-{y:02d}" for x, y in ranges)


def build(rows, sweeps, step, t0, t1, lo, hi, spurs=(), names=None, meta=None):
    """The finished report: one entry per station plus a summary count per type."""
    stations, dropped = merge_stations(rows, step, spurs)
    sweeps = max(1, sweeps)
    covered = hours_covered(t0, t1)
    stations, combs = fold_noise_combs(stations, sweeps, step, covered)
    dropped += combs
    kinds = []
    for s in stations:
        pct = round(min(100.0, 100.0 * s["count"] / sweeps), 1)
        hf = _heard_hours(s) / float(covered)
        if s.get("noise_kind") == "comb":
            kind, band = COMB_TYPE, _band(s["freq"] / 1000.0)
        else:
            kind, band = classify(s["freq"], pct, sweeps, hours_frac=hf)
        kinds.append((pct, kind, band))
    # signal strength is relative to the real stations: a steady noise line is often the strongest thing on the dial
    peaks = [s["peak"] for s, k in zip(stations, kinds) if not k[1].startswith("Probably local noise")] or [0.0]
    top, bottom = max(peaks), min(peaks)
    out = []
    for s, (pct, kind, band) in zip(stations, kinds):
        noise = kind.startswith("Probably local noise")
        bars, label = (0, "Steady") if noise else strength(s["peak"], top, bottom)
        out.append({"freq": s["freq"], "type": kind, "mode": mode_of(s["freq"], kind, pct, sweeps), "band": band,
                    "bars": bars, "strength": label, "noise": noise,
                    "name": s.get("name") or (names or {}).get(int(round(s["freq"] / 1000)), ""),
                    "count": s["count"], "pct": pct, "peak": round(s["peak"], 1), "first": s["first"], "last": s["last"],
                    "hours": s["hours"], "hours_text": hour_ranges(s["hours"])})
    summary = {}
    for x in out:
        summary[x["type"]] = summary.get(x["type"], 0) + 1
    return {"t0": t0, "t1": t1, "lo": lo, "hi": hi, "step": step, "sweeps": sweeps, "stations": out, "summary": summary,
            "folded": dropped, "noise": sum(1 for x in out if x["noise"]), "meta": meta or {}}


def _t(ts):
    return time.strftime("%H:%M", time.localtime(ts))


def groups(rep):
    """The stations grouped by band, lowest band first: [(band, [stations])]."""
    out, idx = [], {}
    for x in rep["stations"]:                     # already sorted by frequency
        if x["band"] not in idx:
            idx[x["band"]] = len(out)
            out.append((x["band"], []))
        out[idx[x["band"]]][1].append(x)
    return out


def to_csv(rep):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["band", "frequency MHz", "what is sent", "type (best guess)", "signal", "peak dB", "name", "sweeps heard in",
                "% of sweeps", "first heard", "last heard", "hours heard (local)"])
    for band, xs in groups(rep):
        for x in xs:
            w.writerow([band, f"{x['freq'] / 1e6:.4f}", x["mode"], x["type"], x["strength"], x["peak"], x["name"], x["count"],
                        x["pct"], time.strftime("%Y-%m-%d %H:%M", time.localtime(x["first"])),
                        time.strftime("%Y-%m-%d %H:%M", time.localtime(x["last"])), x["hours_text"]])
    return buf.getvalue()


def to_html(rep):
    e = html.escape
    d0 = time.strftime("%a %d %b %H:%M", time.localtime(rep["t0"]))
    d1 = time.strftime("%a %d %b %H:%M", time.localtime(rep["t1"]))
    modes = {}
    real_all = [x for x in rep["stations"] if not x.get("noise")]
    for x in real_all:
        m = x["mode"].split(" (")[0]
        modes[m] = modes.get(m, 0) + 1
    summ = "".join(f"<li><b>{n}</b> {e(k)}</li>" for k, n in sorted(modes.items(), key=lambda kv: -kv[1]))
    nn = len(rep["stations"]) - len(real_all)
    if nn:
        summ += f"<li class=m><b>{nn}</b> steady line{'s' if nn != 1 else ''} that look like local noise (grey rows, not counted as stations)</li>"
    peak = max([max(x["hours"]) for x in rep["stations"]] or [1]) or 1
    body = []
    for band, xs in groups(rep):
        real = [x for x in xs if not x.get("noise")]
        head = f"{len(real)} station{'s' if len(real) != 1 else ''}"
        if real:
            best = max(real, key=lambda x: x["peak"])
            head += f", strongest {best['freq'] / 1e6:.4f} MHz"
        if len(xs) != len(real):
            head += f", plus {len(xs) - len(real)} noise line{'s' if len(xs) - len(real) != 1 else ''}"
        body.append(f"<tr class=b><td colspan=8>{e(band)} <span class=m>— {head}</span></td></tr>")
        for x in xs:
            strip = "".join(f'<i style="background:rgba(30,136,229,{0.12 + 0.88 * h / peak if h else 0:.2f})" title="{i:02d}:00"></i>'
                            for i, h in enumerate(x["hours"]))
            bars = "".join(f'<u class="{"on" if i < x["bars"] else ""}"></u>' for i in range(4))
            body.append(f"<tr{' class=z' if x.get('noise') else ''}><td class=f>{x['freq'] / 1e6:.4f}</td><td><b>{e(x['mode'])}</b><br><span class=m>{e(x['type'])}</span></td>"
                        f"<td class=g>{bars} {e(x['strength'])}<br><span class=m>{x['peak']} dB</span></td>"
                        f"<td>{e(x['name'])}</td><td class=n>{x['count']}</td>"
                        f"<td>{_t(x['first'])}–{_t(x['last'])}</td><td>{e(x['hours_text'])}</td><td class=s>{strip}</td></tr>")
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>AndySDR HF report</title>
<style>body{{font:14px system-ui,sans-serif;margin:24px;color:#222}}h1{{font-size:20px}}table{{border-collapse:collapse;width:100%}}
th,td{{padding:4px 8px;border-bottom:1px solid #ddd;text-align:left;vertical-align:middle}}th{{background:#f3f5f8;position:sticky;top:0}}
tr.b td{{background:#e8eef6;font-weight:700;font-size:15px;padding:8px}}
td.f{{font-weight:600;font-variant-numeric:tabular-nums}}td.n{{text-align:right}}td.s{{white-space:nowrap}}td.g{{white-space:nowrap}}
td.s i{{display:inline-block;width:7px;height:14px;margin-right:1px;border:1px solid #e3e6ea}}ul{{columns:3;margin:6px 0 14px}}
u.on{{background:#1e88e5}}u{{display:inline-block;width:5px;height:11px;margin-right:2px;background:#d5dbe3;text-decoration:none}}
.m{{color:#667;font-weight:400}}tr.z td{{color:#889;background:#f6f6f6}}</style></head><body>
<h1>AndySDR HF report — {e(d0)} to {e(d1)}</h1>
<p class=m>{rep['lo'] / 1e6:g}–{rep['hi'] / 1e6:g} MHz, {rep['step'] / 1000:g} kHz steps, {rep['sweeps']} sweeps.
<b>{len(real_all)}</b> stations, one line each, grouped by band. “Heard in” is how many of the {rep['sweeps']} sweeps it was on air.
What is sent and the type are best guesses from the band plan and how often it was on air. Signal is relative to the strongest
station in this report (the dB figures are not calibrated). Grey rows are steady lines heard in nearly every sweep, round the
clock, outside any radio service - most likely your own equipment or the receiver, not a transmitter. The strip is the 24 hours of the day (local time), darker = heard more.</p>
<ul>{summ}</ul>
<table><thead><tr><th>MHz</th><th>What is sent / type</th><th>Signal</th><th>Name</th><th>Heard in</th><th>First–last</th><th>Hours</th><th>00 … 23</th></tr></thead>
<tbody>{''.join(body)}</tbody></table></body></html>"""


def summary_text(rep, limit=300):
    """A short text for a phone alert: how many stations, the biggest groups and the strongest one."""
    allst = rep["stations"]
    if not allst:
        return "No signals found in the last 24 hours."
    st = [x for x in allst if not x.get("noise")]          # steady lines that look like local noise are not stations
    skipped = len(allst) - len(st)
    extra = f" ({skipped} steady line{'s' if skipped != 1 else ''} look like local noise, marked in the report.)" if skipped else ""
    if not st:
        return f"No stations found, only {skipped} steady line{'s' if skipped != 1 else ''} that look like local noise."
    modes = {}
    for x in st:
        m = x["mode"].split(" (")[0].lower()
        modes[m] = modes.get(m, 0) + 1
    top = sorted(modes.items(), key=lambda kv: -kv[1])[:4]
    best = max(st, key=lambda x: x["peak"])
    txt = f"{len(st)} stations: " + ", ".join(f"{n} {k}" for k, n in top) + \
          f". Strongest: {best['freq'] / 1e6:.3f} MHz ({best['mode'].split(' (')[0].lower()})." + extra
    return txt[:limit]
