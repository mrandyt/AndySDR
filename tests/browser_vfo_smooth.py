"""23 Dec 2026 (Andy): SDR++'s "vfo movement ... it's more smooth than ours is". The red line and the readout now move at
once when you tune, and slide there, instead of waiting for the radio's next screen update.
Run against a test server: python3 tests/browser_vfo_smooth.py http://127.0.0.1:8078/ TESTPASS"""
import asyncio
import sys
from playwright.async_api import async_playwright

URL, PW = (sys.argv + ["http://127.0.0.1:8078/", "TESTPASS"][len(sys.argv) - 1:])[1:3]
bad = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name, extra)
    if not cond:
        bad.append(name)


# time from sending a tune until the drawn line is within 1 % of the view of the new spot; a 250 ms link delay is added
MEASURE = """async (instant) => {
  const real = vfoAsk; if (!instant) vfoWant = null;
  const s0 = ws.send.bind(ws); ws.send = (m) => setTimeout(() => s0(m), 250);
  const f0 = vfoFreq(), f1 = f0 + 50000, V = viewOf(spec), t0 = performance.now(), path = [];
  if (instant) send({ cmd: "tune", freq: f1 }); else s0 && setTimeout(() => s0(JSON.stringify({ cmd: "tune", freq: f1 })), 250);
  let t = -1, lcd = -1;
  while (performance.now() - t0 < 2500) {
    await new Promise((r) => requestAnimationFrame(r));
    path.push(vfoDrawn);
    if (t < 0 && Math.abs(vfoDrawn - f1) < V.span * 0.01) t = performance.now() - t0;
    if (lcd < 0 && Math.abs(vfoFreq() - f1) < 1) lcd = performance.now() - t0;
    if (t >= 0 && lcd >= 0) break;
  }
  ws.send = s0;
  await new Promise((r) => setTimeout(r, 1800));
  return { t: Math.round(t), lcd: Math.round(lcd), final: S.freq, f1, steps: new Set(path.map((x) => Math.round(x))).size };
}"""


async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
        pg = await (await b.new_context(viewport={"width": 1500, "height": 900})).new_page()
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        await pg.goto(URL)
        await pg.wait_for_timeout(2500)
        if await pg.locator("#loginModal:not([hidden])").count():
            await pg.fill("#loginPass", PW)
            await pg.click("#loginGo")
            await pg.wait_for_timeout(2000)
        await pg.evaluate("window.RXID='lband'; S.hf_only=false; send({cmd:'tune',freq:145500000,mode:'NFM'}); send({cmd:'stepsize',hz:12500})")
        await pg.wait_for_timeout(2500)
        has = await pg.evaluate("!!spec")
        check("the test radio is running", has)
        old = await pg.evaluate(MEASURE, False)
        new = await pg.evaluate(MEASURE, True)
        print("before (waits for the radio):", old, " now:", new)
        check("with a slow link the line used to wait for the radio", old["t"] > 200 or old["t"] < 0)
        check("the line now gets there within 150 ms even on a slow link", 0 <= new["t"] < 150, str(new["t"]) + " ms")
        check("the readout changes at once", 0 <= new["lcd"] < 60, str(new["lcd"]) + " ms")
        # the slide itself: follow the drawn line until it settles after a wide move (a fifth of the view)
        path = await pg.evaluate("""async () => {
          const span = viewOf(spec).span, f0 = vfoFreq(), f1 = Math.round((f0 - span / 5) / 12500) * 12500, out = [];
          send({ cmd: "tune", freq: f1 });
          const t0 = performance.now();
          while (performance.now() - t0 < 600) { await new Promise((r) => requestAnimationFrame(r)); out.push([Math.round(performance.now() - t0), (vfoDrawn - f0) / (f1 - f0)]); }
          return out;
        }""")
        mid = [round(v, 2) for _, v in path if 0.02 < v < 0.98]
        check("the line slides there in several steps, not one hop", len(set(mid)) >= 2, str(mid))
        check("it never overshoots or goes back", all(b >= a - 1e-6 for (_, a), (_, b) in zip(path, path[1:])) and path[-1][1] <= 1.0001)
        await pg.wait_for_timeout(1800)
        check("the radio really ends up on the new frequency", new["final"] == new["f1"], f"{new['final']} vs {new['f1']}")
        # fast wheel notches all count
        box = await pg.locator("#spec").bounding_box() if await pg.locator("#spec").count() else None
        f0 = await pg.evaluate("vfoFreq()")
        await pg.evaluate("for (let i = 0; i < 5; i++) wheelTune(1)")
        now = await pg.evaluate("vfoFreq()")
        check("five fast scroll notches move five steps on screen at once", abs(now - (f0 + 5 * 12500)) < 2, f"{now - f0}")
        await pg.wait_for_timeout(2000)
        check("and the radio agrees afterwards", abs(await pg.evaluate("S.freq") - (f0 + 5 * 12500)) < 2)
        # drag at full span: the line follows the pointer between commands
        r = await pg.evaluate("(() => { const q = specC.getBoundingClientRect(); return [q.left, q.top, q.width, q.height]; })()")
        await pg.evaluate("setZoom(1)")
        x, y = r[0] + r[2] * 0.5, r[1] + r[3] * 0.6
        await pg.mouse.move(x, y)
        await pg.mouse.down()
        for i in range(1, 11):
            await pg.mouse.move(x + i * 8, y)
        want = await pg.evaluate("vfoWant && vfoWant.f")
        lag = await pg.evaluate("vfoFreq()")
        check("dragging moves the readout with your hand", want is not None and abs(lag - want) < 1)
        await pg.mouse.up()
        await pg.wait_for_timeout(2000)
        check("letting go leaves the radio where you dropped it", abs(await pg.evaluate("S.freq") - want) < 12501, str(await pg.evaluate("S.freq")))
        # a refused tune puts itself right
        await pg.evaluate("vfoAsk(999e6)")
        await pg.wait_for_timeout(2000)
        check("a tune the radio never took corrects itself", abs(await pg.evaluate("vfoFreq()") - 999e6) > 1)
        await pg.evaluate("setFreqLock(true); const z = vfoFreq(); send({cmd:'tune', freq: z + 100000})")
        await pg.wait_for_timeout(100)
        check("a locked dial does not move", await pg.evaluate("vfoWant === null"))
        await pg.evaluate("setFreqLock(false)")
        check("no page errors", not errs, "; ".join(errs[:3]))
        await b.close()
    print("ALL PASSED" if not bad else f"{len(bad)} FAILED")
    sys.exit(bool(bad))

asyncio.run(main())
