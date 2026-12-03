"""Which weather balloons are up near you right now, from SondeHub (the amateur radiosonde tracking network).

The balloon hunter tries these frequencies first, so it does not depend on spotting a weak signal on the
waterfall.  Only balloons heard by someone in the last few minutes and still in the air are returned.
"""
import datetime as dt
import json
import logging
import math
import urllib.request

log = logging.getLogger("andysdr.sondehub")

URL = "https://api.v2.sondehub.org/sondes?lat={lat:.3f}&lon={lon:.3f}&distance={m:d}&last={last:d}"


def _km(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(a))


def parse(data, lat, lon, now=None, fresh_s=300, min_alt=150.0):
    """SondeHub /sondes JSON -> [{"freq" Hz, "serial", "km", "alt" m, "climb" m/s}], nearest first."""
    now = now or dt.datetime.now(dt.timezone.utc)
    out = []
    for serial, r in (data or {}).items():
        try:
            t = dt.datetime.fromisoformat(str(r["datetime"]).replace("Z", "+00:00"))
            if (now - t).total_seconds() > fresh_s:
                continue
            alt = float(r.get("alt") or 0)
            if alt < min_alt:                       # landed (or about to): out of reach of a discone
                continue
            f = float(r.get("tx_frequency") or r.get("frequency"))
            lat2, lon2 = float(r["lat"]), float(r["lon"])
            y = math.sin(math.radians(lon2 - lon)) * math.cos(math.radians(lat2))
            x = (math.cos(math.radians(lat)) * math.sin(math.radians(lat2))
                 - math.sin(math.radians(lat)) * math.cos(math.radians(lat2)) * math.cos(math.radians(lon2 - lon)))

            def num(k, nd=1):
                try:
                    return round(float(r[k]), nd) if r.get(k) is not None else None
                except (TypeError, ValueError):
                    return None
            out.append({"freq": int(round(f * 1e6 / 1e3) * 1e3), "serial": str(r.get("serial") or serial),
                        "km": round(_km(lat, lon, lat2, lon2), 1), "alt": round(alt),
                        "bearing": round((math.degrees(math.atan2(y, x)) + 360) % 360),
                        "climb": round(float(r.get("vel_v") or 0), 1), "lat": round(lat2, 5), "lon": round(lon2, 5),
                        "temp": num("temp"), "humidity": num("humidity", 0), "pressure": num("pressure"),
                        "speed": num("vel_h"), "heading": num("heading", 0), "type": str(r.get("subtype") or r.get("type") or ""),
                        "age": round((now - t).total_seconds()), "by": str(r.get("uploader_callsign") or "")})
        except (KeyError, TypeError, ValueError):
            continue
    return sorted(out, key=lambda x: x["km"])


def fetch(lat, lon, radius_km=350, timeout=10):
    try:
        req = urllib.request.Request(URL.format(lat=lat, lon=lon, m=int(radius_km * 1000), last=600),
                                     headers={"User-Agent": "AndySDR"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return parse(json.loads(r.read().decode("utf-8", "replace")), lat, lon)
    except Exception as e:      # noqa: BLE001 - no internet: the hunter just scans as before
        log.info("SondeHub not reachable: %s", e)
        return None
