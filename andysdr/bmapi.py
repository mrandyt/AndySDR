"""Change a hotspot's BrandMeister static talkgroups from inside AndySDR (BrandMeister API v2).

You make an API key once in BrandMeister SelfCare (Profile settings > API keys) and paste it into AndySDR.
It is kept in AndySDR's settings on this PC only and is never sent to other screens.  AndySDR then lists the
hotspot's static talkgroups and adds or removes them, the same as the SelfCare page does.  Nothing is transmitted.

Calls used (https://api.brandmeister.network/v2):
  GET    /device/{id}/profile                 static, dynamic and auto-static subscriptions
  POST   /device/{id}/talkgroup               {"slot": s, "group": tg}  (the live API reads "group"; "talkgroup" is
                                              also sent, as the published spec names it that)
  DELETE /device/{id}/talkgroup/{slot}/{tg}
  GET    /talkgroup/{tg}                      the talkgroup's name
A simplex hotspot keeps its talkgroups on slot 0.
"""
import json
import logging
import os
import time
import urllib.error
import urllib.request

log = logging.getLogger("andysdr.bmapi")

BASE = "https://api.brandmeister.network/v2"
UA = "AndySDR (BrandMeister talkgroups)"


class BmApiError(Exception):
    pass


def _clean_id(v):
    s = "".join(ch for ch in str(v or "") if ch.isdigit())
    return int(s) if s else 0


class BmApi:
    def __init__(self, settings, opener=None):
        self.s = settings
        self.opener = opener or urllib.request.urlopen
        self._names = {}

    # ------------------------------------------------------------------ plumbing
    def device_id(self):
        return _clean_id(self.s.get("bm_device_id") or self.s.get("bm_id"))

    def _req(self, method, path, body=None, auth=True):
        headers = {"User-Agent": UA, "Accept": "application/json"}
        if auth:
            key = str(self.s.get("bm_api_key") or "").strip()
            if not key:
                raise BmApiError("Paste your BrandMeister API key in Settings first")
            headers["Authorization"] = "Bearer " + key
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(BASE + path, data=data, method=method, headers=headers)
        try:
            with self.opener(req, timeout=12) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise BmApiError("BrandMeister refused the API key (it may be wrong, expired, or not for this "
                                 "hotspot's owner)") from None
            if e.code == 404:
                raise BmApiError(f"BrandMeister does not know hotspot {self.device_id()} - check the ID") from None
            raise BmApiError(f"BrandMeister answered {e.code}") from None
        except OSError as e:
            raise BmApiError(f"Could not reach BrandMeister: {e}") from None
        if not raw:
            return None
        try:
            return json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            return None

    # ------------------------------------------------------------------ public
    def name(self, tg):
        tg = int(tg)
        if tg not in self._names:
            try:
                d = self._req("GET", f"/talkgroup/{tg}", auth=False) or {}
                self._names[tg] = str(d.get("Name") or d.get("name") or "")[:40]
            except BmApiError:
                self._names[tg] = ""
        return self._names[tg]

    def profile(self, names=True):
        """{"id", "static": [{"tg", "slot", "name"}], "dynamic": [...], "auto": tg or None}."""
        did = self.device_id()
        if not did:
            raise BmApiError("Type the hotspot ID (as shown in BrandMeister SelfCare) first")
        p = self._req("GET", f"/device/{did}/profile", auth=False) or {}

        def subs(key):
            out = []
            for x in p.get(key) or []:
                try:
                    tg, slot = int(x.get("talkgroup")), int(x.get("slot", 0))
                except (TypeError, ValueError):
                    continue
                out.append({"tg": tg, "slot": slot, "name": self.name(tg) if names else ""})
            return out
        auto = p.get("autoStatic")
        try:
            auto = int(auto) if auto not in (None, "", 0, "0") else None
        except (TypeError, ValueError):
            auto = None
        return {"id": did, "static": subs("staticSubscriptions"), "dynamic": subs("dynamicSubscriptions"), "auto": auto}

    def all_groups(self, max_age=24 * 3600):
        """Every BrandMeister talkgroup as [[id, name], ...] sorted by number.  Kept for a day in the data folder."""
        from .config import data_dir
        path = os.path.join(data_dir(), "bm_talkgroups.json")
        try:
            if time.time() - os.path.getmtime(path) < max_age:
                with open(path, encoding="utf-8") as fh:
                    return json.load(fh)
        except (OSError, ValueError):
            pass
        d = self._req("GET", "/talkgroup", auth=False)
        out = []
        if isinstance(d, dict):
            for k, v in d.items():
                try:
                    out.append([int(k), str(v)[:60]])
                except (TypeError, ValueError):
                    continue
        elif isinstance(d, list):
            for x in d:
                try:
                    out.append([int(x.get("ID") or x.get("id")), str(x.get("Name") or x.get("name") or "")[:60]])
                except (TypeError, ValueError, AttributeError):
                    continue
        out.sort()
        if out:
            self._names.update({k: v for k, v in out})
            try:
                with open(path, "w", encoding="utf-8") as fh:
                    json.dump(out, fh)
            except OSError:
                pass
        return out

    def _slot(self, slot):
        try:
            s = int(slot)
        except (TypeError, ValueError):
            s = 0
        return s if s in (0, 1, 2) else 0

    def add(self, tg, slot=0):
        tg, slot = int(tg), self._slot(slot)
        if not 1 <= tg <= 9999999:
            raise BmApiError("That is not a talkgroup number")
        self._req("POST", f"/device/{self.device_id()}/talkgroup", {"slot": slot, "group": tg, "talkgroup": tg})
        log.info("BrandMeister: added static TG %d slot %d on %d", tg, slot, self.device_id())

    def remove(self, tg, slot=0):
        tg, slot = int(tg), self._slot(slot)
        self._req("DELETE", f"/device/{self.device_id()}/talkgroup/{slot}/{tg}")
        log.info("BrandMeister: removed static TG %d slot %d on %d", tg, slot, self.device_id())
