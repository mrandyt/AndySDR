"""Discone Auto ID: a stable identification starts the decoder; your own decoder is never swapped; retune resets."""
import sys
sys.path.insert(0, ".")
from andysdr.rx3 import Rx3


class S(dict):
    def save(self): pass


class Dec:
    def __init__(self): self.active, self.sub, self.fed = None, "auto", 0
    def start(self, d, sub): self.active, self.sub = d, sub; return True
    def stop(self): self.active = None
    def feed(self, o): self.fed += 1
    def dsd_recent_sync(self, s): return False


def make():
    r = Rx3.__new__(Rx3)
    r.s = S(auto_identify=True)
    r.m_freq, r.m_mode, r.manual, r._retune = 167_925_000, "NFM", True, False
    r._push = lambda: None
    r.logs = []
    r._log = r.logs.append
    r.decoders = Dec()
    r.radio = type('R', (), {'decoders': None})()
    r._dec = lambda: r.decoders
    r._auto()
    return r


def test_auto_starts_and_respects_user():
    r = make()
    r.auto["pre"].extend([{}, {}])
    r._auto_apply({"kind": "DMR", "label": "DMR digital voice", "stable": True, "decoder": "dsd", "sub": "dmr"})
    assert r.decoders.active == "dsd" and r.auto["owned"] and r.decoders.fed == 2
    r._auto_apply({"kind": "FM voice", "label": "Analogue FM voice", "stable": True, "decoder": "", "sub": ""})
    assert r.decoders.active is None and not r.auto["owned"]           # back to plain voice: Auto's decoder stops
    r.decoder_start("pager")                                              # you choose a decoder
    r._auto_apply({"kind": "DMR", "label": "DMR", "stable": True, "decoder": "dsd", "sub": "dmr"})
    assert r.decoders.active == "pager"                                   # ...and Auto leaves it alone


def test_unstable_only_labels():
    r = make()
    r._auto_apply({"kind": "POCSAG", "label": "POCSAG pager", "stable": False, "decoder": "pager"})
    assert r.decoders.active is None and r.signal["label"] == "POCSAG pager"


def test_retune_resets():
    r = make()
    r._auto_apply({"kind": "DMR", "label": "DMR", "stable": True, "decoder": "dsd", "sub": "dmr"})
    g = r.auto["gen"]
    r._auto_reset()
    assert r.auto["gen"] == g + 1 and r.decoders.active is None and r.signal is None


def test_button_during_auto_start_wins():
    """14 Dec, 453.200: NXDN pressed while Auto ID was starting its own decoder - Auto's start landed on top and
    claimed it. Auto's start now re-checks under the lock: a decoder you started is never replaced or claimed."""
    import threading, time
    r = make()
    r.auto["owned"] = True                       # Auto's decoder was running (DSD auto)
    r.decoders.active, r.decoders.sub = "dsd", "auto"
    slow_start = r.decoders.start
    def start(d, sub):                           # Auto's start takes a moment: the button arrives meanwhile
        time.sleep(0.2)
        return slow_start(d, sub)
    r.decoders.start = start
    t = threading.Thread(target=lambda: r.decoder_start("pager", "auto", auto=True))
    t.start(); time.sleep(0.05)
    r.decoder_start("dsd", "nxdn96")             # your button, while Auto's start is under way
    t.join()
    assert (r.decoders.active, r.decoders.sub) == ("dsd", "nxdn96") and not r.auto["owned"]
    # ...and a later Auto decision leaves it alone
    assert r.decoder_start("dsd", "auto", auto=True) is False
    assert r.decoders.sub == "nxdn96"


if __name__ == "__main__":
    test_auto_starts_and_respects_user(); test_unstable_only_labels(); test_retune_resets()
    test_button_during_auto_start_wins(); print("ok")


def test_mode_follows_band():
    r = make()
    r._min_hz = lambda: 24e6
    r.m_mode = "WFM"
    r.manual_tune(freq=167_812_500)
    assert r.m_mode == "NFM", r.m_mode                   # a PMR channel is not broadcast FM
    r.manual_tune(freq=124_000_000)
    assert r.m_mode == "AM", r.m_mode                    # airband
    f = r.m_freq
    r.manual_tune(mode="NFM")
    assert r.m_freq == f                                 # a MODE press no longer jumps to 145.5 MHz


if __name__ == "__main__":
    test_mode_follows_band(); print("ok mode")

