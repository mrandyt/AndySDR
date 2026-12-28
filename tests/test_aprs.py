"""APRS packets (28 Dec 2026): the examples of the APRS Protocol Reference, the KISS and AX.25 layers, and the table of stations."""
import os
import random
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from andysdr import aprs                                     # noqa: E402
from andysdr.aprs import AprsTable, KissReader, MultimonLines, ax25_ui, from_kiss, from_text, kiss_frame, make_ui, parse  # noqa: E402


def p(info, dst="APRS", src="M7ABC-7", path=()):
    return parse({"src": src, "dst": dst, "path": list(path), "info": info if isinstance(info, bytes) else info.encode("latin-1")})


def near(a, b, tol=0.0002):
    return a is not None and abs(a - b) < tol


def test_plain_positions():
    q = p("!4903.50N/07201.75W-Test 001234")
    assert q["kind"] == "position" and near(q["lat"], 49 + 3.5 / 60) and near(q["lon"], -(72 + 1.75 / 60)) and q["symbol"] == "/-" and q["comment"] == "Test 001234"
    q = p("@092345z4903.50N/07201.75W>088/036/A=001234 on the move")
    assert q["cse"] == 88 and near(q["kmh"], 66.7, 0.1) and q["alt_m"] == 376 and q["comment"] == "on the move"
    q = p("=4903.50N/07201.75W#PHG5132/fill-in")
    assert q["comment"] == "fill-in" and aprs.symbol_name(q["symbol"]) == "Digipeater"
    q = p("!490 .  N/0720 .  W-")                          # the exact place is hidden
    assert near(q["lat"], 49 + 5 / 60) and q["vague"] == 3
    q = p("!49  .  N/072  .  W-")
    assert near(q["lat"], 49.5) and near(q["lon"], -72.5)
    q = p("!5240.12N/00227.34W[M7ABC walking")
    assert near(q["lat"], 52.66867) and near(q["lon"], -2.45567) and aprs.symbol_group(q["symbol"]) == "walk"
    assert p("!9940.12N/00227.34W[")["kind"] == "text"


def test_packed_positions():
    q = p("=/5L!!<*e7>7P[")
    assert near(q["lat"], 49.5) and near(q["lon"], -72.75, 0.0003) and q["cse"] == 88 and near(q["kmh"], 36.2 * 1.852, 0.1) and q["symbol"] == "/>"
    q = p("@092345z/5L!!<*e7OS]S")                         # with a height: 10 004 ft
    assert near(q["alt_m"], 10004 * 0.3048, 1.5)


def test_mic_e():
    q = p('`(_fn"Oj/', dst="S32UVT")
    assert near(q["lat"], 33 + 25.64 / 60) and near(q["lon"], -(112 + 7.74 / 60)), q
    assert near(q["kmh"], 37, 0.1) and q["cse"] == 251 and q["symbol"] == "/j" and q["status"] == "Returning"
    q = p('`(_fn"Oj/`"4T}hello_%', dst="S32U6T")            # a Yaesu, 61 m up, with a comment
    assert q["alt_m"] == 61 and q["comment"] == "hello", q
    assert p("`abc", dst="S32U6T")["kind"] == "text"


def test_weather_objects_items():
    q = p("_10090556c220s004g005t077r000p000P000h50b09900wRSW")
    w = q["wx"]
    assert q["kind"] == "weather" and w["temp_c"] == 25 and w["press"] == 990 and w["hum"] == 50 and w["wind_dir"] == 220 and w["wind_kmh"] == 6 and w["gust_kmh"] == 8
    q = p("!4903.50N/07201.75W_220/004g005t-07r000p010P000h00b09900wRSW")
    assert q["wx"]["temp_c"] == -21.7 and q["wx"]["hum"] == 100 and q["wx"]["rain24_mm"] == 2.5
    q = p("!4903.50N/07201.75W_.../...g...t041")
    assert q["wx"] == {"temp_c": 5.0}
    q = p(";LEADER   *092345z4903.50N/07201.75W>088/036")
    assert q["kind"] == "object" and q["name"] == "LEADER" and q["cse"] == 88 and not q["gone"]
    q = p(")AID #2!4903.50N/07201.75WA")
    assert q["kind"] == "item" and q["name"] == "AID #2"


