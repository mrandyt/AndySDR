"""BrandMeister static talkgroups through API v2: right paths, the key goes in a Bearer header, clear errors."""
import os, sys, json, io, urllib.error
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from andysdr.bmapi import BmApi, BmApiError
ok = True
def check(n, c, extra=""):
    global ok
    print(("PASS " if c else "FAIL ") + n + ("" if c else " " + str(extra))); ok = ok and c

calls = []
static = [{"talkgroup": 2350, "slot": 0}, {"talkgroup": 91, "slot": 0}]
class R:
    def __init__(self, b): self.b = b
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def read(self): return self.b
def fake(req, timeout=0):
    body = json.loads(req.data.decode()) if req.data else None
    calls.append((req.get_method(), req.full_url, req.get_header("Authorization"), body))
    p = req.full_url.split("/v2", 1)[1]
    if p.endswith("/profile"):
        return R(json.dumps({"staticSubscriptions": static, "dynamicSubscriptions": [], "autoStatic": 0}).encode())
    if p.startswith("/talkgroup/"):
        return R(json.dumps({"ID": 1, "Name": {"2350": "UK Calling", "91": "World-wide", "23575": "Salop"}.get(p.split("/")[-1], "")}).encode())
    if req.get_method() == "POST":
        if req.get_header("Authorization") != "Bearer KEY123":
            raise urllib.error.HTTPError(req.full_url, 401, "no", {}, io.BytesIO(b""))
        static.append({"talkgroup": body["group"], "slot": body["slot"]}); return R(b"")
    if req.get_method() == "DELETE":
        _, _, _, _, slot, tg = p.split("/")
        static[:] = [s for s in static if not (s["talkgroup"] == int(tg) and s["slot"] == int(slot))]; return R(b"")
    raise urllib.error.HTTPError(req.full_url, 404, "no", {}, io.BytesIO(b""))

s = {"bm_device_id": "234123401", "bm_api_key": "KEY123"}
api = BmApi(s, opener=fake)
p = api.profile()
check("lists static talkgroups with names", [(x["tg"], x["name"]) for x in p["static"]] == [(2350, "UK Calling"), (91, "World-wide")], p)
check("reading the profile needs no key", calls[0][2] is None and calls[0][1].endswith("/v2/device/234123401/profile"))
api.add(23575)
post = [c for c in calls if c[0] == "POST"][0]
check("add posts to /device/{id}/talkgroup with a Bearer key", post[1].endswith("/v2/device/234123401/talkgroup") and post[2] == "Bearer KEY123")
check("add sends 'group' (what the live API reads) and 'talkgroup'", post[3] == {"slot": 0, "group": 23575, "talkgroup": 23575})
api.remove(91, 0)
dl = [c for c in calls if c[0] == "DELETE"][0]
check("remove deletes /device/{id}/talkgroup/{slot}/{tg}", dl[1].endswith("/v2/device/234123401/talkgroup/0/91"))
check("the list follows the changes", [x["tg"] for x in api.profile()["static"]] == [2350, 23575])
bad = BmApi({"bm_device_id": "234123401", "bm_api_key": "WRONG"}, opener=fake)
try:
    bad.add(2351); check("a wrong key is reported", False)
except BmApiError as e:
    check("a wrong key is reported", "refused the API key" in str(e), e)
try:
    BmApi({"bm_device_id": "234123401"}, opener=fake).add(2351); check("no key: clear message", False)
except BmApiError as e:
    check("no key: clear message", "API key" in str(e))
try:
    BmApi({"bm_api_key": "K"}, opener=fake).profile(); check("no hotspot ID: clear message", False)
except BmApiError as e:
    check("no hotspot ID: clear message", "hotspot ID" in str(e))
check("falls back to the listener's ID", BmApi({"bm_id": "234567801"}).device_id() == 234567801)
print("ALL PASS" if ok else "SOME FAILED")
