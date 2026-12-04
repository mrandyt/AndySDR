"""WSPR: the slot recorder and baseband conversion (the decoder program itself is self-tested in the Windows build),
and the propagation log."""
import os
import tempfile

import numpy as np

from andysdr import wspr
from andysdr.propagation import PropLog, band_of


def test_parse():
    d = wspr.parse_line("WSPR 14.097123 -21.0 0.40 -1 G4XYZ IO91 23")
    assert d == {"mhz": 14.097123, "snr": -21.0, "dt": 0.4, "drift": -1, "call": "G4XYZ", "grid": "IO91", "dbm": 23}
    assert wspr.parse_line("WSPR 7.040100 -27.0 1.10 0 <PA0ABC> - -")["call"] == "PA0ABC"
    assert wspr.parse_line("rubbish") is None
    assert wspr.match_dial(14095600) == "20m" and wspr.match_dial(14074000) is None


def test_baseband_and_sign():
    """A tone 50 Hz above the 1500 Hz centre must come out at +50 Hz, and be written so the decoder (which negates Q)
    sees +50 Hz too."""
    t = np.arange(48000 * 20) / 48000.0
    z = wspr.to_baseband(np.sin(2 * np.pi * 1550.0 * t))
    assert abs(len(z) - 375 * 20) <= 2
    sp = np.fft.fftshift(np.abs(np.fft.fft(z[375:])))
    f = np.fft.fftshift(np.fft.fftfreq(len(z) - 375, 1 / 375.0))
    assert abs(f[np.argmax(sp)] - 50.0) < 0.5
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "x.iq")
        wspr.write_iq(p, z)
        raw = np.fromfile(p, np.float32)
        zz = raw[0::2] - 1j * raw[1::2]                        # what the decoder builds: I + j(-Q_file)
        sp2 = np.abs(np.fft.fft(zz[375:]))
        assert abs(np.fft.fftfreq(len(zz) - 375, 1 / 375.0)[np.argmax(sp2)] - 50.0) < 0.5


def test_slots():
    """Audio arriving from an even minute is decoded once the 116 s are in; a part slot is skipped."""
    clock = {"t": 1_800_000_000.0 - 1_800_000_000.0 % 120}
    got, calls, logs = [], [], []

    def runner(exe, z, dial, workdir):
        calls.append((len(z), dial))
        return [{"mhz": 14.0971, "snr": -20.0, "dt": 0.3, "drift": 0, "call": "G4XYZ", "grid": "IO91", "dbm": 23}]

    w = wspr.WsprDecoder("x", tempfile.gettempdir(), on_spot=got.append, on_log=logs.append,
                         dial=lambda: 14095600, clock=lambda: clock["t"], runner=runner)
    w._decode_sync = True
    blk = np.zeros(4800, np.float32)                         # 0.1 s
    for _ in range(1170):
        clock["t"] += 0.1
        w.process(blk)
    for _ in range(50):                                      # let the decode thread finish
        if got:
            break
        import time
        time.sleep(0.1)
    assert calls and calls[0] == (120 * 375, 14095600)
    m = got[0]
    assert (m["proto"], m["call"], m["grid"], m["rf"], m["hz"], m["dbm"]) == ("WSPR", "G4XYZ", "IO91", 14097100, 1500, 23)
    # starting half-way through a slot: that slot is skipped
    calls.clear()
    clock["t"] += 60
    w2 = wspr.WsprDecoder("x", tempfile.gettempdir(), on_log=logs.append, dial=lambda: 0, clock=lambda: clock["t"], runner=runner)
    for _ in range(700):
        clock["t"] += 0.1
        w2.process(blk)
    assert not calls and any("waiting" in l for l in logs)


def test_proplog():
    with tempfile.TemporaryDirectory() as d:
        p = PropLog(os.path.join(d, "prop.json"))
        t = 1_796_400_000.0                                   # some hour, UTC
        p.add({"call": "G4XYZ", "rf": 14074500, "proto": "FT8", "km": 150}, t)
        p.add({"call": "G4XYZ", "rf": 14075000, "proto": "FT8", "km": 150}, t)        # same station: counted once
        p.add({"call": "W1AW", "rf": 14097000, "proto": "WSPR", "km": 5300}, t)
        p.add({"call": "DL1ABC", "rf": 7074000, "proto": "FT8"}, t)
        p.add({"call": "X", "rf": 0}, t)                                             # no band: ignored
        v = p.view(2)
        day = v["days"][-1]
        cell = list(v["grid"][day].values())[0]
        assert cell["20m"]["n"] == 2 and cell["20m"]["far"] == 5300 and cell["20m"]["farcall"] == "W1AW"
        assert cell["20m"]["modes"] == {"FT8": 2, "WSPR": 1} and cell["40m"]["n"] == 1
        p.save(force=True)
        assert PropLog(os.path.join(d, "prop.json")).view(2)["grid"][day]
    assert band_of(28124600) == "10m" and band_of(100e6) is None


if __name__ == "__main__":
    test_parse()
    test_baseband_and_sign()
    test_slots()
    test_proplog()
    print("ok")
