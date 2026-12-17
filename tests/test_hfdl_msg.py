"""HFDL message layers on hand-built PDUs."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from andysdr import acars, hfdl as H, hfdl_msg as M   # noqa: E402
import hfdl_tx as TX                                    # noqa: E402


def check(name, ok, info=""):
    print(("PASS " if ok else "FAIL ") + name + ("  " + info if info else ""))
    if not ok:
        raise SystemExit(1)


def main():
    chars, crc = acars.build_block(mode="2", reg="G-ABCD", label="H1", bid="3", text="POSITION N51234 W000123 FL350", flight="BA0123")
    ac = bytes([0xFF, 0xFF, 0x01]) + bytes(chars) + bytes(crc) + b"\x7f"
    ud = TX.with_fcs(bytes([0x0D]) + ac)
    logon = TX.with_fcs(bytes([0x8F]) + TX.rev3(0x4CA1B2))
    h = M.Hfdl()
    out = h.decode(TX.mpdu_from_lpdus([ud, logon], "down", src=0x21, dst=7), freq=8912)
    check("downlink MPDU gives two messages", len(out) == 2, str([o["type"] for o in out]))
    a = out[0]["acars"]
    check("ACARS text read", a and a["text"].startswith("POSITION N51234") and a["flight"] == "BA0123" and a["reg"] == "G-ABCD", repr(a))
    check("logon request ICAO", "ICAO 4CA1B2" in out[1]["lines"][0])
    check("destination is Shannon", out[0]["dst"] == "Shannon, Ireland")

    # confirm teaches the cache: aircraft id -> ICAO, later messages show it
    conf = TX.with_fcs(bytes([0x9F]) + TX.rev3(0x4CA1B2) + bytes([0x21, 0, 0, 0]))
    up = h.decode(TX.mpdu_from_lpdus([conf], "up", src=7, aircraft=255), freq=8912)
    check("logon confirm", up and "aircraft 33" in up[0]["lines"][0], str(up[0]["lines"]) if up else "")
    again = h.decode(TX.mpdu_from_lpdus([ud], "down", src=0x21, dst=7), freq=8912)
    check("aircraft id replaced by ICAO", "4CA1B2" in again[0]["src"], again[0]["src"])

    # corrupted anything -> nothing
    bad = bytearray(TX.mpdu_from_lpdus([ud], "down"))
    bad[10] ^= 0x04
    check("bad FCS gives nothing", h.decode(bytes(bad), freq=8912) == [] or h.stats["bad"] > 0)

    sp = h.decode(TX.spdu(7), freq=8912)
    check("squitter", sp and sp[0]["type"].startswith("Squitter") and "Shannon" in sp[0]["src"], str(sp[0]["lines"][:3]) if sp else "")
    check("summary line", "POSITION" in M.summary(out[0]), M.summary(out[0]))
    print(M.summary(out[0]))


if __name__ == "__main__":
    main()
    print("ALL PASS")
