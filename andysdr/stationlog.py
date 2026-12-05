"""Daily spreadsheet of stations heard on FT8 / FT4 / WSPR: one CSV per UTC day (stations_YYYY-MM-DD.csv), one row per
station per band, opened straight into Excel.  Rewritten at most once a minute, so it is always nearly up to date.
"""
import csv
import os
import threading
import time

from .propagation import band_of

HEAD = ["First heard (UTC)", "Last heard (UTC)", "Mode", "Band", "Callsign", "Locator", "Country", "Distance (km)",
        "Bearing", "Best signal (dB)", "Power (dBm)", "Times heard", "Frequency (MHz)"]


def default_folder():
    return os.path.join(os.path.expanduser("~"), "Documents", "AndySDR stations")


class StationLog:
    def __init__(self, folder_fn=default_folder):
        self.folder_fn = folder_fn
        self.lock = threading.Lock()
        self.day = None
        self.rows = {}
        self.dirty = 0.0

    def add(self, m, now=None):
        call, rf = m.get("call"), m.get("rf")
        band = band_of(rf)
        if not call or not band:
            return
        now = now or time.time()
        day, hhmm = time.strftime("%Y-%m-%d", time.gmtime(now)), time.strftime("%H:%M:%S", time.gmtime(now))
        mode = m.get("proto") or "FT8"
        with self.lock:
            if day != self.day:
                self._write()
                self.day, self.rows = day, {}
            k = (call, band, mode)
            r = self.rows.get(k)
            snr = m.get("snr") if m.get("snr") is not None else m.get("score")
            if r is None:
                r = self.rows[k] = {"first": hhmm, "n": 0, "best": None}
            r.update(last=hhmm, n=r["n"] + 1, rf=rf)
            for f in ("grid", "country", "km", "bearing", "dbm"):
                if m.get(f) not in (None, "", "RR73"):
                    r[f] = m.get(f)
            try:
                if snr is not None and (r["best"] is None or float(snr) > r["best"]):
                    r["best"] = float(snr)
            except (TypeError, ValueError):
                pass
            self.dirty = self.dirty or now
        if now - self.dirty >= 60:
            self.save()

    def save(self):
        with self.lock:
            self._write()

    def _write(self):
        if not self.day or not self.rows or not self.dirty:
            return
        folder = self.folder_fn() or default_folder()
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, f"stations_{self.day}.csv")
        tmp = path + ".tmp"
        try:
            with open(tmp, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(HEAD)
                for (call, band, mode), r in sorted(self.rows.items(), key=lambda kv: kv[1]["first"]):
                    w.writerow([f"{self.day} {r['first']}", f"{self.day} {r['last']}", mode, band, call, r.get("grid", ""),
                                r.get("country", ""), r.get("km", ""), r.get("bearing", ""),
                                "" if r["best"] is None else round(r["best"], 1), r.get("dbm", ""), r["n"],
                                f"{r['rf'] / 1e6:.6f}" if r.get("rf") else ""])
            os.replace(tmp, path)          # fails if Excel has the file open: try again next minute
            self.dirty = 0.0
        except OSError:
            pass
