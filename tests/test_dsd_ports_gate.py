"""13 Dec: two decoder managers must not share the DSD-FME audio port; the decoder gate opens on a signal above the noise
floor even under a high squelch, and stays shut on noise."""
import sys, socket
sys.path.insert(0, ".")
import numpy as np
from andysdr.decoders import TcpAudioServer, DecoderManager

a = TcpAudioServer(7355); b = TcpAudioServer(7355)
assert a.port != b.port, (a.port, b.port)
a.start(); b.start()
ca = socket.create_connection(("127.0.0.1", a.port)); cb = socket.create_connection(("127.0.0.1", b.port))
import time; time.sleep(0.2)
a.send(b"AAAA"); b.send(b"BBBB")
assert ca.recv(4) == b"AAAA" and cb.recv(4) == b"BBBB"     # each decoder hears its own receiver
a.stop(); b.stop()

m = DecoderManager.__new__(DecoderManager)
noise = [-61.0 + float(x) for x in np.random.default_rng(1).normal(0, 0.4, 400)]
opened = sum(m._dsd_above_floor({"level_db": v}) for v in noise)
assert opened <= 2, opened                                  # noise alone: shut
burst = [m._dsd_above_floor({"level_db": -54.0}) for _ in range(60)]    # 7 dB up, under a -52 dB squelch
assert all(burst), burst.count(False)
back = [m._dsd_above_floor({"level_db": v}) for v in noise[:50]]
assert sum(back) <= 1
print("dsd ports + floor gate ok")
