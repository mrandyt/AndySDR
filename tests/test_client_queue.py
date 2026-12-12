"""A slow screen must not fall seconds behind: waterfall frames are dropped early, control frames always get through."""
import asyncio, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from andysdr.server import Client

fails = []
def check(name, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + name, "" if ok else extra)
    if not ok: fails.append(name)

async def main():
    c = Client(None, None, "test"); c.authed = True
    for i in range(50):
        c.push(("spec", i), droppable=True)          # the screen is not reading: 50 waterfall rows arrive
    check("waterfall frames waiting for a slow screen stay few (low lag)", c.q.qsize() == Client.LIVE_MAX, c.q.qsize())
    c.push(("status", 1), droppable=False)
    check("a status / control frame still gets in behind them", c.q.qsize() == Client.LIVE_MAX + 1)
    for i in range(200):
        c.push(("audio", i), droppable=False)        # audio and control are never dropped for lag ...
    check("... and the queue still never grows past its size", c.q.qsize() == 120, c.q.qsize())
    got = [c.q.get_nowait() for _ in range(c.q.qsize())]
    check("the newest control frame is kept when it is full", got[-1] == ("audio", 199))
    c2 = Client(None, None, "test"); c2.authed = True
    for i in range(3):
        c2.push(("spec", i)); c2.q.get_nowait()       # a screen that keeps up loses nothing
    check("a screen that keeps up gets every frame", getattr(c2, "dropped", 0) == 0)

asyncio.run(main())
print("ALL PASS" if not fails else "FAILED: " + "; ".join(fails))
sys.exit(1 if fails else 0)
