import os, sys, json, time, threading
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from andysdr import ntfy
ok = True
def check(n, c):
    global ok
    print("PASS" if c else "FAIL", n); ok = ok and c

class Resp:
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def read(self, n=0): return b"{}"
got = []
def fake(req, timeout=0):
    got.append((req.full_url, json.loads(req.data.decode()), req.get_header("Content-type")))
    return Resp()

s = {"ntfy_enabled": True, "ntfy_topic": "andysdr-abc123", "ntfy_server": "https://ntfy.sh"}
n = ntfy.Ntfy(s, opener=fake)
check("emergency is sent urgent", n.send({"kind": "emergency", "title": "Squawk 7700", "text": "G-ABCD general emergency"}))
check("a test is always allowed", n.send({"kind": "test", "title": "t", "text": "x"}))
s["alert_pager"] = False
check("a switched-off kind is not sent", not n.send({"kind": "pager", "title": "p", "text": "x"}))
s["ntfy_enabled"] = False
check("off means nothing is sent", not n.send({"kind": "emergency", "title": "e", "text": "x"}))
s["ntfy_enabled"] = True; s["ntfy_topic"] = "bad topic!"
check("an invalid topic is not used", not n.send({"kind": "emergency", "title": "e", "text": "x"}))
for _ in range(50):
    if len(got) >= 2: break
    time.sleep(0.05)
check("two messages posted", len(got) == 2)
url, body, ct = got[0]
check("posted as JSON to the server", url == "https://ntfy.sh" and ct == "application/json" and body["topic"] == "andysdr-abc123")
check("emergency gets priority 5 and an icon", body["priority"] == 5 and body["tags"] == ["rotating_light"] and "7700" in body["title"])
check("topic suggestions are valid and long", ntfy.clean_topic(ntfy.new_topic()) != "" and len(ntfy.new_topic()) > 20)
check("server must look like a web address", ntfy.clean_server("javascript:x") == ntfy.DEFAULT_SERVER and ntfy.clean_server("http://192.168.1.5:8080/") == "http://192.168.1.5:8080")
def boom(req, timeout=0): raise OSError("offline")
n2 = ntfy.Ntfy({"ntfy_enabled": True, "ntfy_topic": "andysdr-abc123"}, opener=boom)
n2.send({"kind": "emergency", "title": "e", "text": "x"})
for _ in range(50):
    if n2.last_error: break
    time.sleep(0.05)
check("a failing connection is recorded, never raised", "offline" in n2.last_error)
print("ALL PASS" if ok else "SOME FAILED")