def test_messages_and_the_rest():
    q = p(":M7FEP-7  :Testing{003")
    assert q["kind"] == "message" and q["to"] == "M7FEP-7" and q["text"] == "Testing" and q["num"] == "003"
    assert p(":M7FEP-7  :ack003")["kind"] == "ack"
    assert p(":BLN3     :Club night Tuesday")["kind"] == "bulletin"
    assert p(">092345zNet at 8 pm")["text"] == "Net at 8 pm"
    assert p("T#005,199,000,255,073,123,01101001")["kind"] == "telemetry"
    q = p("}G4ABC-9>APRS,TCPIP,M7ABC-7*:!4903.50N/07201.75W>")
    assert q["src"] == "G4ABC-9" and q["relayed_by"] == "M7ABC-7" and q["kind"] == "position"
    assert p("")["kind"] == "text"


def test_against_another_reader():
    """The same packets through aprslib, where it is installed: an independent reading of the standard."""
    try:
        import aprslib
    except ImportError:
        return
    rnd, n = random.Random(5), 0
    b91 = lambda v, k: "".join(chr(33 + v // 91 ** i % 91) for i in range(k - 1, -1, -1))           # noqa: E731
    for _ in range(1500):
        la, lo = rnd.uniform(-89, 89), rnd.uniform(-179, 179)
        kind, dst = rnd.randrange(3), "APRS"
        if kind == 0:
            d, m = divmod(abs(la) * 60, 60); e, k = divmod(abs(lo) * 60, 60)
            info = f"!{int(d):02d}{min(m, 59.99):05.2f}{'NS'[la < 0]}/{int(e):03d}{min(k, 59.99):05.2f}{'EW'[lo < 0]}>{rnd.randrange(1, 360):03d}/{rnd.randrange(0, 99):03d}/A={rnd.randrange(0, 30000):06d}"
        elif kind == 1:
            info = "!/" + b91(int((90 - la) * 380926), 4) + b91(int((180 + lo) * 190463), 4) + ">" + b91(rnd.randrange(90 * 91), 2) + chr(33 + 0b011110)
        else:
            d, m = divmod(round(abs(la) * 6000), 6000); e, k = divmod(round(abs(lo) * 6000), 6000)
            digs = f"{d:02d}{m:04d}"
            north, off, west = la > 0, e < 10 or e >= 100, lo < 0
            hi = [rnd.random() < .5 for _ in range(3)] + [north, off, west]
            dst = "".join(chr(ord(c) + 32) if h else c for c, h in zip(digs, hi))
            dd = e + 90 if e < 10 else e - 100 if 110 <= e else e + 8 - 28 + 80 - 60 if 100 <= e <= 109 else e       # (as the table in the standard)
            dd = e + 90 if e < 10 else (e - 20 if e < 110 else e - 100) if e >= 100 else e
            mm = k // 100 + (60 if k // 100 < 10 else 0)
            sp, cs = rnd.randrange(0, 200), rnd.randrange(1, 360)
            info = "`" + "".join(chr(28 + v) for v in (dd, mm, k % 100, sp // 10 + (80 if sp < 200 else 0), sp % 10 * 10 + cs // 100 + 4, cs % 100)) + ">/"
        try:
            ref = aprslib.parse(f"M7ABC-7>{dst}:{info}")
        except Exception:                                    # noqa: BLE001 - it refuses some that are allowed
            continue
        q = p(info, dst)
        n += 1
        assert near(q["lat"], ref["latitude"], 0.0004) and near(q["lon"], ref["longitude"], 0.0004), (info, dst, q, ref)
        if ref.get("speed") is not None:
            assert near(q["kmh"], ref["speed"], 0.2) and q["cse"] == ref["course"] % 360, (info, q, ref)
        if ref.get("altitude") is not None:
            assert near(q["alt_m"], ref["altitude"], 0.6), (info, q, ref)
    assert n > 1200, n


def test_kiss_in_pieces():
    rnd = random.Random(1)
    infos = ['`(_fn"Oj/', "!5240.12N/00227.34W[hello", b"!5240.12N/00227.34W-\xc0\xdb odd bytes", ":M7FEP-7  :hi{1"]
    ui = [make_ui("M7ABC-7", "S32U6T", ["GB7XX*", "WIDE2-1"], i) for i in infos] * 40
    data = b"".join(kiss_frame(u) for u in ui)
    k, got, i = KissReader(), [], 0
    while i < len(data):
        n = rnd.choice((1, 3, 20, 20, 20, 180))
        got += k.feed(data[i:i + n])
        i += n
    assert [from_kiss(b)["info"] for _, b in got] == [ax25_ui(u)["info"] for u in ui]
    f = from_kiss(got[0][1])
    assert f["src"] == "M7ABC-7" and f["dst"] == "S32U6T" and f["path"] == ["GB7XX*", "WIDE2-1"]


def test_kiss_oddities():
    u = make_ui("M7ABC-7", "APRS", [], "!5240.12N/00227.34W[hello")
    c = aprs._crc(u)
    assert from_kiss(b"\0" + u + bytes([c & 255, c >> 8]))["info"] == ax25_ui(u)["info"]          # the check sum left on
    assert from_kiss(u)["src"] == "M7ABC-7"                                                      # no type byte
    assert from_kiss(b"\x06\x10") is None and from_kiss(b"\0" + bytes(40)) is None
    k = KissReader()
    assert k.feed(b"OK\r\nM7ABC-7>APRS,WIDE1-1:!5240.12N/00227.34W[hi\r\n") == [("text", "M7ABC-7>APRS,WIDE1-1:!5240.12N/00227.34W[hi")]
    assert k.feed(b"junk" + kiss_frame(u)) and not k.feed(b"\xc0" * 5)
    assert k.feed(kiss_frame(u)[1:])                                                             # one mark shared by two frames
    rnd = random.Random(2)
    for _ in range(3000):                                                                        # nothing thrown at it may stop it
        for kind, b in k.feed(bytes(rnd.choice((0xC0, 0xDB, rnd.randrange(256))) for _ in range(rnd.randrange(60)))):
            f = from_kiss(b) if kind == "kiss" else from_text(b)
            f and parse(f)
    for _ in range(20000):
        parse({"src": "A", "dst": rnd.choice(("S32U6T", "APRS", "")), "path": [],
               "info": bytes([rnd.choice(b"!=/@`';):>_T}$?x")]) + bytes(rnd.randrange(32, 127) for _ in range(rnd.randrange(40)))})


def test_multimon():
    got = []
    m = MultimonLines(got.append)
    m.line("2026-12-28 21:00:00: AFSK1200: fm M7ABC-7 to APRS-0 via GB7XX-0*,WIDE2-1 UI  pid=F0")
    m.line("!5240.12N/00227.34W[hello")
    m.line("DTMF: 5")
    assert len(got) == 1 and got[0]["src"] == "M7ABC-7" and got[0]["dst"] == "APRS" and got[0]["path"] == ["GB7XX*", "WIDE2-1"] and parse(got[0])["comment"] == "hello"
    m.line("AFSK1200: fm M7ABC-7 to S32U6T-0 UI  pid=F0")
    m.line('`(..n"Oj/')
    assert "lat" not in parse(got[1])


def test_table(tmp_path=None):
    import tempfile
    d, out = tempfile.mkdtemp(), []
    t = AprsTable(d, lambda k, v: out.append((k, v)), lambda: (52.66, -2.45), lambda: "m7fep")
    ui = lambda src, info, path=(): ax25_ui(make_ui(src, "APRS", path, info))                     # noqa: E731
    now = time.time()
    assert t.add(ui("M7FEP-7", "!5240.12N/00227.34W[me"), "RT-950 Pro", now)
    assert t.add(ui("M7FEP-7", "!5240.12N/00227.34W[me", ["GB7XX*"]), "Discone", now + 2) is None  # the same one again
    t.add(ui("M7FEP-7", "!5241.12N/00227.34W[me"), "RT-950 Pro", now + 60)
    t.add(ui("G4ABC", ":M7FEP-7  :Hello Andy{1", ["GB7XX*", "WIDE2-1"]), "RT-950 Pro", now + 61)
    t.add(ui("G4ABC", ";EVENT    *111111z5230.00N/00230.00W-fair"), "RT-950 Pro", now + 62)
    s = t.snapshot(now + 70)
    by = {x["call"]: x for x in s["stations"]}
    me = by["M7FEP-7"]
    assert me["mine"] and me["direct"] and me["n"] == 3 and len(me["trail"]) == 1 and me["km"] < 5 and me["sname"] == "Person walking"
    assert by["G4ABC"]["via"] == "GB7XX" and by["EVENT"]["kind"] == "object" and by["EVENT"]["by"] == "G4ABC"
    assert s["messages"][0]["mine"] and s["messages"][0]["text"] == "Hello Andy" and s["today"] == 4 and s["with_pos"] == 2
    t.add(ui("G4ABC", ";EVENT    _111111z5230.00N/00230.00W-"), "RT-950 Pro", now + 80)
    assert "EVENT" not in t.st
    t.save(True)
    t2 = AprsTable(d, None, None, lambda: "M7FEP")
    assert set(t2.st) == {"M7FEP-7", "G4ABC"} and len(t2.packets) == 5 and len(t2.messages) == 1
    import json
    json.dumps(out[-1][1])
    f = [x for x in os.listdir(t.folder) if x.endswith(".csv")]
    assert f and len(open(os.path.join(t.folder, f[0]), encoding="utf-8-sig").read().splitlines()) >= 5
    assert not t2.snapshot(now + 90000)["stations"]                                              # forgotten after a day
