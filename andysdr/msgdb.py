"""Message history: everything AndySDR decodes, in one searchable list that survives restarts.

Pager messages, aircraft text (ACARS / VDL2 / Inmarsat), digital voice callers (Last heard), MeshCore messages,
sensors and radiosondes go into one SQLite file (data folder/messages.db).  A row that is still changing (a call in
progress, a sonde still flying) is updated in place, using its key.  Kept for KEEP_DAYS days.
"""
import json
import logging
import os
import sqlite3
import threading
import time

from .quietlog import swallowed

log = logging.getLogger("andysdr.msgdb")

KEEP_DAYS = 90
KINDS = {"pager": "Pager", "acars": "Aircraft text", "heard": "Digital voice", "mesh_msg": "MeshCore",
         "ism": "Sensor", "sonde": "Radiosonde", "ft8": "FT8", "navtex": "NAVTEX", "stdc": "Inmarsat-C"}


def _s(v):
    return "" if v is None else str(v)


def summarise(kind, d):
    """(who, to, text, freq, key) for one event, or None to skip it."""
    if not isinstance(d, dict):
        return None
    f = int(d.get("freq") or 0)
    if kind == "pager":
        return _s(d.get("capcode")), _s(d.get("proto")), _s(d.get("text")), f, None
    if kind == "acars":
        who = " ".join(x for x in (_s(d.get("reg")), _s(d.get("flight"))) if x)
        to = " ".join(x for x in (_s(d.get("label")), _s(d.get("label_name"))) if x)
        return who, to, _s(d.get("text")), f, None
    if kind == "heard":
        who = " ".join(x for x in (_s(d.get("call")) or _s(d.get("src")), _s(d.get("name"))) if x)
        to = ("TG " if d.get("kind") == "group" and not isinstance(d.get("src"), str) else "") + _s(d.get("tgt"))
        to += (" " + _s(d.get("tgname"))) if d.get("tgname") else ""
        text = f"{_s(d.get('proto'))} · {int(d.get('secs') or 0)} s" + (f" · {d['place']}" if d.get("place") else "") + \
            (" · ENCRYPTED" if d.get("enc") else "") + (" · EMERGENCY" if d.get("emerg") else "")
        key = f"heard:{d.get('proto')}:{d.get('src')}:{d.get('tgt')}:{d.get('first')}"
        return who, to, text, f, key
    if kind == "mesh_msg":
        who = _s(d.get("from") or d.get("name") or d.get("sender"))
        return who, _s(d.get("channel") or d.get("to")), _s(d.get("text")), f, None
    if kind == "sonde":
        text = f"{_s(d.get('type'))} alt {d.get('alt')} m at {d.get('lat')}, {d.get('lon')}"
        return _s(d.get("id")), "", text, f, f"sonde:{d.get('id')}:{d.get('first')}"
    if kind == "ism":
        who = " ".join(x for x in (_s(d.get("model")), _s(d.get("id"))) if x)
        skip = {"model", "id", "time", "freq", "ts", "t", "date", "mic", "mod"}
        text = ", ".join(f"{k}={v}" for k, v in d.items() if k not in skip and not isinstance(v, (dict, list)))[:300]
        return who, "", text, f, None
    if kind == "seltone":
        return _s(d.get("type")), "", _s(d.get("text")), f, None
    if kind in ("meteor", "mpt1327", "rds", "cubesat", "navtex", "stdc"):
        return _s(d.get("who")), _s(d.get("to")), _s(d.get("text")), f, d.get("key")
    if kind == "ft8":
        return _s(d.get("call") or ""), "", _s(d.get("text") or d.get("msg")), f, None
    return None


class MsgDb:
    def __init__(self, path, clock=time.time):
        self.path, self.clock = path, clock
        self._lock = threading.Lock()
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("""CREATE TABLE IF NOT EXISTS msgs (id INTEGER PRIMARY KEY, ts REAL, kind TEXT, freq INTEGER,
                           who TEXT, dest TEXT, text TEXT, extra TEXT, ukey TEXT UNIQUE)""")
        self.db.execute("CREATE INDEX IF NOT EXISTS msgs_ts ON msgs(ts)")
        self.db.execute("DELETE FROM msgs WHERE ts < ?", (clock() - KEEP_DAYS * 86400,))
        self.db.commit()
        self._pending = 0

    def on_event(self, kind, payload):
        """Engine listener: keeps the kinds it knows, ignores the rest."""
        if kind not in KINDS:
            return
        try:
            s = summarise(kind, payload)
            if s:
                self.add(kind, *s, extra=payload)
        except Exception:      # noqa: BLE001
            swallowed(log, "msgdb:event")

    def add(self, kind, who, dest, text, freq, key=None, extra=None, ts=None):
        ts = self.clock() if ts is None else ts
        ex = json.dumps(extra, default=str)[:4000] if extra is not None else ""
        with self._lock:
            if key:
                cur = self.db.execute("UPDATE msgs SET who=?, dest=?, text=?, freq=?, extra=? WHERE ukey=?",
                                      (who, dest, text, freq, ex, key))
                if cur.rowcount:
                    self._commit()
                    return
            self.db.execute("INSERT INTO msgs (ts, kind, freq, who, dest, text, extra, ukey) VALUES (?,?,?,?,?,?,?,?)",
                            (ts, kind, freq, who, dest, text, ex, key))
            self._commit()

    def _commit(self):
        self._pending += 1
        if self._pending >= 20:
            self.flush_locked()

    def flush_locked(self):
        self._pending = 0
        self.db.commit()

    def flush(self):
        with self._lock:
            self.flush_locked()

    def search(self, q="", kind="", days=7, limit=500):
        """Newest first.  q matches caller, destination or text (any case); several words must all match."""
        sql, args = "SELECT ts, kind, freq, who, dest, text FROM msgs WHERE ts >= ?", [self.clock() - float(days or 7) * 86400]
        if kind in KINDS:
            sql += " AND kind = ?"
            args.append(kind)
        for word in str(q or "").split()[:6]:
            sql += " AND (who LIKE ? OR dest LIKE ? OR text LIKE ? OR CAST(freq AS TEXT) LIKE ?)"
            w = f"%{word}%"
            args += [w, w, w, w]
        sql += " ORDER BY ts DESC LIMIT ?"
        args.append(max(1, min(5000, int(limit or 500))))
        with self._lock:
            self.flush_locked()
            rows = self.db.execute(sql, args).fetchall()
        return [{"ts": r[0], "kind": r[1], "label": KINDS.get(r[1], r[1]), "freq": r[2], "who": r[3], "to": r[4],
                 "text": r[5]} for r in rows]

    def counts(self, days=7):
        with self._lock:
            self.flush_locked()
            rows = self.db.execute("SELECT kind, COUNT(*) FROM msgs WHERE ts >= ? GROUP BY kind",
                                   (self.clock() - days * 86400,)).fetchall()
        return {k: n for k, n in rows}

    def clear(self):
        with self._lock:
            self.db.execute("DELETE FROM msgs")
            self.db.commit()
