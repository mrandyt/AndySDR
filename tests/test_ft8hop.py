from andysdr import ft8hop


def test_hop():
    h = ft8hop.Hopper()
    assert h.start(11, 0) == ("10m", 28074000)
    assert h.tick(11, 60) is None
    for _ in range(10):
        h.heard()
    assert h.tick(11, 901) is None                       # busy: stays
    assert h.tick(11, 1802) == ("12m", 24915000)         # quiet for 15 min: next band
    assert h.tick(16, 1900) == ("20m", 14074000)         # afternoon list: back to its best band
    h.stop()
    assert h.tick(22, 9999) is None


if __name__ == "__main__":
    test_hop()
    print("ok")
