"""28 Dec: the screen remembered "L-band - STD-C" (Receiver 4) after that dongle was switched off, so every start opened on
"idle - no spectrum to show yet" while the RSP2 was receiving.  It must go back to the main receiver by itself, stay put when
the dongle is on, and not list a receiver that is off.  Needs a server on :8077 (simulator, Receiver 4 and 5 off)."""
import asyncio, sys
from playwright.async_api import async_playwright
URL = "http://127.0.0.1:8077/"

async def main():
    fails = []
    def chk(ok, what):
        print(("PASS" if ok else "FAIL"), what)
        if not ok: fails.append(what)
    async with async_playwright() as p:
        b = await p.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
        ctx = await b.new_context(viewport={"width": 1456, "height": 819})
        errs = []
        async def page(view):
            pg = await ctx.new_page(); pg.on("pageerror", lambda e: errs.append(str(e)))
            await pg.goto(URL); await pg.evaluate("v => localStorage.setItem('andysdr.rxview', v)", view)
            await pg.reload(); await pg.wait_for_timeout(6500); return pg
        st = "({v: window.RXID, spec: !!spec, sel: document.getElementById('tRxSel').value, opts: [...document.querySelectorAll('#tRxSel option')].map(o => o.value), saved: localStorage.getItem('andysdr.rxview')})"
        for view in ("stdc", "adsb"):
            pg = await page(view); s = await pg.evaluate(st); print("  ", s)
            chk(s["v"] == "lband" and s["spec"] and s["sel"] == "lband" and s["saved"] == "lband", f"opened on {view} (off): back on the main receiver with its spectrum")
            chk("stdc" not in s["opts"] and "adsb" not in s["opts"], "receivers that are off are not in the list")
            if view == "stdc" and len(sys.argv) > 1: await pg.screenshot(path=sys.argv[1])
            await pg.close()
        pg = await page("discone"); s = await pg.evaluate(st); chk(s["v"] == "discone", "the discone's view is left alone")
        # the name follows what the main receiver is tuned to
        await pg.evaluate("setRxView('lband'); send({cmd: 'tune', freq: 1537100000, mode: 'DIG25'})"); await pg.wait_for_timeout(3500)
        n = await pg.evaluate("[document.querySelector('#tRxSel option').textContent, document.querySelector('#decSrc option[value=lband]').textContent, S.freq]"); print("  ", n)
        chk(n[0].endswith("L-band") and n[1] == n[0], f"on 1537.1 MHz the main receiver is called {n[0]!r}")
        await pg.evaluate("send({cmd: 'tune', freq: 7100000, mode: 'LSB'})"); await pg.wait_for_timeout(3500)
        n = await pg.evaluate("document.querySelector('#tRxSel option').textContent"); chk(n.endswith("HF loop"), f"on 7.1 MHz it is called {n!r}")
        # STD-C lines in the log belong to the main receiver while Receiver 4 is off
        chk(await pg.evaluate("decSrcOf('STD-C SafetyNET: test')") == "lband", "STD-C lines are filed under the main receiver")
        # switching Receiver 4 on: its view stays, it is listed, and its lines are its own
        await pg.evaluate("send({cmd: 'rx4_cfg', enabled: true, device: 'rtlsdr:nosuch'}); setRxView('stdc')"); await pg.wait_for_timeout(9000)
        s = await pg.evaluate(st); print("  ", s)
        chk(s["v"] == "stdc" and "stdc" in s["opts"], "Receiver 4 switched on: its view stays and it is listed")
        chk(await pg.evaluate("decSrcOf('STD-C SafetyNET: test')") == "stdc", "STD-C lines are Receiver 4's again")
        # ...and off again while you look at it
        await pg.evaluate("send({main: true, cmd: 'rx4_cfg', enabled: false})"); await pg.wait_for_timeout(5000)
        s = await pg.evaluate(st); chk(s["v"] == "lband" and s["spec"], "switched off while on screen: back to the main receiver")
        print("errors", errs); print("OK" if not fails and not errs else "FAIL", fails)
        await b.close()
    return 1 if fails or errs else 0
sys.exit(asyncio.run(main()))
