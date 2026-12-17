"""HFDL ground station table (system table version 52) from dumphfdl's etc/systable.conf (GPL-3.0).

station id -> (name, latitude, longitude, [frequency kHz by frequency id]).  The frequency numbers are the assigned
(carrier) frequencies in kHz: tune the radio to that exact figure (upper sideband), the signal sits 1.44 kHz above it."""

VERSION = 52

STATIONS = {
    1: ('San Francisco, California', 38.384587, -121.759647, [21934, 17919, 13276, 11327, 10081, 8927, 6559, 5508]),
    2: ('Molokai, Hawaii', 21.184428, -157.186846, [21937, 17919, 13324, 13312, 13276, 11348, 11312, 10027, 8936, 8912, 6565, 5514]),
    3: ('Reykjavik, Iceland', 63.847168, -22.455754, [17985, 15025, 11184, 8977, 6712, 5720, 3900]),
    4: ('Riverhead, New York', 40.881922, -72.63762, [21931, 17919, 13276, 11387, 8912, 6661, 5652]),
    5: ('Auckland, New Zealand', -37.015757, 174.809637, [17916, 13351, 10084, 8921, 6535, 5583]),
    6: ('Hat Yai, Thailand', 6.937536, 100.388451, [21949, 17928, 13270, 10066, 8825, 6535, 5655]),
    7: ('Shannon, Ireland', 52.744089, -8.926752, [11384, 10081, 8942, 8843, 6532, 5547, 3455, 2998]),
    8: ('Johannesburg, South Africa', -26.129658, 28.206078, [21949, 17922, 13321, 11321, 8834, 5529, 4681, 3016]),
    9: ('Barrow, Alaska', 71.25849, -156.577447, [21937, 21928, 17934, 17919, 11354, 10093, 10027, 8936, 8927, 6646, 5544, 5538, 5529, 4687, 4654, 3497, 3007, 2992, 2944]),
    10: ('Muan, South Korea', 35.032377, 126.238644, [21931, 17958, 13342, 10060, 8939, 6619, 5502, 2941]),
    11: ('Albrook, Panama', 9.084681, -79.373969, [17901, 13264, 10063, 8894, 6589, 5589]),
    13: ('Santa Cruz, Bolivia', -17.671199, -63.157088, [21997, 17916, 13315, 11318, 8957, 6628, 4660]),
    14: ('Krasnoyarsk, Russia', 56.152603, 92.583337, [21990, 17912, 13321, 10087, 8886, 6596, 5622]),
    15: ('Al Muharraq, Bahrain', 26.308529, 50.472318, [21982, 17967, 13312, 10030, 8885, 6646, 5544, 2986]),
    16: ('Agana, Guam', 13.488833, 144.828233, [21928, 17919, 13312, 11306, 8927, 6652, 5451]),
    17: ('Canarias, Spain', 27.960945, -15.405608, [21955, 17928, 13303, 11348, 8948, 6529]),
}


def all_frequencies():
    """Every assigned HFDL frequency (kHz) with the stations that use it: {freq: [station ids]}."""
    d = {}
    for sid, (_n, _la, _lo, fl) in STATIONS.items():
        for f in fl:
            d.setdefault(f, []).append(sid)
    return dict(sorted(d.items()))
