"""Public picture gallery: the best satellite picture of each day, the readable WEFAX charts and your station details,
published as a small web site on GitHub Pages (free) so anyone with the link can see it.

AndySDR builds the site itself (index.html + JPEGs + gallery.json) and uploads only the files that changed through
GitHub's REST API - no git needed on the PC.  You create the repository and a token with write access to it once
(see Settings > Public gallery); nothing else is ever uploaded.
"""
import base64
import datetime as dt
import hashlib
import html
import io
import json
import logging
import os
import re
import threading
import time
import urllib.request

import numpy as np

log = logging.getLogger("andysdr.gallery")

PASS_RE = re.compile(r"^lrpt_(\d{8})_(\d{6})_240k(_rx2)?(_merged)?$")
WEFAX_RE = re.compile(r"^wefax_(\d{8})_(\d{6})\.png$")


def _img():
    from PIL import Image           # Pillow ships with AndySDR (SatDump pictures, thumbnails)
    return Image


# ------------------------------------------------------------------ choosing what to show
def fill_fraction(path):
    """How much of a satellite picture has data: share of rows that are not black (lost lines)."""
    im = _img().open(path).convert("L")
    im.thumbnail((400, 400))
    a = np.asarray(im, dtype=np.float32)
    return float(np.mean(a.mean(axis=1) > 12))


def brightness(path):
    im = _img().open(path).convert("L")
    im.thumbnail((200, 200))
    return float(np.asarray(im, dtype=np.float32).mean())


