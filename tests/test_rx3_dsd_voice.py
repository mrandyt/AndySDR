"""Discone: DSD-FME's decoded voice is what gets played (it used to play only the raw digital 'tones')."""
import sys, time, tempfile
sys.path.insert(0, ".")
import numpy as np
from andysdr import rx3, meteorscatter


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


class Voice:
    def take(self, n): return np.full(n, 0.25, np.float32)       # "decoded voice": a constant, easy to recognise


class Dec:
    active, sub, dsd_audio = "dsd", "auto", Voice()
    def feed(self, out): pass
    def stop(self): self.active = None
    def dsd_recent_sync(self, s): return True


class Radio:
    def __init__(self):
        self.s = {"rx3_enabled": True, "rx3_device": "rtlsdr:x", "auto_identify": False, "mute_digital_audio": True}
        self.meteors = meteorscatter.MeteorCounter(tempfile.mkdtemp()); self.ev = []
    def _emit(self, k, p):
        if k == "audio3": self.ev.append(p)


def test_voice_played():
    r = Radio(); x = rx3.Rx3(r); x.candidates = lambda force=False: [Dev()]
    x.manual_tune(freq=167_925_000, mode="DIG"); x.m_sq = -120
    x.decoders = Dec(); x.want_audio = True
    x.restart(); time.sleep(4); x.stop()
    pcm = np.frombuffer(b"".join(r.ev[-5:]), "<i2")
    assert len(pcm) > 1000
    assert abs(float(np.median(pcm)) - 0.25 * 32767) < 50, float(np.median(pcm))     # the voice, not the raw signal


if __name__ == "__main__":
    test_voice_played(); print("ok")
