"""The discone goes back to the channel you were listening to after a restart / update."""
import os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from andysdr import rx3 as R

fails = []
def check(name, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + name, "" if ok else extra)
    if not ok: fails.append(name)

class S(dict):
    saves = 0
    def save(self): S.saves += 1
class Radio:
    def __init__(self, s): self.s = s
    def _emit(self, *a): pass
class Dec:
    def __init__(self, active="", sub="auto"): self.active, self.sub = active, sub

s = S()
r = R.Rx3(Radio(s))
check("a first start with nothing saved: on its job, not hand-tuned", not r.manual)
r.manual = True; r.m_freq = 167925000; r.m_mode = "DIG"; r.decoders = Dec("dsd", "auto"); r.auto = {"owned": True}
r._listen_saved_t = 0; r._push()
check("listening by hand is saved (a decoder Auto chose is not)", s.get("rx3_listen") == {"freq": 167925000, "mode": "DIG", "decoder": "", "sub": ""}, s.get("rx3_listen"))
r.auto = {"owned": False}; r._listen_saved_t = 0; r._push()
check("a decoder you picked yourself is saved with it", s["rx3_listen"]["decoder"] == "dsd")
n = S.saves
for f in range(10): r.m_freq = 167925000 + f * 12500; r._push()
check("tuning step by step does not write the settings every step", S.saves - n <= 1, S.saves - n)
time.sleep(3.3)
check("... the last channel is saved a moment later", s["rx3_listen"]["freq"] == 167925000 + 9 * 12500, s["rx3_listen"])
r2 = R.Rx3(Radio(s))
check("after a restart: back on that channel, hand-tuned, with sound", r2.manual and r2.m_freq == 167925000 + 9 * 12500 and r2.m_mode == "DIG" and r2.want_audio)
check("... and the decoder you picked is started again", r2._restore_dec == ("dsd", "auto"))
r2.manual = False; r2._listen_saved_t = 0; r2._push()
check("back to its job: nothing saved, so a restart leaves it on its job", s.get("rx3_listen") is None)
r3 = R.Rx3(Radio(s))
check("... and it does", not r3.manual)
s2 = S(rx3_listen={"freq": "rubbish"}); r4 = R.Rx3(Radio(s2))
check("a damaged saved value is ignored", not r4.manual)

print("ALL PASS" if not fails else "FAILED: " + "; ".join(fails))
os._exit(1 if fails else 0)
