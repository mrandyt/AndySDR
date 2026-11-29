import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["HOME"] = tempfile.mkdtemp()      # data_dir() uses ~/.andysdr on Linux
from andysdr.memory import parse_radioreference_csv, MemoryBank

CSV = '''"Licence","User","Frequency","Mode","TX/RX","Place","Distance","Bearing","Group"
"A","Far Co","453.100000","DMR","R","Telford","5.0","100","WTR"
"B","Near Co","453.100000","DMR","R","Malinslee","1.0","047","WTR"
"C","Other","460.200000","NFM","T","Telford","3.0","010","WTR"
'''
ok = True
def check(n, c):
    global ok
    print("PASS" if c else "FAIL", n); ok = ok and c

r = parse_radioreference_csv(CSV)
check("same frequency kept once", len(r["channels"]) == 2 and r["duplicates"] == 1)
check("nearest station wins", r["channels"][0]["name"] == "Near Co" and r["channels"][0]["dist"] == 1.0)
check("sorted nearest first", [c["dist"] for c in r["channels"]] == [1.0, 3.0])
check("bearing read", r["channels"][0]["bearing"] == 47)
m = MemoryBank()
a, o = m.import_channels(2, r["channels"])
a2, o2 = m.import_channels(3, r["channels"])
check("second import adds nothing already in memory", a == 2 and a2 == 0 and m.last_dupes == 2)
print("ALL PASS" if ok else "SOME FAILED")
