"""Export on the radio PC: Save As box result decides where the file goes; cancel writes nothing; remote is ignored."""
import os, sys, tempfile, threading, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from andysdr import server as S

fails = []
def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok: fails.append(name)

class Loop:
    def call_soon_threadsafe(self, fn, *a): fn(*a)
class C: peer = "127.0.0.1"
class R: peer = "100.114.30.61"

srv = S.Server.__new__(S.Server)
srv.s = {"server_port": 8045}; srv.loop = Loop(); got = []
srv._reply = lambda c, kind, d: got.append(d)
def wait():
    for t in threading.enumerate():
        if t.name == "save-as": t.join(5)

d = tempfile.mkdtemp()
dest = os.path.join(d, "mine")                       # no extension typed: the export's own is added
srv.on_save_as = lambda folder, name: dest
srv._save_as(C(), "andysdr_lband.csv", text="a,b\r\n1,2"); wait()
check("written where chosen, extension added", os.path.isfile(dest + ".csv"))
check("starts with a BOM so Excel reads UTF-8", open(dest + ".csv", "rb").read().startswith(b"\xef\xbb\xbf"))
check("told the user where", got and got[-1]["text"].startswith("Saved: "))

got.clear(); srv.on_save_as = lambda folder, name: None
srv._save_as(C(), "x.csv", text="a"); wait()
check("cancel: nothing written, nothing said", not got and len(os.listdir(d)) == 1)

srv.on_save_as = lambda folder, name: os.path.join(d, "remote.csv")
srv._save_as(R(), "x.csv", text="a"); wait()
check("a remote screen cannot write files on the PC", not os.path.exists(os.path.join(d, "remote.csv")))

srv._save_as(C(), "x.csv", url="http://evil/x"); wait()
srv._save_as(C(), "x.csv", url="/api/../secret"); wait()
check("only AndySDR's own /api/ exports are fetched", len(os.listdir(d)) == 1)

def boom(folder, name): raise RuntimeError("no window")
real = S.downloads_dir; S.downloads_dir = lambda: d
got.clear(); srv.on_save_as = boom
srv._save_as(C(), "fallback.csv", text="a"); wait()
S.downloads_dir = real
check("Save As box fails: the file goes to Downloads instead", os.path.isfile(os.path.join(d, "fallback.csv")) and got[-1]["level"] == "info")

print("ALL OK" if not fails else "FAILED"); sys.exit(1 if fails else 0)
