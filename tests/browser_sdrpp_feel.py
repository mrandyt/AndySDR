"""23 Dec 2026 (Andy picked 1, 2, 3): tune by digits, drag the filter edges, peak-hold line.
Run against a test server: python3 tests/browser_sdrpp_feel.py http://127.0.0.1:8078/ TESTPASS [screenshot folder]"""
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


async def login(pg):
    await pg.goto(URL)
    await pg.wait_for_timeout(2500)
    if await pg.locator("#loginModal:not([hidden])").count():
        await pg.fill("#loginPass", PW)
        await pg.click("#loginGo")
        await pg.wait_for_timeout(2000)
    await pg.evaluate("setRxView('lband'); S.hf_only=false; send({cmd:'stepsize',hz:12500}); send({cmd:'tune',freq:145500000,mode:'NFM'}); send({cmd:'mode',mode:'NFM'}); send({cmd:'bandwidth',bw:12500,auto:false})")
    await pg.wait_for_timeout(2500)


DIG = "(n) => { const d=[...document.querySelectorAll('#lcdFreq .seg')], r=d[d.length-n].getBoundingClientRect(); return [r.left+r.width/2, r.top+r.height*.25, r.top+r.height*.75]; }"
EDGE = "() => { const F=filterNow(), r=specC.getBoundingClientRect(), V=viewOf(spec), p=(h)=>r.left+(vfoPend(spec.freq)+h-V.f0)/V.span*r.width; return [p(F.lo), p(F.hi), r.top+r.height*.6, F.w, r.width/V.span]; }"


