"""Discone Memory SCAN (20 Dec): memory channels grouped into the fewest windows, found in one FFT, own mode and name."""
import sys, time
sys.path.insert(0, ".")
import numpy as np
from andysdr import rx3
from andysdr.rx3 import scan_window_hits, plan_memory_windows, FS


def test_plan_groups_and_avoids_dc():
    fr = [433_500_000, 433_550_000, 433_800_000, 446_006_250, 446_100_000, 453_700_000, 118_000_000]
    plan = plan_memory_windows(fr)
    assert sum(len(g) for _c, g in plan) == len(set(fr))
    assert len(plan) == 4, plan                                            # 118, 433.x (3), 446.x (2), 453.7
    half = FS * 0.42 - 6000
    for c, g in plan:
        assert all(abs(f - c) <= half for f in g), (c, g)
        assert all(abs(f - c) > 15000 for f in g), (c, g)                 # never on the DC spike
    assert plan_memory_windows([]) == []
    c, g = plan_memory_windows([100_000_000])[0]
    assert abs(g[0] - c) > 15000                                           # a lone channel is moved off the centre


def test_hit_with_few_channels():
    rng = np.random.default_rng(3)
    n = FS // 10
    t = np.arange(n) / FS
    fr = [433_500_000, 433_650_000]
    c, g = plan_memory_windows(fr)[0]
    x = (rng.normal(size=n) + 1j * rng.normal(size=n)).astype(np.complex64) * 0.01
    x += (0.05 * np.exp(2j * np.pi * (433_650_000 - c) * t)).astype(np.complex64)
    old, _ = scan_window_hits(x, FS, c, g)                                 # 2 channels: the old floor (their own median) hides it
    new, _ = scan_window_hits(x, FS, c, g, floor_from="spectrum")
    assert [h[0] for h in new] == [433_650_000], new
    q = (rng.normal(size=n) + 1j * rng.normal(size=n)).astype(np.complex64) * 0.01
    assert scan_window_hits(q, FS, c, g, floor_from="spectrum")[0] == []   # quiet: no false hit


class Mem:
    def __init__(self, ents): self.ents = ents
    def scan_list(self, only_bank=None): return [(0, i, e) for i, e in enumerate(self.ents)]


class Sets(dict):
    def save(self): pass


class Radio:
    def __init__(self, ents):
        self.s = Sets({"rx3_enabled": True, "rx3_device": "rtlsdr:x"})
        self.memory = Mem(ents)
    def _emit(self, *a, **k): pass


def test_channels_and_config():
    ents = [{"freq": 433_500_000, "mode": "NFM", "name": "Rep A"}, {"freq": 118_000_000, "mode": "AM", "name": "Air"},
            {"freq": 7_100_000, "mode": "USB", "name": "HF"}, {"freq": 433_500_000, "mode": "NFM", "name": "dup"},
            {"freq": 98_000_000, "mode": "WFM", "name": "FM"}, {"freq": 446_000_000, "mode": "DIG", "name": "Dig"}]
    r = rx3.Rx3(Radio(ents))
    ch = r.memory_scan_channels()
    assert [c[0] for c in ch] == [433_500_000, 118_000_000, 98_000_000, 446_000_000], ch     # HF and the duplicate are left out
    assert dict((f, m) for f, m, _n in ch)[118_000_000] == "AM"
    assert r.cfg()["scan_src"] == "range"
    r.restart = lambda: None
    r.configure(job="scan", scan_src="memory")
    assert r.cfg()["scan_src"] == "memory" and r.cfg()["job"] == "scan"
    r.configure(job="scan", scan_lo=144e6, scan_hi=146e6)                   # SRCH afterwards goes back to a range
    assert r.cfg()["scan_src"] == "range"
    empty = rx3.Rx3(Radio([{"freq": 7_100_000, "mode": "USB", "name": "HF"}]))
    empty.restart = lambda: None
    try:
        empty.configure(job="scan", scan_src="memory")
        assert False, "should refuse an empty memory scan"
    except ValueError as e:
        assert "No memory channels" in str(e)
    assert empty.cfg()["job"] != "scan"                                    # and nothing was changed


def test_loop_parks_with_mode_and_name():
    """_scan_window on a memory scan: a signal on one channel parks there, with that channel's mode and name."""
    class D:
        def __init__(self): self.c = []
        def set_center(self, c): self.c.append(c)

    class M:
        def __init__(self): self.m = None
        def set_mode(self, m): self.m = m

    ents = [{"freq": 433_500_000, "mode": "NFM", "name": "Rep A"}, {"freq": 433_650_000, "mode": "AM", "name": "Air B"},
            {"freq": 446_006_250, "mode": "NFM", "name": "PMR 1"}]
    r = rx3.Rx3.__new__(rx3.Rx3)
    r.s = Sets({"rx3_scan_sq": -45.0})
    r.radio = Radio(ents)
    r.cfg = lambda: {"scan_lo": 144e6, "scan_hi": 146e6, "scan_step": 12500.0, "scan_mode": "NFM", "scan_sq": -45.0}
    r.dev, r._push, r._log, r._auto_reset, r._scan_tune = D(), (lambda: None), (lambda *a: None), (lambda: None), (lambda: None)
    r.mrx = M()
    chs = r.memory_scan_channels()
    plan = plan_memory_windows([f for f, _m, _n in chs])
    r.scan_mem, r.scan_mode_now = True, None
    r.scan_centres = [f for _c, g in plan for f in g]
    r.scan_windows = [float(c) for c, _g in plan]
    r.scan_names = {f: n for f, _m, n in chs}
    r.scan_modes = {f: m for f, m, _n in chs}
    r.scan_wi = r.scan_pass = 0
    r.scan_parked, r.scan_hits = False, []
    r._win_tune()
    assert r.center == r.scan_windows[0]                                    # no odd-pass shift on a memory scan
    rng = np.random.default_rng(5)
    n = FS // 10
    t = np.arange(n) / FS
    noise = lambda: (rng.normal(size=n) + 1j * rng.normal(size=n)).astype(np.complex64) * 0.01
    r._scan_window(noise(), 0.0)
    assert not r.scan_parked and r.scan_wi == 1                             # quiet window: on to the next
    x = noise() + (0.05 * np.exp(2j * np.pi * (433_650_000 - r.scan_windows[0]) * t)).astype(np.complex64)
    r.scan_wi = 0
    r.center = int(r.scan_windows[0])
    r._scan_window(x, 1.0)
    assert r.scan_parked and r.scan_freq == 433_650_000, (r.scan_parked, r.scan_freq)
    assert r.scan_mode_now == "AM" and r.mrx.m == "AM", (r.scan_mode_now, r.mrx.m)   # that channel's own mode
    assert "Air B" in r.detail, r.detail
    assert r._scan_mode() == "AM"


if __name__ == "__main__":
    test_plan_groups_and_avoids_dc(); test_hit_with_few_channels(); test_channels_and_config(); test_loop_parks_with_mode_and_name(); print("ok")
