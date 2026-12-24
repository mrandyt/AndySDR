"""24 Dec 2026 (Andy: "can you make the waterfall the same as sdr ++"): SDR++ colours, full detail, history kept on zoom.
Run against a test server: python3 tests/browser_sdrpp_waterfall.py http://127.0.0.1:8078/ TESTPASS [screenshot folder]"""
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


FILLED = "(() => { const d=wctx.getImageData(0,0,wfC.width,wfC.height).data, W=wfC.width; let r=0; for (let y=0;y<wfC.height;y++){ let s=0; for (let x=0;x<W;x+=7) s+=d[(y*W+x)*4+2]; if (s>W/7*8) r++; } return r; })()"


async def run(b, phone):
    who = "phone: " if phone else "PC: "
    opts = dict(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True, device_scale_factor=2) if phone else dict(viewport={"width": 1500, "height": 900})
    pg = await (await b.new_context(**opts)).new_page()
    errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)))
    await pg.goto(URL)
    await pg.wait_for_timeout(2500)
    if await pg.locator("#loginModal:not([hidden])").count():
        await pg.fill("#loginPass", PW)
        await pg.click("#loginGo")
        await pg.wait_for_timeout(1500)
    await pg.evaluate("setRxView('lband'); S.hf_only=false; send({cmd:'tune',freq:145500000,mode:'NFM'})")
    await pg.wait_for_timeout(9000)
    n = await pg.evaluate("spec.draw.d.length")
    check(who + "fine rows arrive", n == (4096 if phone else 65536), str(n))
    check(who + "SDR++ colours by default", await pg.evaluate("$('wfPal').value") == "sdrpp" and await pg.evaluate("palette[0].join()") == "0,0,32")
    a = await pg.evaluate(FILLED)
    await pg.evaluate("setZoom(6)")
    await pg.wait_for_timeout(150)
    z = await pg.evaluate(FILLED)
    check(who + "zooming keeps the history", a > 60 and z >= a - 5, f"{a} rows, {z} after zoom")
    if SHOT:
        await pg.screenshot(path=f"{SHOT}/{'phone' if phone else 'pc'}_zoom.png")
    await pg.evaluate("$('zoomFit').click()")
    await pg.wait_for_timeout(150)
    check(who + "and so does zooming out", await pg.evaluate(FILLED) >= a - 5)
    ms = await pg.evaluate("(() => { let t=0; for (const z of [1,2,4,8,16,32]) { setZoom(z); const s=performance.now(); drawScope(); t=Math.max(t,performance.now()-s); } setZoom(1); return t; })()")
    check(who + "a full repaint is quick", ms < 150, f"{ms:.0f} ms worst")
    await pg.evaluate("$('sideMax').value=-60; $('sideMax').dispatchEvent(new Event('input'))")
    await pg.wait_for_timeout(200)
    check(who + "Max / Min repaint the history", await pg.evaluate(FILLED) >= a - 5)
    await pg.evaluate("$('sideAuto').click(); $('zoomFit').click()")
    await pg.wait_for_timeout(2500)
    if SHOT:
        await pg.screenshot(path=f"{SHOT}/{'phone' if phone else 'pc'}_full.png")
    r0 = await pg.evaluate("wfRows.length")
    await pg.evaluate("$('wfSmooth').checked=true; $('wfSmooth').onchange()")
    await pg.wait_for_timeout(2000)
    check(who + "Smooth still works", await pg.evaluate("wfRows.length") > 60, str(r0))
    await pg.evaluate("$('wfSmooth').checked=false; $('wfSmooth').onchange()")
    check(who + "no page errors", not errs, str(errs[:3]))


async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch()
        await run(b, False)
        await run(b, True)
        await b.close()
    print("ALL PASS" if not bad else f"{len(bad)} FAILED")
    sys.exit(bool(bad))

asyncio.run(main())
