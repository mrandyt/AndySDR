"""24 Dec 2026 (Andy: SDR++ "seems more sensitive than what we use"): the fine waterfall row, and its route to the screen."""
import struct
import numpy as np
from andysdr import receivers, server
from andysdr.dsp import DISP_MIN_DB, DisplaySpectrum, Receiver, Spectrum, display_bytes, pool_max

FS = 2_400_000
rng = np.random.default_rng(1)


def block(db_per_hz_snr, f=300_000):
    n = FS // 20
    noise = (rng.normal(size=n) + 1j * rng.normal(size=n)) * np.sqrt(0.5) * 1e-2
    amp = 1e-2 * np.sqrt(10 ** (db_per_hz_snr / 10) / FS)
    return (noise + amp * np.exp(2j * np.pi * f / FS * np.arange(n))).astype(np.complex64)


def height(db):
    n = len(db)
    k = int(round(n / 2 + 300_000 / FS * n))
    return db[k - 3:k + 4].max() - 10 * np.log10(np.mean(10 ** (np.delete(db, np.arange(n // 2 - 99, n // 2 + 99)) / 10)))


def test_weak_carrier_stands_higher():
    s, d = Spectrum(4096), DisplaySpectrum()
    for _ in range(20):
        x = block(34)
        a = s.process(x, 0.6)
    old, new = height(a), np.mean([height(d.process(block(34))) for _ in range(20)])
    print(f"weak carrier above the noise: normal row {old:.1f} dB, fine row {new:.1f} dB")
    assert new > old + 8


def test_levels_agree_and_short_blocks():
    x = block(80)
    a, b = Spectrum(4096).process(x), DisplaySpectrum().process(x)
    assert abs(a.max() - b.max()) < 1.5 and len(b) == 65536         # the same carrier reads the same dB
    assert len(DisplaySpectrum().process(x[:12000])) == 16384 and DisplaySpectrum().process(x[:10]) is None
    assert DisplaySpectrum().process(np.full(5000, np.nan, np.complex64)) is None


def test_bytes_and_pool():
    v = np.frombuffer(display_bytes(np.array([-130.0, -70.0, -10.0]), -130, -10), np.uint8) * (170 / 255) + DISP_MIN_DB
    assert np.allclose(v, [-130, -70, -10], atol=0.7)
    d = np.zeros(65536, np.uint8); d[40001] = 200
    p = np.frombuffer(pool_max(d.tobytes(), 4096), np.uint8)
    assert len(p) == 4096 and p[40001 // 16] == 200 and pool_max(b"abc", 4096) == b"abc"


def test_only_screens_that_ask_get_it():
    Srv = [v for v in vars(server).values() if isinstance(v, type) and hasattr(v, "_broadcast_old")][0]

    class C:
        def __init__(self, view, fine=0):
            self.view, self.fine, self.audio, self.got = view, fine, True, []

        def push(self, f, droppable=True):
            self.got.append(f)

    old, tagged, new, phone, other = C(None), C("lband"), C(None, 65536), C(None, 4096), C("discone", 65536)
    fake = type("F", (), {})()
    fake.clients = {old, tagged, new, phone, other}
    fake._broadcast_old = lambda k, p, t: Srv._broadcast_old(fake, k, p, t)
    Srv._broadcast(fake, "spectrum", {"center": 1.0, "fs": 2.0, "freq": 3.0, "data": bytes(4096), "fine": bytes(65536)})
    assert [len(c.got) for c in (old, tagged, new, phone, other)] == [1, 1, 1, 1, 0]
    raw = new.got[0][10:]
    assert struct.unpack("<BBdddI", raw[:30]) == (8, 0, 1.0, 2.0, 3.0, 4096) and len(raw) == 30 + 4096 + 65536
    assert len(phone.got[0]) < 8300 and old.got[0][4] == 1 and tagged.got[0][4] == 6
    r = type("R", (), {})(); Srv._fine_views(fake, r)
    assert r.fine_views == {"lband", "discone"}


def test_squelch_does_not_move_the_level():
    """24 Dec, Andy: the signal strength seemed to move with the squelch on DMR."""
    n = 960_000 // 20
    got = []
    for sq in (-119, -80, -40, -5):
        rx = Receiver(960_000); rx.set_mode("DIG"); rx.squelch_db = sq
        g = np.random.default_rng(5); t = np.arange(n * 24)
        x = (0.05 * np.exp(2j * np.pi * 0.1 * t) * ((t / 960_000) % 0.06 < 0.03) + 1e-3 * g.normal(size=len(t))).astype(np.complex64)
        got.append([rx.process(x[i * n:(i + 1) * n], 96_000)["level_db"] for i in range(24)])
    print("DMR handset level, block to block:", np.round(got[0][6:14], 1))
    assert np.allclose(got[0], got[1]) and np.allclose(got[0], got[2]) and np.allclose(got[0], got[3])


def test_meter_is_steady_on_dmr():
    from andysdr.dsp import MeterHold
    g, m, n = np.random.default_rng(5), MeterHold(), 960_000 // 20
    rx = Receiver(960_000); rx.set_mode("DIG")
    t = np.arange(n * 40)
    x = (0.05 * np.exp(2j * np.pi * 0.1 * t) * ((t / 960_000) % 0.06 < 0.03) + 1e-3 * g.normal(size=len(t))).astype(np.complex64)
    raw = [rx.process(x[i * n:(i + 1) * n], 96_000)["level_db"] for i in range(40)]
    shown = [m.feed(v, i * 0.05) for i, v in enumerate(raw)][10:]
    print(f"DMR meter swing: was {np.ptp(raw[10:]):.1f} dB, now {np.ptp(shown):.1f} dB")
    assert np.ptp(raw[10:]) > 1.5 and np.ptp(shown) < 0.3
    assert m.feed(-90, 3.0) == -90                                  # and it lets go when the signal does


if __name__ == "__main__":
    for k, f in list(globals().items()):
        if k.startswith("test_"):
            f(); print("PASS", k)
