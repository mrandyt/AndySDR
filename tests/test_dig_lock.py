"""Once a digital 4FSK mode has settled (DMR, P25, NXDN, dPMR), a flip to another one from the same family
must hold for SWITCH_RUN results in a row before it takes over. Other kinds switch as before."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from andysdr.autodetect import SignalClassifier, SWITCH_RUN

fails = 0


def check(name, ok, extra=""):
    global fails
    print(("PASS " if ok else "FAIL ") + name, "" if ok else extra)
    fails += 0 if ok else 1


def res(kind, conf=0.8):
    return {"kind": kind, "conf": conf, "label": kind, "decoder": "dsd", "sub": "auto", "mode": None}


# 1. P25 settles, then a brief NXDN blip (the 167.925 MHz pattern) does not take over
c = SignalClassifier()
for _ in range(4):
    last = c.decide(res("P25 / DMR"))
check("P25 / DMR settles", last["kind"] == "P25 / DMR" and last["stable"] is True, str(last))
for k in ["NXDN / dPMR", "NXDN / dPMR", "P25 / DMR"]:
    out = c.decide(res(k))
check("two NXDN blips do not switch the mode", out["kind"] == "P25 / DMR", str(out))

# 2. a real change holds for SWITCH_RUN results in a row and then takes over
c = SignalClassifier()
for _ in range(4):
    c.decide(res("P25 / DMR"))
out = None
for i in range(SWITCH_RUN):
    out = c.decide(res("NXDN / dPMR"))
check("a sustained change of mode is accepted after %d results" % SWITCH_RUN, out["kind"] == "NXDN / dPMR", str(out))

# 3. a kind outside the family is not held back
c = SignalClassifier()
for _ in range(4):
    c.decide(res("P25 / DMR"))
out = c.decide(res("POCSAG"))
check("a non-digital kind is not held back", out["kind"] == "POCSAG", str(out))

# 4. a fresh classifier still settles on the first clear answer
c = SignalClassifier()
out = None
for _ in range(3):
    out = c.decide(res("DMR"))
check("DMR settles from cold", out["kind"] == "DMR" and out["stable"] is True, str(out))


# 5. a squelch gap (the control channel goes quiet between bursts) must not forget the settled mode
fails = 0
c = SignalClassifier()
for _ in range(4):
    c.decide(res("P25 / DMR"))
c.reset()                                    # squelch closed and reopened
out = None
for k in ["NXDN / dPMR", "P25 / DMR", "NXDN / dPMR", "NXDN / dPMR"]:
    out = c.decide(res(k))
check("the mode survives a squelch gap", out["kind"] == "P25 / DMR", str(out))

# 6. a retune does forget it, so a new signal gets a fresh decision
c.reset(forget=True)
for _ in range(3):
    out = c.decide(res("NXDN / dPMR"))
check("a retune forgets the mode, so the new signal is taken as found", out["kind"] == "NXDN / dPMR", str(out))
print("ALL PASSED" if fails == 0 else f"{fails} FAILED")
sys.exit(1 if fails else 0)
