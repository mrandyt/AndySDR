AndySDR – codecs folder
=======================

This folder is empty on purpose. AndySDR ships no voice codec and never includes one.

AndySDR looks in this folder for codec files (AMBE / mbelib / vocoder libraries) that someone has added
themselves. If it finds one, the L-band (AERO / STD-C) panel says so and shows its name.

L-band voice channels (AERO-C cockpit calls) are shown as "voice / call channel - not decoded". AndySDR
does not play them, with or without a codec here. Aircraft and ship DATA (AERO / STD-C messages) needs
no codec and decodes without anything in this folder.

Anything you add here is your own responsibility: in the UK, listening to or using the content of
private communications you are not meant to receive is an offence (Wireless Telegraphy Act 2006, s.48).
