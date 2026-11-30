"""Fusion (YSF) and D-STAR callers in the Last heard list (they send callsigns, not DMR IDs)."""
import os
import sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from andysdr.lastheard import parse  # noqa: E402

fails = []


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)


c = {}
h = parse("Sync: +YSF      | Full Rate  DST: ALL        SRC: G4ABC      ", c)
check("YSF caller and destination", h and h["proto"] == "YSF" and h["src"] == "G4ABC" and h["tgt"] == "ALL")
c = {}
h = parse("Sync: +DSTAR HEADER  RPT 2: GB7XX  G RPT 1: GB7XX  B DST: CQCQCQ   SRC: M7FEP   ID51", c)
check("D-STAR header", h and h["proto"] == "D-STAR" and h["src"] == "M7FEP" and h["tgt"] == "CQCQCQ")
h2 = parse("Sync: +DSTAR VOICE  DST:          SRC: M7FEP   ", c)
check("D-STAR later frame keeps the destination", h2 and h2["src"] == "M7FEP" and h2["tgt"] == "CQCQCQ")
c = {"proto": "YSF"}
h = parse("DST RID: 00000 SRC RID: 12345 SRC: G4ABC", c)
check("YSF radio-ID mode still gives the callsign", h and h["src"] == "G4ABC")
c = {}
h = parse("Sync: +DMR  SLOT 1 TGT=235 SRC=2356184 FLCO=0x00 Group Call", c)
check("DMR lines unchanged", h and h["proto"] == "DMR" and h["src"] == 2356184)
c = {"proto": "DMR"}
check("SRC: text on a DMR line is not taken as a callsign", parse("something SRC: G4ABC", c) is None)

print("FAILED: " + ", ".join(fails) if fails else "ALL PASS")
sys.exit(1 if fails else 0)
