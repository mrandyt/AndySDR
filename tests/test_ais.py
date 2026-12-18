"""AIS: frame layer, message parser (checked against pyais when it is installed), and the whole radio chain on a
generated two-channel signal with noise, frequency offset and no-signal periods."""
import sys
import numpy as np
from scipy import signal as sps

from andysdr import ais

rng = np.random.default_rng(7)

MSGS = [
    {"type": 1, "mmsi": 235012345, "lat": 50.8012, "lon": -1.1034, "sog": 12.3, "cog": 85.0, "hdg": 84, "status": 0},
    {"type": 5, "mmsi": 232004567, "name": "ANDY EXPRESS", "callsign": "MABC7", "shiptype": 70, "imo": 9123456,
     "bow": 120, "stern": 40, "port": 12, "stbd": 14, "draught": 7.5, "dest": "SOUTHAMPTON"},
    {"type": 18, "mmsi": 235099887, "lat": 50.7391, "lon": -1.3215, "sog": 5.2, "cog": 201.5, "hdg": 200},
    {"type": 21, "mmsi": 992351001, "name": "SOLENT NO 4", "aid": 13, "lat": 50.77, "lon": -1.2},
    {"type": 24, "mmsi": 235055555, "part": 0, "name": "SEA BREEZE"},
    {"type": 24, "mmsi": 235055555, "part": 1, "shiptype": 37, "callsign": "2ABC1", "bow": 5, "stern": 4, "port": 2, "stbd": 1},
]


def test_frame_layer():
    for m in MSGS:
        b = ais.encode(m)
        stream = "0101" + ais.frame_bits(b)
        fr = ais.hdlc_frames(stream)
        assert fr == [b], m["type"]
        p = ais.parse(b)
        assert p and p["mmsi"] == m["mmsi"] and p["type"] == m["type"], p
    # one flipped bit must fail the CRC
    b = ais.encode(MSGS[0])
    s = ais.frame_bits(b)
    i = 24 + 8 + 40
    bad = s[:i] + ("1" if s[i] == "0" else "0") + s[i + 1:]
    assert ais.hdlc_frames(bad) == []
    # two frames in one stream, flags shared
    b2 = ais.encode(MSGS[2])
    two = "01" * 6 + ais.FLAG + ais.stuff(b + ais.fcs_bits(b)) + ais.FLAG + ais.stuff(b2 + ais.fcs_bits(b2)) + ais.FLAG
    assert ais.hdlc_frames(two) == [b, b2]


def test_fields():
    p = ais.parse(ais.encode(MSGS[0]))
    assert abs(p["lat"] - 50.8012) < 1e-4 and abs(p["lon"] + 1.1034) < 1e-4 and p["sog"] == 12.3 and p["cog"] == 85.0 and p["hdg"] == 84
    p = ais.parse(ais.encode(MSGS[1]))
    assert p["name"] == "ANDY EXPRESS" and p["callsign"] == "MABC7" and p["dest"] == "SOUTHAMPTON" and p["length"] == 160 and p["beam"] == 26
    assert p["shiptype"] == 70 and p["imo"] == 9123456 and abs(p["draught"] - 7.5) < 1e-9
    p = ais.parse(ais.encode(MSGS[3]))
    assert p["name"] == "SOLENT NO 4" and p["aid"] == 13 and p["cls"] == "AtoN"
    assert ais.mmsi_country(235012345) == "UK" and ais.mmsi_country(992351001) == "UK"
    assert ais.ship_type_name(70) == "Cargo ship" and ais.ship_type_name(37) == "Pleasure craft"


