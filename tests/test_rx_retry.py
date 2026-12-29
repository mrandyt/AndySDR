"""29 Dec: after an update Windows refused the discone's dongle once (rtlsdr_open -3), and it stayed off for 12 minutes with nothing in the log:
the once-a-minute retry had never worked (now - (now - 50) is never over 60).  It must work, leave a lent dongle alone, and say why."""
import logging, os, sys, threading, time, types
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from andysdr import diagnose, engine as E
from andysdr.rx3 import Rx3

fails, lines = [], []
def check(what, ok):
    print("PASS" if ok else "FAIL", what)
    if not ok: fails.append(what)
class H(logging.Handler):
    def emit(self, r): lines.append(r.getMessage())
E.log.addHandler(H()); E.log.setLevel(logging.INFO)

class Rx:
    def __init__(self, enabled=True, works_after=None, err="could not open the dongle: rtlsdr_open failed (-3)"):
        self.on, self.run, self.error, self.err, self.n, self.works_after, self.share = enabled, False, err if enabled else "", err, 0, works_after, None
    def cfg(self): return {"enabled": self.on, "device": "rtlsdr:HFV4L"}
    def restart(self):
        self.n += 1
        ok = self.works_after is not None and self.n >= self.works_after
        self.run, self.error = ok, "" if ok else self.err
class Radio:
    EXTRA_RX, RETRY_FIRST_S, RETRY_S = E.Radio.EXTRA_RX, E.Radio.RETRY_FIRST_S, E.Radio.RETRY_S
    rx_lent, _retry_receivers = E.Radio.rx_lent, E.Radio._retry_receivers
    def __init__(self, **kw): self.alerts = []; self.__dict__.update(kw)
    def _health_alert(self, t, x): self.alerts.append((t, x))
class Sync:                                                    # threads run at once in this test
    def __init__(self, target=None, name="", daemon=None, args=()): self.t = target
    def start(self): self.t()
def go(r, secs, t0=1e6):
    for t in range(0, secs, 10): r._retry_receivers(t0 + t)
real = E.threading
E.threading = types.SimpleNamespace(Thread=Sync)

r = Radio(rx3=Rx(), rx4=Rx(), rx5=Rx()); go(r, 610)
check(f"all three are tried again about once a minute ({r.rx3.n}, {r.rx4.n}, {r.rx5.n} times in 10 minutes)", all(8 <= x.n <= 10 for x in (r.rx3, r.rx4, r.rx5)))
check("the reason is in the log once, not once a minute", sum("Discone receiver is not running: could not open the dongle: rtlsdr_open failed (-3)" in x for x in lines) == 1)
check("one alert per receiver, and only after a retry has failed too", len(r.alerts) == 3)
lines.clear(); r = Radio(rx3=Rx(works_after=1)); go(r, 300)
check("a dongle that was only slow to let go is back after one try, without an alert", r.rx3.run and r.rx3.n == 1 and not r.alerts)
check("... and the log says it is running again", any("Discone receiver: running again" in x for x in lines))
r = Radio(rx3=Rx()); go(r, 20); check("not in the first 25 seconds (it may be starting, or being handed to a pass)", r.rx3.n == 0)
r = Radio(rx3=Rx(enabled=False)); go(r, 600); check("switched off: left off", r.rx3.n == 0)
busy, idle = types.SimpleNamespace(busy=lambda: True), types.SimpleNamespace(busy=lambda: False)
for what, kw in (("an ISS or space pass", {"issrx": busy, "passrx3": idle}), ("helping the dipole with a pass", {"issrx": idle, "passrx3": busy})):
    r = Radio(rx3=Rx(), **kw); go(r, 600); check(f"on loan to {what}: left alone", r.rx3.n == 0)
    r.issrx = r.passrx3 = idle; go(r, 100, 2e6); check("... and looked after again when it is given back", r.rx3.n >= 1)
r = Radio(rx3=Rx()); r.rx3.share = object(); go(r, 600); check("on loan to SDR++ on another PC: left alone", r.rx3.n == 0)
E.threading = real

# two restarts at the same moment (the retry and the end of a pass) must not open the dongle twice
x = Rx3.__new__(Rx3); inside, most = [0], [0]
def slow():
    inside[0] += 1; most[0] = max(most[0], inside[0]); time.sleep(0.05); inside[0] -= 1
x._restart = slow
ts = [threading.Thread(target=x.restart) for _ in range(5)]; [t.start() for t in ts]; [t.join() for t in ts]
check("only one restart at a time", most[0] == 1)

# Check my system
r = Radio(rx3=Rx(), rx4=Rx(enabled=False), rx5=Rx(works_after=1)); r.rx5.restart()
it = {i["id"]: i for i in diagnose.check_extra_receivers(r)}
check("Check my system: a dead discone is red, with the reason", it["rx3"]["level"] == "bad" and "-3" in it["rx3"]["detail"] and "Settings" in it["rx3"]["fix"])
check("... a working one is green, a switched-off one is not listed", it["rx5"]["level"] == "ok" and "rx4" not in it)
r.issrx = busy; check("... and a lent one is not a fault", {i["id"]: i for i in diagnose.check_extra_receivers(r)}["rx3"]["level"] == "info")
print("OK" if not fails else "FAIL", fails)
sys.exit(bool(fails))
