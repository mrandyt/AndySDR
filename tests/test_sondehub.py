import datetime as dt
import numpy as np
from andysdr import sondehub, sondehunt

NOW = dt.datetime(2026, 12, 3, 2, 0, 30, tzinfo=dt.timezone.utc)
DATA = {
    "Y4313029": {"serial": "Y4313029", "datetime": "2026-12-03T01:59:58.000000Z", "lat": 52.13, "lon": -1.76,
                 "alt": 1745.1, "frequency": 401.50025, "tx_frequency": 401.5, "vel_v": -7.9},
    "Y1713328": {"serial": "Y1713328", "datetime": "2026-12-03T01:39:46Z", "lat": 52.7, "lon": -0.6,
                 "alt": 168.4, "frequency": 405.50025},                       # old
    "Y4133394": {"serial": "Y4133394", "datetime": "2026-12-03T01:59:00Z", "lat": 54.8, "lon": -0.8,
                 "alt": 71.4, "frequency": 405.102},                          # landed
}


def test_parse():
    h = sondehub.parse(DATA, 52.5, -1.5, now=NOW)
    assert [x["serial"] for x in h] == ["Y4313029"] and h[0]["freq"] == 401500000 and 40 < h[0]["km"] < 50


def test_hint_tried_first():
    hu = sondehunt.SondeHunter()
    hu.set_hints([{"freq": 401500000, "serial": "Y4313029", "km": 44, "alt": 1745}])
    out = hu.tick(0.0, np.zeros(4096) - 100, 400.9e6, 2.4e6, 0)
    assert out == [{"tune": 401500000}] and "SondeHub" in hu.note
    out = hu.tick(3.0, np.zeros(4096) - 100, 401.5e6, 2.4e6, 2)      # frames arrive
    assert hu.state == "track"


def test_weak_wide_signal_found():
    rng = np.random.default_rng(3)
    n, fs, c = 4096, 2.4e6, 402.6e6
    p = rng.exponential(1.0, (16, n)).mean(axis=0)            # the engine averages 16 FFTs
    f = c - fs / 2 + (np.arange(n) + 0.5) * fs / n
    p[np.abs(f - 403.0e6) < 5e3] *= 3.0                              # 4.8 dB per bin, 10 kHz wide
    found = sondehunt.find_signals(10 * np.log10(p), c, fs)
    assert any(abs(fr - 403.0e6) < 5e3 for fr, _ in found)
