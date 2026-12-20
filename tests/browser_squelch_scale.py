"""Squelch slider/knob scale: travel runs from just under the receiver's noise floor to 50 dB over it (capped at -10 dB), the
same scale as the S-meter bar, OPEN at the far left.  Needs a server on :8077."""
import asyncio
from playwright.async_api import async_playwright

async def main():
    fails = []
    def chk(ok, what):
        print(("PASS" if ok else "FAIL"), what)
        if not ok: fails.append(what)
    async with async_playwright() as p:
        b = await p.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
        pg = await (await b.new_context(viewport={"width": 1456, "height": 819})).new_page()
        errs = []; pg.on("pageerror", lambda e: errs.append(str(e)))
        await pg.goto("http://127.0.0.1:8077/"); await pg.wait_for_timeout(2500)
        # pin the floor at -47 dB (the V4L at 42 dB gain) so the page's own level readings do not move it
        await pg.evaluate("window.meterFloor = () => -47; window.RXID = 'lband'; _mFloor.lband = {f: -47, t: Date.now()}; renderState()")
        sc = await pg.evaluate("sqScale()")
        chk(abs(sc["lo"] + 50) < 1e-6 and abs(sc["hi"] + 10) < 1e-6, f"scale at floor -47 is -50..-10 ({sc})")
        sv = lambda pos: pg.evaluate(f"(() => {{ const s = document.getElementById('sSq'); s.value = {pos}; s.dispatchEvent(new Event('input')); return knobs.sq.value; }})()")
        chk(await sv(0) <= -119, "slider far left = OPEN")
        v = await sv(500); chk(abs(v + 30) <= 0.6, f"half travel = about -30 dB ({v})")
        v = await sv(1000); chk(v == -10, f"full travel = -10 dB ({v})")
        v = await sv(75); chk(-48 <= v <= -46, f"7.5 % travel = just above the floor ({v})")
        # the old line put -47 dB at 66 % of the travel; now it is near the left end
        pos = await pg.evaluate("sqToPos(-47)"); chk(pos < 0.12, f"-47 dB (the floor) sits at {pos:.2f} of the travel, not 0.66")
        # half the travel is real working range: it used to cover -120..-65 where nothing happens
        # the server end: move the slider, wait, the radio's squelch follows and the thumb stays put
        await pg.evaluate("(() => { const s = document.getElementById('sSq'); s.value = 500; s.dispatchEvent(new Event('input')); })()")
        await pg.wait_for_timeout(2500)
        sq = await pg.evaluate("S.squelch"); th = await pg.evaluate("+document.getElementById('sSq').value")
        chk(abs(sq + 30) <= 0.6, f"the radio's squelch is {sq}"); chk(abs(th - 500) <= 30, f"thumb stayed at {th}")
        # double click = a useful middle: a quarter of the way up the scale
        await pg.evaluate("document.getElementById('sSq').dispatchEvent(new Event('dblclick'))"); await pg.wait_for_timeout(300)
        v = await pg.evaluate("knobs.sq.value"); chk(abs(v + 40) <= 0.6, f"double click resets to a quarter up the scale ({v})")
        # a different floor moves the scale with it
        await pg.evaluate("window.meterFloor = () => -80; _mFloor.lband = {f: -80, t: Date.now()}")
        sc = await pg.evaluate("sqScale()"); chk(abs(sc["lo"] + 83) < 1e-6 and abs(sc["hi"] + 30) < 1e-6, f"floor -80 gives -83..-30 ({sc})")
        # knob drag: 90 px up from the left end = half the travel
        pos = await pg.evaluate("(() => { knobs.sq.set(-120, true); return sqToPos(-120); })()"); chk(pos == 0, "OPEN is position 0")
        # unknown floor: the old straight line is still there
        await pg.evaluate("delete _mFloor.lband")
        sc = await pg.evaluate("sqScale()"); chk(sc["lo"] == -120 and sc["hi"] == -10, f"without a floor reading the old scale remains ({sc})")
        print("errors", errs); print("OK" if not fails and not errs else "FAIL", fails)
        await b.close()
asyncio.run(main())
