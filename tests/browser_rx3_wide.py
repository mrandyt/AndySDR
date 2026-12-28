"""Wide on the discone (28 Dec): the tick box shows only for the discone, widens the picture to 2.4 MHz and back.
Needs a test server whose discone is running: python3 tests/browser_rx3_wide.py http://127.0.0.1:8078/ TESTPASS [screenshot folder]"""
import asyncio
import sys
from playwright.async_api import async_playwright

URL, PW = (sys.argv + ["http://127.0.0.1:8078/", "TESTPASS"][len(sys.argv) - 1:])[1:3]
SHOT = sys.argv[3] if len(sys.argv) > 3 else ""
bad = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name, extra)
    if not cond:
        bad.append(name)


async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch()
        pg = await b.new_page(viewport={"width": 1360, "height": 900})
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        await pg.goto(URL)
        await pg.wait_for_timeout(2500)
        if await pg.locator("#loginModal:not([hidden])").count():
            await pg.fill("#loginPass", PW)
            await pg.click("#loginGo")
            await pg.wait_for_timeout(1500)
        await pg.evaluate("setRxView('lband')")
        await pg.wait_for_timeout(1500)
        check("hidden on the RSP2", not await pg.is_visible("#rx3WideLbl"))
        await pg.evaluate("setRxView('discone')")
        await pg.wait_for_timeout(4000)
        check("shown on the discone, not ticked", await pg.is_visible("#rx3WideLbl") and not await pg.is_checked("#rx3Wide"))
        check("1 MHz to start with", await pg.evaluate("Math.round(viewOf(spec).span)") == 960000)
        if SHOT:
            await pg.screenshot(path=f"{SHOT}/narrow.png")
        await pg.click("#zoomIn")
        await pg.click("#rx3Wide")
        await pg.wait_for_timeout(6000)
        check("ticked: 2.4 MHz, all of it shown", await pg.evaluate("Math.round(viewOf(spec).span)") == 2400000)
        check("... and it stays ticked", await pg.is_checked("#rx3Wide") and await pg.evaluate("RX3S.wide") is True)
        check("... same channel, still by hand", await pg.evaluate("spec.freq") == 145500000 and await pg.evaluate("RX3S.manual"))
        if SHOT:
            await pg.screenshot(path=f"{SHOT}/wide.png")
        await pg.click("#rx3Wide")
        await pg.wait_for_timeout(3000)
        check("unticked: back to 1 MHz", await pg.evaluate("Math.round(viewOf(spec).span)") == 960000 and not await pg.is_checked("#rx3Wide"))
        check("no page errors", not errs, str(errs[:3]))
        await b.close()
    print("ALL PASS" if not bad else f"{len(bad)} FAILED")
    sys.exit(bool(bad))

asyncio.run(main())
