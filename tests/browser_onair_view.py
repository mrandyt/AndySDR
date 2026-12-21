"""21 Dec: a DMR call heard by the Discone shows on the big display only while you are viewing the Discone (it used to show
'TG 1000 - <ID>' and the caller card on the V4L and ADS-B views too).  Needs a server on :8077."""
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
        call = lambda rx: "{id: 901, proto: 'DMR', slot: 1, src: 2356184, call: 'M7FEP', name: 'Andy', place: 'UK', tgt: 1000, tgname: '', kind: 'group', rx: '%s', last: Date.now() / 1000, first: Date.now() / 1000 - 2, secs: 2, freq: 438412500}" % rx
        tag = lambda: pg.evaluate("document.getElementById('lcdTag').textContent")
        card = lambda: pg.evaluate("!document.getElementById('lcdCaller').hidden")
        # 1 viewing the main radio: a Discone call stays off the display
        await pg.evaluate("window.RXID = 'lband'; ONAIR.until = 0; document.getElementById('lcdCaller').hidden = true")
        await pg.evaluate("lhUpsert(%s)" % call("discone"))
        chk(not await card() and "TG 1000" not in await tag(), "main view ignores a call heard by the Discone")
        # 2 a call heard by the main radio does show on the main view
        await pg.evaluate("lhUpsert(%s)" % call("lband"))
        chk(await card() and "TG 1000" in await tag(), "main view shows its own call")
        # 3 switching to the ADS-B view takes that caller off
        await pg.evaluate("setRxView('adsb')")
        chk(not await card() and "TG 1000" not in await tag(), "caller card and TG line go when you switch to ADS-B")
        # 4 the ADS-B view ignores the Discone call, the Discone view shows it
        await pg.evaluate("lhUpsert(%s)" % call("discone"))
        chk(not await card(), "ADS-B view ignores a Discone call")
        await pg.evaluate("setRxView('discone')")
        await pg.evaluate("lhUpsert(%s)" % call("discone"))
        chk(await card() and "TG 1000" in await tag(), "Discone view shows the Discone's call")
        await pg.evaluate("setRxView('lband')")
        chk(not await card(), "going back to the main view hides the Discone's caller")
        # 5 an old row with no receiver tag still shows (older servers)
        await pg.evaluate("lhUpsert(%s)" % call("lband").replace("rx: 'lband', ", ""))
        chk(await card(), "a row without a receiver tag still shows")
        print("errors", errs); print("OK" if not fails and not errs else "FAIL", fails)
        await b.close()
asyncio.run(main())
