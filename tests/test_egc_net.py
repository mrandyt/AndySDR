"""SafetyNET / FleetNET classification for the L-band message filter."""
from andysdr.aero import egc_net


def test_fleet_by_service():
    assert egc_net("FleetNET", "", "company payroll notice") == "fleet"


def test_safety_by_service():
    assert egc_net("SafetyNET", "SAFETY", "routine nav notice") == "safety"


def test_safety_by_keyword_when_service_unknown():
    assert egc_net("EGC", "", "NAVAREA I gale warning") == "safety"
    assert egc_net("EGC", "Distress", "MAYDAY relay all ships") == "safety"


def test_other_when_nothing_matches():
    assert egc_net("EGC", "", "hello crew good evening") == "other"


def test_blank_inputs_are_other():
    assert egc_net("", "", "") == "other"
    assert egc_net(None, None, None) == "other"