def test_against_pyais():
    try:
        from pyais.encode import encode_dict
    except Exception:
        print("pyais not installed - skipped")
        return
    def bits_of(sentence):
        if isinstance(sentence, list):                  # multi-sentence message: join the payloads
            payload = "".join(x.split(",")[5] for x in sentence)
        else:
            payload = sentence.split(",")[5]
        out = ""
        for ch in payload:
            v = ord(ch) - 48
            if v > 40:
                v -= 8
            out += format(v, "06b")
        return out
    s = encode_dict({"type": 1, "mmsi": 366053209, "lat": 37.80, "lon": -122.34, "speed": 8.7, "course": 120.5,
                     "heading": 119, "status": 0, "second": 12}, radio_channel="B")
    p = ais.parse(bits_of(s[0]))
    assert p["mmsi"] == 366053209 and abs(p["lat"] - 37.80) < 1e-4 and abs(p["lon"] + 122.34) < 1e-4 and p["sog"] == 8.7 and p["cog"] == 120.5, p
    s = encode_dict({"type": 5, "mmsi": 232123456, "shipname": "TESTSHIP", "callsign": "GABCD", "shiptype": 80, "to_bow": 100,
                     "to_stern": 20, "to_port": 10, "to_starboard": 12, "destination": "ROTTERDAM", "draught": 9.2,
                     "imo": 9000001})
    p = ais.parse(bits_of(s))
    assert p["name"] == "TESTSHIP" and p["callsign"] == "GABCD" and p["dest"] == "ROTTERDAM" and p["length"] == 120 and p["beam"] == 22, p
    s = encode_dict({"type": 18, "mmsi": 338123456, "lat": 40.1, "lon": -70.2, "speed": 6.1, "course": 44.4, "heading": 45})[0]
    p = ais.parse(bits_of(s))
    assert abs(p["lat"] - 40.1) < 1e-4 and abs(p["lon"] + 70.2) < 1e-4 and p["sog"] == 6.1 and p["cls"] == "B", p
    s = encode_dict({"type": 21, "mmsi": 992351002, "name": "TEST BUOY", "aid_type": 6, "lat": 51.0, "lon": 1.2})[0]
    p = ais.parse(bits_of(s))
    assert p["name"] == "TEST BUOY" and abs(p["lat"] - 51.0) < 1e-4, p


