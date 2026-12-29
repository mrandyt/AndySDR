"""29 Dec: "Turn off" on APRS brought the sound back for three seconds, then Auto ID started the decoder again at the next packet.
A decoder that silences the sound, turned off by hand, stays off on that channel (both receivers); picking it again, another channel or an hour ends that."""
import os, sys, types
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from andysdr import autodetect, engine as E
from andysdr.autodetect import KeptOff
from andysdr.receivers import *  # noqa: F401,F403
from andysdr import receivers
from andysdr.rx3 import Rx3

fails = []
def check(what, ok):
    print("PASS" if ok else "FAIL", what)
    if not ok: fails.append(what)

APRS = {"kind": "APRS", "label": "AFSK 1200 - APRS", "stable": True, "decoder": "data", "sub": "auto"}
DMR = {"kind": "DMR", "label": "DMR digital voice", "stable": True, "decoder": "dsd", "sub": "dmr"}
class S(dict):
    def save(self): pass
class Dec:
    def __init__(self): self.active, self.sub, self.sstv = None, "auto", None
    def start(self, d, sub="auto"): self.active, self.sub = d or None, sub; return True
    def stop(self): self.active = None
    def feed(self, o): pass
    def dsd_recent_sync(self, s): return False

# ---- the discone, through the same call the screen's button makes
r = Rx3.__new__(Rx3)
r.s, r.m_freq, r.m_mode, r.manual, r._retune = S(auto_identify=True), 144_800_100, "NFM", True, False
r._push, r._log, r.decoders = (lambda: None), (lambda *a: None), Dec()
r.radio = types.SimpleNamespace(decoders=None, s=r.s); r.radio.rx3 = r
r._dec = lambda: r.decoders
r.status = lambda: {"job": "scan"}
r._auto()
disc = receivers.DisconeReceiver
adapter = disc.__new__(disc); adapter.radio = r.radio
r._auto_apply(dict(APRS)); check("discone: Auto ID starts APRS", r.decoders.active == "data")
adapter.set_decoder(""); check("discone: Turn off stops it", r.decoders.active is None)
r._auto_apply(dict(APRS)); check("discone: the next packet does not start it again", r.decoders.active is None)
r.m_freq = 144_799_500; r._auto_reset(); r._auto_apply(dict(APRS)); check("discone: nor after nudging the dial", r.decoders.active is None)
r.m_freq = 144_825_000; r._auto_reset(); r._auto_apply(dict(APRS)); check("discone: another channel is free", r.decoders.active == "data")
r.m_freq = 144_800_000; r._auto_reset(); adapter.set_decoder("data"); check("discone: you pick it yourself", r.decoders.active == "data")
r.decoder_stop(); r._auto_apply(dict(APRS)); check("discone: ... and that forgets the Turn off", r.decoders.active == "data")
adapter.set_decoder(""); r.m_freq = 167_925_000; r._auto_reset(); r._auto_apply(dict(DMR)); adapter.set_decoder(""); r._auto_apply(dict(DMR))
check("discone: DMR is not held off (it plays the calls)", r.decoders.active == "dsd")

# ---- the main receiver
class Rx:
    def set_mode(self, m): pass
    def bandwidth(self): return 12000
e = types.SimpleNamespace(decoders=Dec(), auto_owned=False, auto_failed=set(), auto_block={}, kept_off=KeptOff(), pre=[], auto_mode_prev=None, mode="NFM", freq=144_800_000, s={},
                          VHF_DECODERS=E.Radio.VHF_DECODERS, rec=None, rx=Rx(), scan={"state": "manual"}, _set_signal=lambda r: None, _push_state=lambda *a: None, _emit=lambda *a: None, call=lambda f, *a: f(*a))
E.Radio._auto_apply(e, dict(APRS)); check("main: Auto ID starts APRS", e.decoders.active == "data")
E.Radio.set_decoder(e, ""); E.Radio._auto_apply(e, dict(APRS)); check("main: Turn off stays off", e.decoders.active is None)
E.Radio.set_decoder(e, "data"); e.decoders.stop(); e.auto_owned = False; E.Radio._auto_apply(e, dict(APRS)); check("main: picking it yourself forgets that", e.decoders.active == "data")

k, real, now = KeptOff(), autodetect.time.monotonic, [1000.0]
autodetect.time = types.SimpleNamespace(monotonic=lambda: now[0])
k.off("data", 144.8e6); k.off(None, 144.8e6); k.off("dsd", 144.8e6)
check("kept for an hour, then forgotten", k.has("data", 144.8001e6) and not k.has("dsd", 144.8e6) and (now.__setitem__(0, 4700.0) or not k.has("data", 144.8e6)))
print("OK" if not fails else "FAIL", fails)
sys.exit(bool(fails))
