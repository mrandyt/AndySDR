from andysdr.engine import Radio


class Dev:
    def __init__(self):
        self.g = None
    def set_gain(self, g):
        self.g = g


def make():
    r = Radio.__new__(Radio)
    r.s = {"rf_gain": 40.0, "hf_gain": {}}
    r.dev = Dev()
    r.job_gain = None
    r._push_state = lambda *a: None
    return r


def test_hf_gain_memory():
    r = make()
    r._hf_gain_switch(True, "Antenna A")          # first time on HF: nothing saved yet, knob stays
    assert r.s["rf_gain"] == 40.0
    r.s["hf_gain"] = {"Antenna A": 75.0}          # what set_gain stores while on HF
    r._hf_gain_switch(False, "Antenna B")
    assert r.s["rf_gain"] == 40.0
    r._hf_gain_switch(True, "Antenna A")
    assert r.s["rf_gain"] == 75.0 and r.dev.g == 75.0
    r._hf_gain_switch(False, "Antenna B")
    assert r.s["rf_gain"] == 40.0 and r.dev.g == 40.0
