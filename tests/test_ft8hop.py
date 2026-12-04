from andysdr import ft8hop


def test_hop():
    h = ft8hop.Hopper()
    assert h.start(11, 0) == ("10m", 28074000, "ft8")
    assert h.tick(11, 60) is None
    for _ in range(10):
        h.heard()
    assert h.tick(11, 901) == ("10m", 28124600, "wspr")  # busy: stays on 10 m, WSPR's turn
    assert h.tick(11, 1802) == ("10m", 28074000, "ft8")  # then FT8 again
    assert h.tick(11, 2703) == ("12m", 24915000, "ft8")  # quiet for 15 min of FT8: next band
    assert h.tick(16, 2800) == ("20m", 14074000, "ft8")  # afternoon list: back to its best band
    h.stop()
    assert h.tick(22, 9999) is None


if __name__ == "__main__":
    test_hop()
    print("ok")
