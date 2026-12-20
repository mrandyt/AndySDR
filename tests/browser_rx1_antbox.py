"""Receiver 1 chip: the Antenna A/B/Hi-Z box only shows for a receiver with several aerial inputs (the RSP2), and the
main receiver's light/list name follows the dongle (HFV4L = "V4L", an RSP2 = "RSP2").  Needs a server on :8077."""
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
        has = lambda: pg.evaluate("!!document.getElementById('rxsAnt')")
        names = lambda: pg.evaluate("[...document.querySelectorAll('#tRxSel option')].map(o=>o.textContent)[0]")
        # 1 a dongle with no antenna inputs (RTL / simulator): no box
        await pg.evaluate("DEV = Object.assign({}, DEV, {antennas: [], label: 'RTLSDRBlog Blog V4L :: HFV4L (rtlsdr)'}); rxStripRender(); renderTopRx()")
        chk(not await has(), "no antenna box on an RTL dongle")
        n = await names(); chk(n == "V4L \u00b7 HF loop", f"top list says V4L for the HFV4L dongle ({n!r})")
        lights = await pg.evaluate("window.RXS = [{id:'lband',name:'x',running:true,locked:true}]; renderRxLights(); document.querySelector('#tRxLeds .rxled').textContent")
        chk(lights.strip() == "V4L", f"main light reads V4L ({lights!r})")
        # 2 an RSP2 with three inputs: box with the real inputs, the one in use selected
        await pg.evaluate("DEV = Object.assign({}, DEV, {antennas: ['Antenna A','Antenna B','Hi-Z'], antenna: 'Antenna B', label: 'SDRplay RSP2 (sdrplay)'}); S.ant_now = 'Antenna B'; rxStripRender(); renderTopRx()")
        chk(await has(), "antenna box shows on an RSP2")
        opts = await pg.evaluate("[...document.querySelectorAll('#rxsAnt option')].map(o=>o.textContent)")
        sel = await pg.evaluate("document.getElementById('rxsAnt').value")
        chk(opts == ['Antenna A', 'Antenna B', 'Hi-Z'] and sel == 'Antenna B', f"inputs {opts}, selected {sel}")
        n = await names(); chk(n == "RSP2 \u00b7 HF loop", f"top list says RSP2 again ({n!r})")
        # 3 an RSP1-type one-input receiver: no box
        await pg.evaluate("DEV = Object.assign({}, DEV, {antennas: ['Antenna']}); rxStripRender()")
        chk(not await has(), "no box for a single-input receiver")
        print("errors", errs); print("OK" if not fails and not errs else "FAIL", fails)
        await b.close()
asyncio.run(main())