# 13 Dec: Auto ID named a TETRA carrier on the discone (453.700 MHz) but the discone could not run the TETRA decoder
from andysdr import rx3 as _R
assert "tetra" in _R.DISCONE_DECODERS and _R.DEC_MODE["tetra"] == "DIG25", "TETRA decodes on the discone, in the 25 kHz mode"
assert "tetrapol" in _R.DISCONE_DECODERS
from andysdr.dsp import Receiver as _Rx
import numpy as _np
_r = _Rx(960000); _r.set_mode("DIG25")
_o = _r.process((_np.random.randn(96000) + 1j * _np.random.randn(96000)).astype(_np.complex64) * 0.01, 100000)
assert _o.get("iq48") is not None and len(_o["iq48"]) > 0, "the discone's receiver gives the TETRA decoder its 48 kS/s samples"
print("ok tetra on the discone")

# 13 Dec: on 454.100 MHz Auto took a burst for SSTV, started it and switched the discone to USB
_r = make(); _r.m_freq = 454100000; _r.m_mode = "NFM"
_r._auto_apply({"kind": "SSTV", "label": "SSTV picture", "stable": True, "decoder": "sstv", "sub": ""})
assert _r.decoders.active is None and _r.m_mode == "NFM", "no SSTV (or other HF mode) started by Auto on UHF"
assert _r.signal and _r.signal["kind"] == "SSTV", "... it is still shown as what Auto heard"
_r2 = make(); _r2.m_freq = 28680000; _r2.m_mode = "USB"
_r2._auto_apply({"kind": "SSTV", "label": "SSTV picture", "stable": True, "decoder": "sstv", "sub": ""})
assert _r2.decoders.active == "sstv", "on 10 m (below 30 MHz) Auto still starts SSTV"
print("ok no HF modes on UHF")

# 13 Dec, 453.100 MHz: Auto flipped DMR <-> TETRA every few seconds, restarting the decoder each time (nothing heard)
import time as _t
_f = make(); _f.m_freq = 453100000
_f._auto_apply({"kind": "P25 / DMR", "label": "DMR", "stable": True, "decoder": "dsd", "sub": "auto"})
_f._auto_apply({"kind": "TETRA", "label": "TETRA", "stable": True, "decoder": "tetra", "sub": "auto"})
assert _f.decoders.active == "dsd", "a moment later a different guess does not swap the decoder"
_f.auto["t_started"] = _t.time() - 60
_f.s["dsd_memory"] = {"453100": ["-fs"]}
_f._auto_apply({"kind": "TETRA", "label": "TETRA", "stable": True, "decoder": "tetra", "sub": "auto"})
assert _f.decoders.active == "dsd", "a channel whose digital voice locked here before keeps its decoder"
_f.s["dsd_memory"] = {}
_f._auto_apply({"kind": "TETRA", "label": "TETRA", "stable": True, "decoder": "tetra", "sub": "auto"})
assert _f.decoders.active == "tetra", "an unknown channel can still change decoder after the hold time"
print("ok no flip-flopping")

# 13 Dec (later): with the decoder OFF between calls, the next burst on known-DMR 453.100 read as TETRA and started TETRA
_g = make(); _g.m_freq = 453100000; _g.s["dsd_memory"] = {"453100": ["-ft"]}
_g._auto_apply({"kind": "TETRA", "label": "TETRA", "stable": True, "decoder": "tetra", "sub": "auto"})
assert _g.decoders.active == "dsd", "a known digital-voice channel starts its DMR decoder, not TETRA"
_g.auto["t_started"] = _t.time() - 60
_g._auto_apply({"kind": "NXDN / dPMR", "label": "NXDN", "stable": True, "decoder": "dsd", "sub": "nxdn48"})
assert _g.decoders.active == "dsd" and getattr(_g.decoders, "sub", "auto") == "auto", "an NXDN guess does not restart it"
print("ok known channel keeps digital voice")

# 13 Dec: pressing DMR while DMR already ran restarted it (4 restarts in 15 s on 167.925)
_h = make(); _h.m_freq = 167925000
_n = {"c": 0}; _orig = _h.decoders.start
def _cnt(d, sub): _n["c"] += 1; return _orig(d, sub)
_h.decoders.start = _cnt
_h.decoder_start("dsd", "dmr"); _h.decoder_start("dsd", "dmr"); _h.decoder_start("dsd", "dmr")
assert _n["c"] == 1, f"the running decoder is not restarted by pressing it again ({_n['c']} starts)"
_h.decoder_start("dsd", "nxdn48")
assert _n["c"] == 2, "a different type still switches"
print("ok same decoder press keeps it running")
