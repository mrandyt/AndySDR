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


if __name__ == "__main__":
    test_auto_starts_and_respects_user(); test_unstable_only_labels(); test_retune_resets(); print("ok")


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
