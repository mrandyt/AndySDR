"""Audit fixes (12 Dec): REC on the discone records the discone; store() can take another receiver's frequency."""
import os, sys, time, tempfile, wave
sys.path.insert(0, ".")
os.environ["ANDYSDR_DATA"] = tempfile.mkdtemp()
import numpy as np
from andysdr import rx3, meteorscatter, config


class Dev:
    key, label = "rtlsdr:x", "fake"
    def __init__(self): self.center = 0; self.n = 0; self.t0 = None
    def set_sample_rate(self, r): pass
    def set_center(self, f): self.center = f
    def open(self): pass
    def close(self): pass
    def set_gain(self, g): pass
    def read(self, n):
        n = 96000
        if self.t0 is None: self.t0 = time.time()
        due = self.t0 + (self.n + n) / rx3.FS
        time.sleep(max(0, due - time.time())); self.n += n
        return (0.05 * (np.random.randn(n) + 1j * np.random.randn(n))).astype(np.complex64)


class Radio:
    def __init__(self):
        self.s = {"rx3_enabled": True, "rx3_device": "rtlsdr:x", "auto_identify": False}
        self.meteors = meteorscatter.MeteorCounter(tempfile.mkdtemp()); self.ev = []
    def _emit(self, k, p): self.ev.append(k)


def test_discone_record():
    d = tempfile.mkdtemp(); config_dir = config.data_dir
    rx3_data = d
    import andysdr.config as cfg
    cfg.data_dir = lambda: d
    try:
        r = Radio(); x = rx3.Rx3(r); x.candidates = lambda force=False: [Dev()]
        try:
            x.record(True); assert False, "must refuse when not tuned by hand"
        except ValueError:
            pass
        x.manual_tune(freq=167_925_000, mode="NFM"); x.m_sq = -120
        x.restart(); time.sleep(1.5)
        x.record(True); assert x.status()["recording"]
        time.sleep(3)
        x.record(False); assert not x.status()["recording"]
        x.stop()
        files = os.listdir(os.path.join(d, "recordings"))
        assert len(files) == 1 and files[0].endswith("167.9250MHz_discone.wav"), files
        w = wave.open(os.path.join(d, "recordings", files[0])); n = w.getnframes() / w.getframerate(); w.close()
        assert 2.0 < n < 4.5, n                                  # about 3 s of sound, and not sent to the speakers (audio off)
        assert "audio3" not in r.ev
    finally:
        cfg.data_dir = config_dir


def test_store_other_receiver():
    from andysdr.engine import Radio as Engine
    e = Engine.__new__(Engine)
    stored, ev = {}, []
    class Mem:
        def free_slot(self, b): return 7
        def store(self, b, slot, entry): stored.update(entry, bank=b, slot=slot); return entry
        def all(self): return {}
    class Decs: active = "wspr"
    e.memory, e.decoders, e.freq, e.mode, e.channel = Mem(), Decs(), 9_000_000, "AM", None
    e._emit = lambda k, p: ev.append(k); e._push_state = lambda f=False: None; e.call = lambda fn, *a: fn(*a)
    e.store(2, None, "", freq=167_925_000, mode="NFM", decoder="dsd")
    assert stored["freq"] == 167_925_000 and stored["mode"] == "NFM" and stored["decoder"] == "dsd" and e.channel is None
    e.store(2)
    assert stored["freq"] == 9_000_000 and stored["mode"] == "AM" and e.channel is not None


if __name__ == "__main__":
    test_discone_record(); test_store_other_receiver(); print("ok")
