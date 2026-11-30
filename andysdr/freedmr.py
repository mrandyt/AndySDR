"""FreeDMR talkgroups for AndySDR's own hotspot, in the same shape as the BrandMeister list (andysdr.bmapi), so the
STATIC TG window and the PLAY NOW list work the same way for either network.

FreeDMR has no account or web API for this: the talkgroups you want are sent when the hotspot logs in (the Options
line, see netdmr.freedmr_options), so a change here is saved in the settings and the hotspot logs in again.
"""
# Talkgroups seen in use on FreeDMR (names as the FreeDMR dashboards show them).  Any other number can be typed in.
NAMES = {
    91: "Worldwide English", 92: "Europe", 93: "North America",
    2350: "UK Central", 2351: "UK chat 1", 2352: "UK chat 2", 2353: "UK chat 3",
    235: "United Kingdom", 222: "Italy", 284: "BG National", 262: "Germany", 208: "France", 214: "Spain",
    204: "Netherlands", 206: "Belgium", 505: "Australia - National Calling", 530: "ZL National",
    3340: "Cross Connect - DMR+ YSF Mexico", 3162: "La Isla", 31120: "Florida Keys", 9517: "M17 Worldwide",
    22261: "Abruzzo", 22262: "Marche", 22271: "Puglia", 222995: "Multi Bridge", 5055: "Australia - Central States",
}


def _tgs(text):
    out = []
    for t in str(text or "").replace(";", ",").split(","):
        t = t.strip()
        if t.isdigit() and 1 <= int(t) <= 99999999 and int(t) not in out:
            out.append(int(t))
    return out


def name(tg):
    return NAMES.get(int(tg), "")


def profile(s):
    on = _tgs(s.get("freedmr_tgs"))
    parked = [int(t) for t in (s.get("freedmr_tg_parked") or []) if str(t).isdigit() and int(t) not in on]
    return {"net": "FreeDMR", "id": s.get("bm_id") or "",
            "static": [{"tg": t, "name": name(t), "slot": 0} for t in on],
            "parked": [{"tg": t, "name": name(t)} for t in parked], "auto": None, "dynamic": []}


def all_groups():
    return [[t, n] for t, n in sorted(NAMES.items())]


def change(s, action, tg, park=False):
    """add / remove / forget one talkgroup.  Returns True when the hotspot must log in again to use the new list."""
    tg = int(tg)
    on = _tgs(s.get("freedmr_tgs"))
    parked = [int(t) for t in (s.get("freedmr_tg_parked") or []) if str(t).isdigit()]
    before = list(on)
    if action == "add":
        if tg not in on:
            on.append(tg)
        parked = [t for t in parked if t != tg]
    elif action == "remove":
        on = [t for t in on if t != tg]
        parked = [t for t in parked if t != tg] + ([tg] if park else [])
    elif action == "forget":
        parked = [t for t in parked if t != tg]
    s["freedmr_tgs"] = ",".join(str(t) for t in on)
    s["freedmr_tg_parked"] = parked[-60:]
    s.save()
    return on != before
