from andysdr import aero


def test_convert_stdc():
    m = aero.convert_stdc({"pkt_name": "EGC Message", "message": "SECURITE\r\nNAVAREA I 123/26\r\nGALE WARNING",
                           "priority_txt": "Safety", "service_code_and_address_name": "Navigational warning",
                           "timestamp": 1764730000})
    assert m["kind"] == "EGC Message" and "NAVAREA I" in m["text"] and "\r" not in m["text"]
    assert m["priority"] == "Safety" and m["service"] == "Navigational warning"
    assert aero.convert_stdc({"message": ""}) is None and aero.convert_stdc("x") is None


def test_runner_routes_stdc(tmp_path):
    got = []
    r = aero.AeroRunner(["satdump"], str(tmp_path), "stdc", on_stdc=got.append)
    d = tmp_path / "run1" / "EGC Message"
    d.mkdir(parents=True)
    (d / "20261203T100000Z.json").write_text('{"pkt_name": "EGC Message", "message": "TEST"}')
    import os, time
    os.utime(d / "20261203T100000Z.json", (time.time() - 5, time.time() - 5))
    r._scan_files()
    assert got and got[0]["text"] == "TEST" and r.mode == "stdc"


# ---- 19 Dec 2026: a long EGC message showed as several cards (each raw piece, newest first, a MAYDAY address cut
# in half: "...<mrccrio@mari" / "nha.mil.br>").  SatDump writes every piece AND the whole message: show the whole one.
import json as _json
import os as _os
import time as _time


def _egc_file(root, folder, name, js):
    d = root / "run1" / folder
    d.mkdir(parents=True, exist_ok=True)
    f = d / name
    f.write_text(_json.dumps(js))
    _os.utime(f, (_time.time() - 5, _time.time() - 5))


def _piece(msg_no, pkt_no, text, cont):
    return {"message_sequence_number": msg_no, "packet_sequence_number": pkt_no, "service_code_b": 17, "continuation": cont,
            "message": text, "priority": "Distress", "service_code_and_address_name": "Shore-to-Ship Distress Alert to Circular Area",
            "timestamp": 1766141784.0 + pkt_no * 8}


def _runner(tmp_path):
    got = []
    r = aero.AeroRunner(["satdump"], str(tmp_path), "stdc", on_stdc=got.append)
    clock = [1000.0]
    r._clock = lambda: clock[0]
    return r, got, clock


def test_egc_pieces_and_whole_message_show_once(tmp_path):
    r, got, _ = _runner(tmp_path)
    _egc_file(tmp_path, "EGC double header, part 1", "a.json", _piece(7, 0, 'MAYDAY\n"MRCCRIO" <mrccrio@mari', True))
    _egc_file(tmp_path, "EGC double header, part 2", "b.json", _piece(7, 1, 'nha.mil.br>', False))
    whole = _piece(7, 1, 'MAYDAY\n"MRCCRIO" <mrccrio@marinha.mil.br>', False)
    whole.pop("packet_sequence_number")
    whole["pkt_name"] = "EGC Message"
    _egc_file(tmp_path, "EGC Message", "c.json", whole)
    r._scan_files()
    assert [m["text"] for m in got] == ['MAYDAY\n"MRCCRIO" <mrccrio@marinha.mil.br>']
    assert got[0]["seq"] == "7"
    # a late piece of a message already shown is dropped, and nothing is added later
    _egc_file(tmp_path, "EGC double header, part 1", "d.json", _piece(7, 0, "again", True))
    r._scan_files()
    r._clock = lambda: 5000.0
    r._scan_files()
    assert len(got) == 1


def test_egc_pieces_without_whole_message_join_in_order_after_a_wait(tmp_path):
    r, got, clock = _runner(tmp_path)
    _egc_file(tmp_path, "EGC double header, part 2", "b.json", _piece(9, 1, "SECOND ", True))     # read first on purpose
    _egc_file(tmp_path, "EGC double header, part 1", "a.json", _piece(9, 0, "FIRST ", True))
    r._scan_files()
    assert got == []                                   # still waiting for the whole message
    clock[0] += 30
    r._scan_files()
    assert got == []
    clock[0] += 70                                     # 100 s since the last piece
    r._scan_files()
    assert len(got) == 1 and got[0]["text"].startswith("FIRST SECOND") and "not received" in got[0]["text"]
    r._scan_files()
    assert len(got) == 1


def test_egc_single_header_and_other_messages_unchanged(tmp_path):
    r, got, _ = _runner(tmp_path)
    one = _piece(3, 0, "SECURITE ONE PACKET", False)
    _egc_file(tmp_path, "EGC Packet, single header", "e.json", one)
    _egc_file(tmp_path, "Full Message", "f.json", {"pkt_name": "Full Message", "message": "LES MESSAGE"})
    r._scan_files()
    assert sorted(m["text"] for m in got) == ["LES MESSAGE", "SECURITE ONE PACKET"]
    assert r._pieces == {}
