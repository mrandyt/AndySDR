"""Phone alerts through ntfy (https://ntfy.sh): the same alerts the AndySDR Remote app gets, sent as ordinary push
notifications to the free ntfy app on a phone - no AndySDR app needed on the phone.

  1. Install the ntfy app (Android / iPhone) and subscribe to your private topic name.
  2. In AndySDR, Settings, switch ntfy on and type the same topic name.

The topic name is the only secret on the public ntfy.sh server, so AndySDR suggests a long random one.
Sending happens on its own thread, so a slow or missing internet connection never holds up the radio.
"""
import json
import logging
import queue
import re
import secrets
import threading
import urllib.request

log = logging.getLogger("andysdr.ntfy")

DEFAULT_SERVER = "https://ntfy.sh"
TOPIC_RE = re.compile(r"^[A-Za-z0-9_-]{3,64}$")
# ntfy priority 1 (min) .. 5 (urgent) and a small icon (ntfy turns tag names into emoji) for each kind of alert
STYLE = {
    "emergency": (5, "rotating_light"), "watch": (4, "bust_in_silhouette"), "pager": (4, "pager"),
    "priority": (4, "star"), "hfreport": (3, "bar_chart"), "capture": (3, "satellite"), "pass": (3, "camera"), "test": (3, "white_check_mark"),
}


def new_topic():
    return "andysdr-" + secrets.token_urlsafe(12).replace("-", "x").replace("_", "y")


def clean_topic(v):
    t = str(v or "").strip()
    return t if TOPIC_RE.match(t) else ""


def clean_server(v):
    s = str(v or "").strip().rstrip("/")
    return s if re.match(r"^https?://[^/\s]+$", s) else DEFAULT_SERVER


def build(item, topic):
    """The JSON that ntfy expects for one alert."""
    prio, tag = STYLE.get(item.get("kind"), (3, "radio"))
    return {"topic": topic, "title": str(item.get("title") or "AndySDR")[:80], "message": str(item.get("text") or "")[:300],
            "priority": prio, "tags": [tag]}


class Ntfy:
    def __init__(self, settings, opener=None):
        self.s = settings
        self.opener = opener or urllib.request.urlopen
        self.q = queue.Queue(maxsize=50)
        self.sent = 0
        self.last_error = ""
        self._t = None

    def wanted(self, item):
        """Is this alert switched on for ntfy?  Uses the same per-kind switches as the phone app."""
        if not self.s.get("ntfy_enabled") or not clean_topic(self.s.get("ntfy_topic")):
            return False
        kind = item.get("kind")
        if kind == "test":
            return True
        v = self.s.get("alert_" + str(kind), True)
        return True if v is None else bool(v)

    def send(self, item):
        """Queue an alert (returns at once).  Does nothing if ntfy is off or the topic is not valid."""
        if not self.wanted(item):
            return False
        try:
            # topic and server are taken now, so a settings change a moment later cannot redirect an alert already queued
            self.q.put_nowait((dict(item), clean_topic(self.s.get("ntfy_topic")), clean_server(self.s.get("ntfy_server"))))
        except queue.Full:
            return False
        if self._t is None or not self._t.is_alive():
            self._t = threading.Thread(target=self._run, name="ntfy", daemon=True)
            self._t.start()
        return True

    def _run(self):
        while True:
            try:
                item, topic, server = self.q.get(timeout=30)
            except queue.Empty:
                return
            self._post(item, topic, server)

    def _post(self, item, topic, server):
        body = json.dumps(build(item, topic)).encode("utf-8")
        req = urllib.request.Request(server, data=body, method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": "AndySDR (phone alerts)"})
        try:
            with self.opener(req, timeout=10) as r:
                r.read(256)
            self.sent += 1
            self.last_error = ""
        except Exception as e:      # noqa: BLE001
            self.last_error = f"{type(e).__name__}: {e}"
            log.warning("ntfy: could not send an alert (%s)", self.last_error)

    def status(self):
        return {"enabled": bool(self.s.get("ntfy_enabled")), "sent": self.sent, "error": self.last_error}
