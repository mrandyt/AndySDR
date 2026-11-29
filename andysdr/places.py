"""Names for positions: turns a latitude/longitude into words such as 'near Chester' or '45 mi NE of Aberdeen'.

A short built-in list of towns, airports and sea-crossing points around the UK, Ireland and the North Atlantic
(where the aircraft heard on ACARS are), so it works with no internet.  The nearest one wins.
"""
import math

# (name, lat, lon)
PLACES = [
    # England
    ("London", 51.51, -0.13), ("Heathrow", 51.47, -0.45), ("Gatwick", 51.15, -0.19), ("Stansted", 51.89, 0.24),
    ("Luton", 51.88, -0.37), ("Birmingham", 52.49, -1.89), ("Coventry", 52.41, -1.51), ("Wolverhampton", 52.59, -2.13),
    ("Telford", 52.68, -2.45), ("Shrewsbury", 52.71, -2.75), ("Stoke-on-Trent", 53.00, -2.18), ("Stafford", 52.81, -2.12),
    ("Worcester", 52.19, -2.22), ("Hereford", 52.06, -2.72), ("Gloucester", 51.86, -2.24), ("Oxford", 51.75, -1.26),
    ("Cambridge", 52.21, 0.12), ("Norwich", 52.63, 1.30), ("Peterborough", 52.57, -0.24), ("Leicester", 52.64, -1.13),
    ("Nottingham", 52.95, -1.15), ("East Midlands", 52.83, -1.33), ("Derby", 52.92, -1.48), ("Sheffield", 53.38, -1.47),
    ("Leeds", 53.80, -1.55), ("Bradford", 53.80, -1.75), ("Hull", 53.74, -0.33), ("York", 53.96, -1.08),
    ("Manchester", 53.48, -2.24), ("Liverpool", 53.41, -2.98), ("Chester", 53.19, -2.89), ("Preston", 53.76, -2.70),
    ("Blackpool", 53.82, -3.05), ("Lancaster", 54.05, -2.80), ("Carlisle", 54.89, -2.93), ("Newcastle", 54.98, -1.62),
    ("Durham", 54.78, -1.57), ("Middlesbrough", 54.57, -1.23), ("Lincoln", 53.23, -0.54), ("Northampton", 52.24, -0.90),
    ("Milton Keynes", 52.04, -0.76), ("Reading", 51.45, -0.97), ("Southampton", 50.90, -1.40), ("Portsmouth", 50.82, -1.09),
    ("Brighton", 50.82, -0.14), ("Dover", 51.13, 1.31), ("Canterbury", 51.28, 1.08), ("Ipswich", 52.06, 1.16),
    ("Bournemouth", 50.72, -1.88), ("Salisbury", 51.07, -1.80), ("Bath", 51.38, -2.36), ("Bristol", 51.45, -2.59),
    ("Exeter", 50.72, -3.53), ("Plymouth", 50.38, -4.14), ("Newquay", 50.42, -5.07), ("Land's End", 50.07, -5.71),
    ("Isle of Wight", 50.67, -1.30), ("Channel Islands", 49.20, -2.13), ("Lake District", 54.45, -3.05),
    # Wales
    ("Cardiff", 51.48, -3.18), ("Swansea", 51.62, -3.94), ("Aberystwyth", 52.41, -4.08), ("Anglesey", 53.28, -4.40),
    ("Snowdonia", 53.07, -3.95), ("Pembroke", 51.68, -4.92),
    # Scotland
    ("Edinburgh", 55.95, -3.19), ("Glasgow", 55.86, -4.25), ("Prestwick", 55.51, -4.59), ("Aberdeen", 57.15, -2.09),
    ("Inverness", 57.48, -4.22), ("Dundee", 56.46, -2.97), ("Stirling", 56.12, -3.94), ("Oban", 56.41, -5.47),
    ("Stornoway", 58.21, -6.39), ("Wick", 58.44, -3.09), ("Kirkwall", 58.98, -2.96), ("Sumburgh (Shetland)", 59.88, -1.30),
    ("Isle of Skye", 57.30, -6.30),
    # Northern Ireland and Ireland
    ("Belfast", 54.60, -5.93), ("Londonderry", 55.00, -7.32), ("Dublin", 53.35, -6.26), ("Cork", 51.90, -8.47),
    ("Shannon", 52.70, -8.92), ("Galway", 53.27, -9.05), ("Knock", 53.91, -8.82), ("Isle of Man", 54.15, -4.48),
    # Near Europe
    ("Amsterdam", 52.37, 4.90), ("Brussels", 50.85, 4.35), ("Paris", 48.86, 2.35), ("Lille", 50.63, 3.06),
    ("Rotterdam", 51.92, 4.48), ("Frankfurt", 50.11, 8.68), ("Hamburg", 53.55, 9.99), ("Copenhagen", 55.68, 12.57),
    ("Oslo", 59.91, 10.75), ("Bergen", 60.39, 5.32), ("Stavanger", 58.97, 5.73), ("Brest (France)", 48.39, -4.49),
    ("Bordeaux", 44.84, -0.58), ("Madrid", 40.42, -3.70), ("Lisbon", 38.72, -9.14), ("Santiago de Compostela", 42.88, -8.54),
    ("Bilbao", 43.26, -2.93), ("Zurich", 47.38, 8.54), ("Munich", 48.14, 11.58), ("Rome", 41.90, 12.50),
    ("Barcelona", 41.39, 2.17), ("Vienna", 48.21, 16.37),
    # North Atlantic crossings
    ("Reykjavik", 64.15, -21.94), ("Keflavik", 63.99, -22.62), ("Faroe Islands", 62.01, -6.77), ("Shetland", 60.15, -1.15),
    ("Rockall", 57.60, -13.69), ("Azores", 38.72, -27.22), ("Gander", 48.95, -54.57), ("St John's (Newfoundland)", 47.56, -52.71),
    ("Halifax", 44.65, -63.58), ("Greenland (Narsarsuaq)", 61.16, -45.43), ("Madeira", 32.65, -16.91), ("Canary Islands", 28.29, -16.63),
]

_DIRS = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]


def distance_mi(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 3958.8 * 2 * math.asin(min(1.0, math.sqrt(a)))


def bearing(lat1, lon1, lat2, lon2):
    p1, p2, dl = math.radians(lat1), math.radians(lat2), math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def compass(deg):
    return _DIRS[int((deg % 360) / 22.5 + 0.5) % 16]


def nearest(lat, lon):
    """(name, miles, bearing from that place to the point) of the closest listed place."""
    best = min(PLACES, key=lambda p: distance_mi(lat, lon, p[1], p[2]))
    return best[0], distance_mi(best[1], best[2], lat, lon), bearing(best[1], best[2], lat, lon)


def describe(lat, lon, near=None):
    """Words for a position: 'near Chester', '45 mi NE of Aberdeen', plus '52 mi NW of you' when `near`
    (the receiver's latitude, longitude) is known.  Returns '' if the position is not usable."""
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        return ""
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return ""
    name, mi, brg = nearest(lat, lon)
    where = f"near {name}" if mi < 12 else f"{round(mi / 5) * 5 if mi >= 25 else round(mi)} mi {compass(brg)} of {name}"
    if near:
        d = distance_mi(near[0], near[1], lat, lon)
        if d < 8:
            where += " · almost overhead"
        else:
            where += f" · {round(d / 5) * 5 if d >= 25 else round(d)} mi {compass(bearing(near[0], near[1], lat, lon))} of you"
    return where
