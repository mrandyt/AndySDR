from andysdr import hamloc


def test_country():
    c = hamloc.country
    assert c("HS0ZET") == "Thailand" and c("RT6Z") == "Russia" and c("UR3QMO") == "Ukraine"
    assert c("GM4GAZ") == "Scotland" and c("G4CFS") == "England" and c("M7FEP") == "England"
    assert c("SV0XAD") == "Greece" and c("EA8ABC") == "Canary Is" and c("F/G4ABC") == "France"
    assert c("G4ABC/P") == "England" and c("UA9XX") == "Asiatic Russia" and c("<...>") == ""


def test_distance():
    p = hamloc.place("HS0ZET", "OK05", (52.0, -1.5))
    assert p["country"] == "Thailand" and 9000 < p["km"] < 10000 and 60 < p["bearing"] < 90
