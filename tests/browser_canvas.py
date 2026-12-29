"""29 Dec: the SPACE DATA tab reads CANVAS's status packets: cards for the newest, every reading behind each packet, a spreadsheet.
Needs a server on :8077 whose space folder holds the four packets of tests/canvas_real.txt (as canvas.json and canvas_packets.csv)."""
import asyncio, sys
from playwright.async_api import async_playwright

async def main():
    fails = []
    def chk(ok, what):
        print(("PASS" if ok else "FAIL"), what)
        if not ok: fails.append(what)
    async with async_playwright() as p:
        b = await p.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
        for w, h in ((1456, 900), (400, 850)):
            pg = await (await b.new_context(viewport={"width": w, "height": h})).new_page()
            errs = []; pg.on("pageerror", lambda e: errs.append(str(e)))
            await pg.goto("http://127.0.0.1:8077/"); await pg.wait_for_timeout(2500)
            await pg.evaluate("document.querySelector('[data-tab=space]').click()"); await pg.wait_for_timeout(2500)
            cards = await pg.evaluate("[...document.querySelectorAll('#pkCards .sp-card')].map(c => [...c.children].map(x => x.textContent))"); print("  ", cards)
            d = {c[0]: c[1:] for c in cards}
            chk(d["Battery"] == ["95%", "16.70 V, charging"] and d["Where it was"][0].endswith("In sunlight") and d["Angle off the Sun"] == ["20°", "turning to face the Sun"] and d["Lightning instrument"][0] == "Off", f"{w} px: the cards say what the newest packet says")
            chk(await pg.evaluate("[...document.querySelectorAll('#pkCards .sp-val')].every(v => v.scrollWidth <= v.clientWidth + 1)"), f"{w} px: no card is cut short")
            await pg.evaluate("document.querySelector('#pkList details summary').click()"); await pg.wait_for_timeout(400)
            n = await pg.evaluate("[document.querySelectorAll('#pkList details').length, document.querySelectorAll('#pkList details:first-of-type .sp-all div').length, document.querySelector('#pkList details:first-of-type pre').textContent.length, document.querySelector('#pkList summary').textContent]"); print("  ", n)
            chk(n[0] == 4 and n[1] == 107 and n[2] > 700, f"{w} px: four packets, each with all its readings and its bytes")
            chk(await pg.evaluate("document.querySelector('#tab-space').scrollWidth <= document.querySelector('#tab-space').clientWidth + 1"), f"{w} px: nothing sticks out sideways")
            t = await pg.evaluate("fetch(document.getElementById('pkCsv2').href).then(r => r.text())")
            chk(not await pg.evaluate("document.getElementById('pkCsv2').hidden") and len(t.strip().splitlines()) == 5 and "Angle off the Sun" in t, f"{w} px: the readings spreadsheet downloads")
            if len(sys.argv) > 1:
                await pg.evaluate("document.querySelector('[data-help=canvas]').scrollIntoView()"); await pg.wait_for_timeout(300); await pg.screenshot(path=f"{sys.argv[1]}_{w}.png")
            chk(not errs, f"{w} px: no errors {errs}")
        await b.close()
    print("OK" if not fails else "FAIL", fails)
asyncio.run(main())
