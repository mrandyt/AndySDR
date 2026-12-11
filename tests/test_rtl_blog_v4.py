"""RTL-SDR Blog V4 detection: HF 0.5 MHz with no direct sampling option; other dongles unchanged."""
from andysdr.devices import RtlNativeDevice, is_blog_v4_label, rtl_min_hz


def test_v4_label():
    assert is_blog_v4_label("RTLSDRBlog Blog V4 :: 00000001")
    assert is_blog_v4_label("USB position #2 – RTLSDRBlog Blog V4L (no serial)")
    assert not is_blog_v4_label("Nooelec NESDR SMArt v5 :: DISCONE")
    assert not is_blog_v4_label("RTLSDRBlog Blog V3 :: 1")


def test_v4_range_and_settings():
    v4 = RtlNativeDevice(0, "1", "RTLSDRBlog Blog V4 :: 1")
    nes = RtlNativeDevice(1, "DISCONE", "Nooelec NESDR SMArt v5 :: DISCONE")
    assert v4.freq_range()[0] == 0.5e6 and rtl_min_hz(v4) == 0.5e6
    assert nes.freq_range()[0] == 24e6 and rtl_min_hz(nes) == 24e6
    assert not any(x["key"] == "direct_samp" for x in v4.extra_settings())
    assert any(x["key"] == "direct_samp" for x in nes.extra_settings())
    assert rtl_min_hz(None) == 24e6


if __name__ == "__main__":
    test_v4_label(); test_v4_range_and_settings(); print("ok")