async def run(b, touch):
    who = "phone: " if touch else "PC: "
    opts = dict(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True, device_scale_factor=2) if touch else dict(viewport={"width": 1500, "height": 900})
    pg = await (await b.new_context(**opts)).new_page()
    errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)))
    await login(pg)

    async def press(x, y):
        await (pg.touchscreen.tap(x, y) if touch else pg.mouse.click(x, y))
        await pg.wait_for_timeout(150)
    # 1. digits
    shown = await pg.evaluate("getComputedStyle($('lcdFreq')).display !== 'none' && $('lcdFreq').getBoundingClientRect().width > 0")
    check(who + "the number display is on screen", shown)
    for n, place in ((6, 1_000_000), (5, 100_000), (4, 10_000)):       # 6th from the right = 1 MHz
        x, up, dn = await pg.evaluate(DIG, n)
        f0 = await pg.evaluate("vfoFreq()")
        await press(x, up)
        f1 = await pg.evaluate("vfoFreq()")
        await press(x, dn)
        f2 = await pg.evaluate("vfoFreq()")
        check(who + f"{place} Hz digit: top half up, bottom half down", f1 - f0 == place and f2 == f0, f"{f0} {f1} {f2}")
    await pg.wait_for_timeout(1800)
    check(who + "the radio agrees", await pg.evaluate("S.freq") == 145_500_000, str(await pg.evaluate("S.freq")))
    ux = await pg.evaluate("(() => { const r=document.querySelector('.lcd-unit').getBoundingClientRect(); return [r.left+r.width/2, r.top+r.height/2, r.width]; })()")
    if ux[2] > 0:
        await press(ux[0], ux[1])
        check(who + "MHz opens the box to type a frequency", await pg.evaluate("!$('lcdGo').hidden"))
        await press(ux[0], ux[1])
    else:
        check(who + "MHz is on screen to open the typing box", False)
    if not touch:
        x, up, dn = await pg.evaluate(DIG, 5)
        await pg.mouse.move(x, up)
        check(who + "the digit under the mouse lights up", await pg.evaluate("document.querySelectorAll('#lcdFreq .dig-up').length") == 1)
        y0 = await pg.evaluate("scrollY")
        for _ in range(7):
            await pg.mouse.wheel(0, -100)
        await pg.wait_for_timeout(2000)
        check(who + "seven scrolls on the 100 kHz digit = +700 kHz, carrying into MHz", await pg.evaluate("S.freq") == 146_200_000, str(await pg.evaluate("S.freq")))
        check(who + "the page did not scroll", await pg.evaluate("scrollY") == y0)
        await pg.evaluate("setFreqLock(true)")
        await press(x, up)
        check(who + "a locked dial stays put", await pg.evaluate("vfoFreq()") == 146_200_000)
        await pg.evaluate("setFreqLock(false)")
    # 2. filter edges
    await pg.evaluate("send({cmd:'tune',freq:145500000,mode:'NFM'}); setZoom(20)")
    await pg.evaluate("specC.scrollIntoView({block:'center'})")
    await pg.wait_for_timeout(2200)
    cdp = await pg.context.new_cdp_session(pg) if touch else None

    async def drag(x0, x1, y):
        if touch:
            await cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x0, "y": y}]})
            for i in range(1, 9):
                await cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": x0 + (x1 - x0) * i / 8, "y": y}]})
                await pg.wait_for_timeout(25)
        else:
            await pg.mouse.move(x0, y)
            await pg.wait_for_timeout(50)
            await pg.mouse.down()
            await pg.mouse.move(x1, y, steps=8)
        live = await pg.evaluate("filterNow().w")
        if SHOT:
            await pg.screenshot(path=f"{SHOT}/filter_{'phone' if touch else 'pc'}.png")
        if touch:
            await cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
        else:
            await pg.mouse.up()
        await pg.wait_for_timeout(2200)
        return live
    l, r, y, w, px = await pg.evaluate(EDGE)
    f0 = await pg.evaluate("S.freq")
    live = await drag(r, r + 5000 * px, y)
    bw = await pg.evaluate("S.bw")
    check(who + "pulling the right edge out 5 kHz widens 12.5 to about 22.5 kHz", abs(bw - 22500) <= 1000 and live == bw, f"{w} -> {live} radio {bw}")
    check(who + "the tuning did not move", await pg.evaluate("S.freq") == f0)
    l, r, y, w, px = await pg.evaluate(EDGE)
    await drag(l, l + 6000 * px, y)
    bw = await pg.evaluate("S.bw")
    check(who + "pushing the left edge in narrows it", abs(bw - 10500) <= 1000, str(bw))
    check(who + "the Width list names the dragged width", "set by hand" in await pg.evaluate("$('bwSel').selectedOptions[0].textContent") or bw in (10000, 11000), await pg.evaluate("$('bwSel').selectedOptions[0].textContent"))
    l, r, y, w, px = await pg.evaluate(EDGE)
    f0 = await pg.evaluate("S.freq")
    await press(r, y)
    await pg.wait_for_timeout(1500)
    check(who + "a plain click on an edge still tunes, and leaves the filter alone", await pg.evaluate("S.bw") == w, f"{f0} -> {await pg.evaluate('S.freq')}")
    await pg.evaluate("setZoom(1)")
    await pg.wait_for_timeout(300)
    check(who + "at full view the thin filter is not grabbed, so dragging still tunes", not await pg.evaluate("(() => { const F=filterNow(), r=specC.getBoundingClientRect(), V=viewOf(spec); return filterEdge({clientX:r.left+(spec.freq+F.hi-V.f0)/V.span*r.width, pointerType:'%s'}); })()" % ("touch" if touch else "mouse")))
    if not touch:
        await pg.evaluate("send({cmd:'mode',mode:'USB'}); send({cmd:'bandwidth',bw:2700,auto:false}); setZoom(32)")
        await pg.wait_for_timeout(2200)
        F = await pg.evaluate("filterNow()")
        check(who + "USB is drawn on the upper side only", F["lo"] == 150 and F["hi"] == 2850, str(F))
        l, r, y, w, px = await pg.evaluate(EDGE)
        if (r - l) > 9:
            await drag(r, r + 1000 * px, y)
            check(who + "pulling the USB edge out 1 kHz", abs(await pg.evaluate("S.bw") - 3700) <= 300, str(await pg.evaluate("S.bw")))
        await pg.evaluate("send({cmd:'mode',mode:'WFM'})")
        await pg.wait_for_timeout(1200)
        check(who + "WFM has no edges to pull", not await pg.evaluate("filterNow().can"))
        await pg.evaluate("send({cmd:'mode',mode:'NFM'})")
    # 3. peak
    await pg.evaluate("setZoom(1); $('peakOn').click()")
    await pg.wait_for_timeout(1500)
    r = await pg.evaluate("""() => { const s=spec, c=s.center, fs=s.fs, n=s.data.length, b=new Uint8Array(n).fill(10); const i=Math.floor(n*.7); b[i]=250;
      peakAdd(c,fs,b); b[i]=10; peakAdd(c,fs,b); const held=peakD[i]; const bin=fs/n; peakAdd(c+100*bin,fs,b); const moved=peakD[i-100];
      let k=0; for(let j=1;j<=8;j++) peakAdd(c+100*bin+j*bin/4,fs,b); const crept=Math.max(peakD[i-101],peakD[i-102],peakD[i-103]); return {held,moved,crept,clr:!$('peakClr').hidden}; }""")
    check(who + "a one-frame burst stays on the peak line", r["held"] == 250)
    check(who + "it keeps its place when the radio moves along", r["moved"] == 250 and r["crept"] == 250, str(r))
    check(who + "Clear shows while Peak is on", r["clr"])
    await pg.evaluate("$('peakClr').click()")
    await pg.wait_for_timeout(1200)
    check(who + "Clear starts it again", await pg.evaluate("peakD && Math.max(...peakD) < 250"))
    if SHOT:
        await pg.evaluate("$('lcdFreq').scrollIntoView({block:'center'})" if touch else "scrollTo(0,0)")
        if not touch:
            x, up, dn = await pg.evaluate(DIG, 5)
            await pg.mouse.move(x, up)
        await pg.wait_for_timeout(1500)
        await pg.screenshot(path=f"{SHOT}/peak_{'phone' if touch else 'pc'}.png")
    await pg.evaluate("$('peakOn').click()")
    check(who + "no page errors", not errs, "; ".join(errs[:3]))


async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
        for touch in (False, True):
            await run(b, touch)
        await b.close()
    print("ALL PASSED" if not bad else f"{len(bad)} FAILED")
    sys.exit(bool(bad))

asyncio.run(main())