def channel_signal(msg_list, f_rf, centre, secs, fofs, snr_db, gap_s=0.35, fs=ais.FS_IN):
    """960 kS/s IQ holding bursts of ``msg_list`` one after another on channel ``f_rf``, with a carrier offset."""
    n = int(secs * fs)
    x = np.zeros(n, np.complex64)
    t0 = 0.12
    for m in msg_list:
        burst = ais.modulate(ais.frame_bits(ais.encode(m)))
        b960 = sps.resample_poly(burst, fs // ais.FS_CH, 1).astype(np.complex64)
        i0 = int((t0 + rng.uniform(0, 0.01)) * fs)
        t = (np.arange(len(b960)) + i0) / fs
        x[i0:i0 + len(b960)] += b960 * np.exp(2j * np.pi * (f_rf - centre + fofs) * t).astype(np.complex64)
        t0 += len(b960) / fs + gap_s
    return x


def add_noise(x, snr_db, fs=ais.FS_IN):
    s2 = 10 ** (-snr_db / 10) * (15000.0 / fs) ** -1 * 0.5      # noise per component so SNR is in a ~15 kHz channel
    return x + (rng.normal(0, np.sqrt(s2 / 1.0), len(x)) + 1j * rng.normal(0, np.sqrt(s2 / 1.0), len(x))).astype(np.complex64) * 0.5


def run_decoder(x, block=96000, centre=162100000, fs=ais.FS_IN):
    got = []
    d = ais.AisDecoder(lambda m, c, db: got.append((c, m, db)), centre=centre, fs_in=fs)
    for i in range(0, len(x), block):
        d.process(x[i:i + block])
    return got, d


def test_radio_chain():
    centre = 162100000
    a = [MSGS[0], MSGS[1], MSGS[2]]
    b = [MSGS[3], MSGS[4], MSGS[5]]
    for snr, fo1, fo2 in ((30, 0, 0), (20, 2500, -3000), (14, -1500, 1000)):
        x = channel_signal(a, ais.AIS1, centre, 2.6, fo1, snr) + channel_signal(b, ais.AIS2, centre, 2.6, fo2, snr)
        x = add_noise(x, snr)
        got, d = run_decoder(x)
        keys = sorted((c, m["type"], m["mmsi"]) for c, m, _ in got)
        want = sorted([(1, m["type"], m["mmsi"]) for m in a] + [(2, m["type"], m["mmsi"]) for m in b])
        print("snr", snr, "offsets", fo1, fo2, "decoded", len(got), "of", len(want), d.stats())
        assert keys == want, (snr, keys, want)
    # the position survived the whole chain
    m1 = [m for c, m, _ in got if m["type"] == 1][0]
    assert abs(m1["lat"] - 50.8012) < 1e-4 and abs(m1["lon"] + 1.1034) < 1e-4, m1


def test_rsp2_rate():
    """The same chain on the RSP2's 2.4 MS/s stream (decimate by 10), odd block sizes, two centre frequencies."""
    fs = 2400000
    a, b = [MSGS[0], MSGS[1]], [MSGS[3], MSGS[4]]
    for centre in (162100000, 162000000):
        x = channel_signal(a, ais.AIS1, centre, 1.8, 1500, 25, fs=fs) + channel_signal(b, ais.AIS2, centre, 1.8, -2000, 25, fs=fs)
        x = add_noise(x, 25, fs=fs)
        got, d = run_decoder(x, block=123457, centre=centre, fs=fs)
        keys = sorted((c, m["type"], m["mmsi"]) for c, m, _ in got)
        want = sorted([(1, m["type"], m["mmsi"]) for m in a] + [(2, m["type"], m["mmsi"]) for m in b])
        print("2.4 MS/s centre", centre, "decoded", len(got), "of", len(want))
        assert keys == want, (centre, keys, want)
    try:
        ais.AisDecoder(lambda *a: None, fs_in=2000000)
        raise AssertionError("2.0 MS/s should be refused")
    except ValueError:
        pass


def test_no_false_decodes():
    """30 s of noise (and noise with a strong carrier on one channel): nothing may come out."""
    centre = 162100000
    n = ais.FS_IN * 10
    tot = 0
    for kind in ("noise", "carrier", "bursty"):
        for rep in range(1 if kind != "noise" else 3):
            x = (rng.normal(0, 1, n) + 1j * rng.normal(0, 1, n)).astype(np.complex64)
            if kind == "carrier":
                t = np.arange(n) / ais.FS_IN
                x += 3 * np.exp(2j * np.pi * (ais.AIS1 - centre + 800) * t).astype(np.complex64)
            if kind == "bursty":
                for k in range(40):             # random short noise bursts, as interference would be
                    i = int(rng.uniform(0, n - 50000))
                    x[i:i + int(rng.uniform(15000, 45000))] *= 4
            got, d = run_decoder(x)
            tot += len(got)
            assert not got, (kind, got[:2])
    print("false decodes in 50 s of noise / carrier / bursts:", tot)


def test_table():
    t = ais.AisTable(pos_fn=lambda: (50.9, -1.4))
    t.update(ais.parse(ais.encode(MSGS[0])), 1, 100.0, 12.0)
    t.update(ais.parse(ais.encode(MSGS[1])), 2, 101.0, 9.0)
    s = t.snapshot(102.0)
    assert len(s) == 2
    r = [x for x in s if x["mmsi"] == 235012345][0]
    assert "dist" in r and 0 < r["dist"] < 30 and r["country"] == "UK" and r["sname"] == "Under way (engine)"
    t.update(ais.parse(ais.encode(MSGS[1])) , 1, 103.0)
    assert [x for x in t.snapshot(104.0) if x["mmsi"] == 232004567][0]["name"] == "ANDY EXPRESS"
    st = t.stats(104.0)
    assert st["ships"] == 2 and st["msgs"] == 3


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print(name, "ok")
    print("ok")