def chart_score(path):
    """How readable a WEFAX chart is: real charts have lines that continue from one scan line to the next, noise does
    not.  0 = noise, 1 = perfect.  Also returns the rows that hold the chart (the rest is noise after the stop)."""
    im = _img().open(path).convert("L")
    a = np.asarray(im, dtype=np.float32) / 255.0
    if a.shape[0] < 40:
        return 0.0, (0, a.shape[0])
    a = a[:, :: max(1, a.shape[1] // 600)]
    c = a - a.mean(axis=1, keepdims=True)
    n = np.sqrt((c ** 2).sum(axis=1)) + 1e-9
    r = (c[1:] * c[:-1]).sum(axis=1) / (n[1:] * n[:-1])            # each row against the next
    k = 15
    sm = np.convolve(r, np.ones(k) / k, mode="same")
    good = sm > 0.35
    if not good.any():
        return float(np.clip(np.median(r), 0, 1)), (0, a.shape[0])
    rows = np.where(good)[0]
    top, bot = int(rows[0]), int(rows[-1]) + 2
    return float(np.clip(np.mean(r[top:bot - 1]), 0, 1)), (top, bot)


def pick_passes(images_dir, days=30, now=None):
    """Best Meteor picture of each day: {date: {...}} with the picture to show and how complete it is."""
    now = now or dt.datetime.now()
    best = {}
    try:
        names = os.listdir(images_dir)
    except OSError:
        return {}
    for name in names:
        m = PASS_RE.match(name)
        if not m:
            continue
        day = dt.datetime.strptime(m.group(1), "%Y%m%d").date()
        if (now.date() - day).days > days:
            continue
        msu = os.path.join(images_dir, name, "MSU-MR")
        cand = [os.path.join(msu, f) for f in ("msu_mr_rgb_MSA_corrected_map.png", "msu_mr_rgb_MCIR_corrected_map.png")]
        cand = [p for p in cand if os.path.isfile(p)]
        if not cand:
            continue
        try:
            msa = cand[0] if "MSA" in cand[0] else None
            pic = msa if msa and brightness(msa) > 35 else cand[-1]          # daylight colour, else the night MCIR
            fill = fill_fraction(pic)
        except Exception:      # noqa: BLE001 - a broken file is simply skipped
            continue
        score = fill + (0.05 if m.group(4) else 0)                        # both receivers merged: a little extra
        key = day.isoformat()
        if key not in best or score > best[key]["score"]:
            best[key] = {"day": key, "time": f"{m.group(2)[:2]}:{m.group(2)[2:4]}", "src": pic, "fill": round(fill, 3),
                         "score": score, "merged": bool(m.group(4)), "kind": "colour" if "MSA" in pic else "night (infrared)",
                         "folder": name}
    return {k: v for k, v in best.items() if v["fill"] >= 0.5}


def pick_charts(images_dir, days=30, min_score=0.45, now=None):
    now = now or dt.datetime.now()
    out = []
    try:
        names = os.listdir(images_dir)
    except OSError:
        return []
    for name in names:
        m = WEFAX_RE.match(name)
        if not m:
            continue
        t = dt.datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S")
        if (now - t).days > days:
            continue
        p = os.path.join(images_dir, name)
        try:
            sc, rows = chart_score(p)
        except Exception:      # noqa: BLE001
            continue
        if sc >= min_score:
            out.append({"src": p, "when": t.strftime("%Y-%m-%d %H:%M"), "score": round(sc, 2), "rows": rows, "name": name})
    return sorted(out, key=lambda x: x["when"], reverse=True)


# ------------------------------------------------------------------ building the site
def jpeg(src, max_px, crop_rows=None, quality=82):
    im = _img().open(src)
    if crop_rows:
        im = im.crop((0, crop_rows[0], im.width, min(im.height, crop_rows[1])))
    im = im.convert("RGB")
    im.thumbnail((max_px, max_px))
    b = io.BytesIO()
    im.save(b, "JPEG", quality=quality, optimize=True)
    return b.getvalue()


PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title>
<style>
:root{{--acc:{accent};--bg:#0d1117;--card:#161b22;--line:#2b3440;--txt:#e6edf3;--mut:#8b96a3}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--txt);font:15px/1.5 system-ui,Segoe UI,Arial,sans-serif}}
header{{padding:28px 20px 18px;border-bottom:3px solid var(--acc);background:linear-gradient(180deg,#161b22,#0d1117)}}
header h1{{margin:0;font-size:28px}}header p{{margin:6px 0 0;color:var(--mut)}}
main{{max-width:1150px;margin:0 auto;padding:18px}}h2{{border-left:4px solid var(--acc);padding-left:10px;margin:26px 0 12px}}
.hero img{{width:100%;border-radius:10px;border:1px solid var(--line)}}.cap{{color:var(--mut);font-size:13px;margin:6px 0 0}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:12px}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:10px;overflow:hidden}}
.card img{{width:100%;display:block;aspect-ratio:4/3;object-fit:cover;cursor:zoom-in}}.card div{{padding:8px 10px;font-size:13px}}
.stats{{display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:10px}}
.stat{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 12px}}.stat b{{display:block;font-size:22px;color:var(--acc)}}
.about{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 16px;white-space:pre-line}}
#zoom{{position:fixed;inset:0;background:rgba(0,0,0,.92);display:none;align-items:center;justify-content:center;cursor:zoom-out;z-index:9}}
#zoom img{{max-width:96vw;max-height:94vh}}footer{{color:var(--mut);font-size:12px;text-align:center;padding:24px}}
</style></head><body>
<header><h1>{title}</h1><p>{subtitle}</p></header>
<main>
{hero}
{days}
{charts}
<h2>Station</h2>
<div class="stats">{stats}</div>
{about}
</main>
<footer>Updated {updated} by AndySDR · satellite pictures decoded with SatDump · base maps in pictures © OpenStreetMap contributors</footer>
<div id="zoom" onclick="this.style.display='none'"><img alt=""></div>
<script>document.querySelectorAll('[data-big]').forEach(function(i){{i.onclick=function(){{var z=document.getElementById('zoom');z.firstChild.src=i.dataset.big;z.style.display='flex';}};}});</script>
</body></html>
"""


def build(images_dir, cfg, station, now=None):
    """-> {path: bytes} for the whole site."""
    now = now or dt.datetime.now()
    days = int(cfg.get("gallery_days") or 30)
    files, esc = {}, html.escape
    passes = sorted(pick_passes(images_dir, days, now).values(), key=lambda x: x["day"], reverse=True)
    charts = pick_charts(images_dir, days, now=now)[: int(cfg.get("gallery_charts") or 12)]
    meta = {"passes": [], "charts": []}
    for p in passes:
        stem = f"img/pass_{p['day']}"
        files[stem + ".jpg"] = jpeg(p["src"], 1600)
        files[stem + "_t.jpg"] = jpeg(p["src"], 500)
        meta["passes"].append({k: p[k] for k in ("day", "time", "fill", "merged", "kind")})
    for c in charts:
        stem = "img/" + c["name"][:-4]
        files[stem + ".jpg"] = jpeg(c["src"], 1800, c["rows"], quality=80)
        files[stem + "_t.jpg"] = jpeg(c["src"], 500, c["rows"])
        meta["charts"].append({"when": c["when"], "score": c["score"], "img": stem + ".jpg"})

    def day_label(d):
        return dt.date.fromisoformat(d).strftime("%a %d %b %Y")
    hero = ""
    if passes:
        p = passes[0]
        hero = (f'<h2>Latest best picture</h2><div class="hero"><img src="img/pass_{p["day"]}.jpg" alt="" '
                f'data-big="img/pass_{p["day"]}.jpg"><p class="cap">{esc(day_label(p["day"]))}, {p["time"]} UTC · Meteor-M LRPT · '
                f'{p["kind"]} · {round(p["fill"] * 100)}% complete{" · both receivers merged" if p["merged"] else ""}</p></div>')
    days_html = ""
    if len(passes) > 1:
        days_html = "<h2>Best picture of each day</h2><div class=\"grid\">" + "".join(
            f'<div class="card"><img loading="lazy" src="img/pass_{p["day"]}_t.jpg" data-big="img/pass_{p["day"]}.jpg" alt="">'
            f'<div><b>{esc(day_label(p["day"]))}</b><br>{p["time"]} UTC · {p["kind"]} · {round(p["fill"] * 100)}%</div></div>'
            for p in passes[1:]) + "</div>"
    charts_html = ""
    if charts:
        charts_html = "<h2>Weather charts (radio fax)</h2><div class=\"grid\">" + "".join(
            f'<div class="card"><img loading="lazy" src="img/{c["name"][:-4]}_t.jpg" data-big="img/{c["name"][:-4]}.jpg" alt="">'
            f'<div><b>{esc(c["when"])}</b> UTC</div></div>' for c in charts) + "</div>"
    st = [(len(passes), "days with a picture")] + [(v, k) for k, v in (station.get("stats") or {}).items()]
    stats = "".join(f'<div class="stat"><b>{esc(str(v))}</b>{esc(str(k))}</div>' for v, k in st)
    lines = [x for x in (station.get("callsign") and f"Callsign: {station['callsign']}",
                         station.get("receivers") and "Receivers: " + station["receivers"],
                         station.get("antennas") and "Antennas: " + station["antennas"]) if x]
    about_txt = (cfg.get("gallery_text") or "").strip()
    about = ""
    if lines or about_txt:
        about = '<h2>About</h2><div class="about">' + esc("\n".join(([about_txt, ""] if about_txt else []) + lines)) + "</div>"
    title = esc(cfg.get("gallery_title") or (station.get("callsign", "") + " weather satellite station").strip())
    sub = esc(cfg.get("gallery_subtitle") or "Pictures received from space on a home radio station")
    accent = cfg.get("gallery_color") or "#4ddb7a"
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", accent):
        accent = "#4ddb7a"
    files["index.html"] = PAGE.format(title=title, subtitle=sub, accent=accent, hero=hero, days=days_html,
                                      charts=charts_html, stats=stats, about=about,
                                      updated=now.strftime("%d %b %Y %H:%M")).encode("utf-8")
    meta["updated"] = now.isoformat(timespec="minutes")
    files["gallery.json"] = json.dumps(meta, indent=1).encode("utf-8")
    return files


# ------------------------------------------------------------------ publishing (GitHub contents API)
def _git_sha(data):
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


class Publisher:
    def __init__(self, repo, token, branch="main", opener=None):
        self.repo, self.token, self.branch = repo, token, branch
        self.open = opener or urllib.request.urlopen

    def _req(self, method, path, body=None):
        req = urllib.request.Request(f"https://api.github.com/repos/{self.repo}/{path}", method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {self.token}", "User-Agent": "AndySDR",
                                              "Accept": "application/vnd.github+json"})
        with self.open(req, timeout=60) as r:
            return json.loads(r.read().decode() or "{}")

    def existing(self):
        """{path: git sha} of what is on GitHub now."""
        try:
            t = self._req("GET", f"git/trees/{self.branch}?recursive=1")
        except urllib.error.HTTPError as e:
            if e.code in (404, 409):          # empty repository
                return {}
            raise
        return {x["path"]: x["sha"] for x in t.get("tree", []) if x.get("type") == "blob"}

    def publish(self, files, keep_prefix="img/"):
        have = self.existing()
        sent = 0
        for path, data in files.items():
            if have.get(path) == _git_sha(data):
                continue
            body = {"message": f"AndySDR gallery: {path}", "content": base64.b64encode(data).decode(), "branch": self.branch}
            if path in have:
                body["sha"] = have[path]
            self._req("PUT", "contents/" + path, body)
            sent += 1
        removed = 0
        for path, sha in have.items():          # pictures that dropped out of the gallery
            if path.startswith(keep_prefix) and path not in files:
                self._req("DELETE", "contents/" + path, {"message": f"AndySDR gallery: remove {path}", "sha": sha,
                                                         "branch": self.branch})
                removed += 1
        return sent, removed


class Gallery:
    """Rebuilds and uploads the site after captures (at most every 20 minutes) and on request."""

    def __init__(self, settings, images_dir, station_fn, on_event=None):
        self.s, self.images, self.station_fn = settings, images_dir, station_fn
        self.on_event = on_event or (lambda *a: None)
        self.busy = False
        self.last = 0.0
        self.status = ""

    def enabled(self):
        return bool(self.s.get("gallery_on") and self.s.get("gallery_repo") and self.s.get("gallery_token"))

    def url(self):
        repo = str(self.s.get("gallery_repo") or "")
        if "/" not in repo:
            return ""
        owner, name = repo.split("/", 1)
        return f"https://{owner.lower()}.github.io/{name}/" if name.lower() != f"{owner.lower()}.github.io" else f"https://{name}/"

    def poke(self, force=False):
        if self.busy or not self.enabled() or (not force and time.time() - self.last < 1200):
            return False
        self.busy = True
        threading.Thread(target=self._run, daemon=True, name="gallery").start()
        return True

    def _run(self):
        try:
            files = build(self.images, self.s, self.station_fn())
            sent, removed = Publisher(str(self.s["gallery_repo"]), str(self.s["gallery_token"])).publish(files)
            self.status = f"Published {time.strftime('%H:%M')} - {sent} file(s) updated, {removed} removed"
            log.info("gallery: %s", self.status)
            self.on_event("info", f"Gallery updated: {self.url()}")
        except Exception as e:      # noqa: BLE001
            self.status = f"Could not publish: {e}"
            log.warning("gallery: %s", self.status)
            self.on_event("warn", f"Gallery: {self.status}")
        finally:
            self.last = time.time()
            self.busy = False
