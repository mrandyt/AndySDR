"""Mid-pass 'hears only itself' check (3 Dec 18:58: the RSP2 sat 40 dB below its usual noise for a whole pass)."""
import os
import tempfile

from andysdr import health as H


def make():
    cls = next(v for v in vars(H).values() if isinstance(v, type) and hasattr(v, "pass_noise"))
    return cls(os.path.join(tempfile.mkdtemp(), "h.json"))


def test_deaf():
    h = make()
    assert not h.deaf("rx1", -98, 80)                 # no history yet: never judged
    for n in (-57, -58, -56):
        h.pass_noise("rx1", n, 80)
    assert h.deaf("rx1", -98, 80)                     # 40 dB below usual
    assert not h.deaf("rx1", -60, 80)                 # normal
    assert not h.deaf("rx1", -98, 60)                 # other gain: no history
    assert not h.deaf("rx1", None, 80)
    assert len(h.hist["rx1|80"]) == 3                 # the check changes nothing


if __name__ == "__main__":
    test_deaf()
    print("ok")
