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
