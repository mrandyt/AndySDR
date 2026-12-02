"""FreeDMR talkgroups for AndySDR's own hotspot, in the same shape as the BrandMeister list (andysdr.bmapi), so the
STATIC TG window and the PLAY NOW list work the same way for either network.

FreeDMR has no account or web API for this: the talkgroups you want are sent when the hotspot logs in (the Options
line, see netdmr.freedmr_options), so a change here is saved in the settings and the hotspot logs in again.

The full talkgroup list is the one FreeDMR's own servers load for their names (TGID_URL in FreeDMR-SAMPLE.cfg):
downloaded once a day and kept in the data folder; the built-in names below are used until it arrives.
"""
import json
import logging
import os
import time
import urllib.request

log = logging.getLogger(__name__)
TG_URL = "http://downloads.freedmr.uk/downloads/talkgroup_ids.json"
_downloaded = {}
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


def parse_tg_file(d):
    """FreeDMR / radioid style: {"results": [{"id": 2350, "callsign": "UK Central"}, ...], "count": n} -> {id: name}."""
    out = {}
    if isinstance(d, dict):
        d = {k: v for k, v in d.items() if k != "count"}
        recs = next(iter(d.values()), []) if d else []
    else:
        recs = d
    for r in recs or []:
        try:
            out[int(r.get("id"))] = str(r.get("callsign") or r.get("name") or "").strip()[:60]
        except (TypeError, ValueError, AttributeError):
            continue
    return {k: v for k, v in out.items() if v}


def load_list(max_age=24 * 3600, fetch=True):
    """The full FreeDMR talkgroup list {id: name}: the cached copy if under a day old, else downloaded afresh."""
    from .config import data_dir
    path = os.path.join(data_dir(), "freedmr_talkgroups.json")
    cached = {}
    try:
        with open(path, encoding="utf-8") as fh:
            cached = {int(k): v for k, v in json.load(fh).items()}
        if time.time() - os.path.getmtime(path) < max_age or not fetch:
            _downloaded.update(cached)
            return cached
    except (OSError, ValueError):
        pass
    if fetch:
        try:
            req = urllib.request.Request(TG_URL, headers={"User-Agent": "AndySDR"})
            with urllib.request.urlopen(req, timeout=15) as r:
                got = parse_tg_file(json.loads(r.read().decode("latin1")))
            if got:
                with open(path, "w", encoding="utf-8") as fh:
                    json.dump(got, fh)
                _downloaded.clear()
                _downloaded.update(got)
                log.info("FreeDMR talkgroup list: %d talkgroups", len(got))
                return got
        except Exception as e:                    # noqa: BLE001
            log.warning("FreeDMR talkgroup list not downloaded (%s) - using %s", e, "the saved copy" if cached else "built-in names")
    _downloaded.update(cached)
    return cached


def name(tg):
    tg = int(tg)
    return _downloaded.get(tg) or NAMES.get(tg, "")


def profile(s):
    on = _tgs(s.get("freedmr_tgs"))
    parked = [int(t) for t in (s.get("freedmr_tg_parked") or []) if str(t).isdigit() and int(t) not in on]
    return {"net": "FreeDMR", "id": s.get("bm_id") or "",
            "static": [{"tg": t, "name": name(t), "slot": 0} for t in on],
            "parked": [{"tg": t, "name": name(t)} for t in parked], "auto": None, "dynamic": []}


def all_groups():
    """Every FreeDMR talkgroup as [[id, name], ...]: the downloaded list, with the built-in names filling any gaps."""
    full = dict(NAMES)
    full.update(load_list())
    return [[t, n] for t, n in sorted(full.items())]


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
