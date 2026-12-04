import csv
import io

from andysdr import chirpcsv


def test_export():
    data = {"banks": {"0": {"name": "LOCAL", "channels": {
        "1": {"freq": 145700000, "mode": "NFM", "name": "GB3XX rpt", "tone": "71.9 PL"},
        "2": {"freq": 145500000, "mode": "NFM", "name": "S20 calling"},
        "3": {"freq": 118700000, "mode": "AM", "name": "Airband"},
        "4": {"freq": 439500000, "mode": "DMR", "name": "DMR rpt"},
        "5": {"freq": 446006250, "mode": "NFM", "name": "PMR1", "tone": "D023N"}}}}}
    rows = list(csv.DictReader(io.StringIO(chirpcsv.export(data))))
    assert [r["Name"] for r in rows] == ["GB3XX rpt", "S20 calling", "Airband", "PMR1"]   # DMR left out
    r = rows[0]
    assert (r["Duplex"], r["Offset"], r["Tone"], r["rToneFreq"]) == ("-", "0.600000", "Tone", "71.9")
    assert rows[1]["Duplex"] == "" and rows[1]["Frequency"] == "145.500000"
    assert rows[2]["Duplex"] == "off" and rows[2]["Mode"] == "AM"                          # listen only
    assert rows[3]["Duplex"] == "off" and rows[3]["Tone"] == "DTCS" and rows[3]["DtcsCode"] == "023"


if __name__ == "__main__":
    test_export()
    print("ok")
