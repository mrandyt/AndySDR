"""29 Dec: the APRS table's headings sat 39 px too low and covered the first station, and "Says" was cut off at the right edge.
Same box as the ships and aircraft tables, so those headings are measured too.  Needs a server on :8077.  [folder for screenshots]"""
import asyncio, sys
from playwright.async_api import async_playwright

FEED = """(more) => { const now = Date.now() / 1000, mk = (call, group, age, o) => Object.assign({ call, group, age, last: now - age, first: now - age, n: 1, trail: [], rx: 'Discone', kind: 'station', mine: false }, o);
  const st = [mk('OTA', 'other', 55, { via: 'M1AFY-1 (relayed)' }), mk('M1AFY-7', 'other', 79, { sname: 'PC user', lat: 52.3115, lon: -2.43183, km: 39.8, brg: 176, comment: 'OTA chaser', via: 'G4CBQ' }),
    mk('M7JVH-15', 'other', 1140, { comment: '(position not readable through multimon-ng)' }), mk('M6DPS-2', 'relay', 1260, { sname: 'Digipeater', lat: 53.076, lon: -2.526, km: 45.6, brg: 355, comment: 'M6DPS Digipeater (Debian Graywolf/0.14.14)', via: 'G4CBQ' })];
  for (let i = 0; i < more; i++) st.push(mk('G' + i + 'ABC-9', 'car', 1300 + i * 60, { sname: 'Car', km: 10 + i, brg: i * 7, kmh: 50, comment: 'test station number ' + i }));
  onAprs({ stations: st, packets: [], messages: [], today: st.length }); }"""
LOOK = """(id) => { const t = document.getElementById(id), w = t.closest('.tablewrap'), b = w.getBoundingClientRect(), r = t.tBodies[0].rows[0].getBoundingClientRect(), hs = [...t.querySelectorAll('th')].filter((h) => h.offsetParent), h = hs[0].getBoundingClientRect();
  return { gap: Math.round(h.top - b.top), under: Math.round(h.bottom - r.top), side: w.scrollWidth - w.clientWidth, down: w.scrollHeight - w.clientHeight, heads: hs.map((x) => x.textContent),
    cut: [...t.querySelectorAll('td.say')].some((d) => d.scrollWidth > d.clientWidth + 1), name: t.tBodies[0].rows[0].cells[1]?.textContent }; }"""

async def main():
    fails = []
    def chk(ok, what):
        print("PASS" if ok else "FAIL", what)
        if not ok: fails.append(what)
    async with async_playwright() as p:
        b = await p.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
        for w, h in ((1512, 803), (1366, 768), (1000, 700), (3440, 1300), (400, 850)):
            ph = w < 600
            pg = await (await b.new_context(viewport={"width": w, "height": h}, screen={"width": w, "height": h}, is_mobile=ph, has_touch=ph)).new_page()
            errs = []; pg.on("pageerror", lambda e: errs.append(str(e)))
            await pg.goto("http://127.0.0.1:8077/"); await pg.wait_for_timeout(2200)
            await pg.evaluate("document.documentElement.dataset.theme = 'mist'; document.querySelector('[data-tab=aprs]').click()"); await pg.wait_for_timeout(1800)     # the server's own (empty) list comes first
            await pg.evaluate(f"({FEED})(0)"); await pg.wait_for_timeout(300)
            r = await pg.evaluate(f"({LOOK})('apTable')"); print("  ", w, r)
            chk(r["gap"] <= 2 and r["under"] <= 1 and r["name"] == "OTA", f"{w} px: headings at the top of the box, first station not covered")
            chk(r["side"] <= 1 and not r["cut"], f"{w} px: nothing cut off at the right")
            chk("Says" in r["heads"] and "Who" in r["heads"], f"{w} px: Who and Says are shown")
            if len(sys.argv) > 1:
                await pg.evaluate("document.getElementById('apTable').closest('.tablewrap').scrollIntoView({ block: 'center' })"); await pg.wait_for_timeout(300); await pg.screenshot(path=f"{sys.argv[1]}/aprs_{w}.png")
            await pg.evaluate(f"({FEED})(60)"); await pg.wait_for_timeout(200)
            r = await pg.evaluate(f"({LOOK})('apTable')"); n = await pg.evaluate("document.querySelectorAll('#apTable tbody tr').length")
            chk(n == 64 and r["gap"] <= 2 and r["under"] <= 1 and r["side"] <= 1, f"{w} px: the same with 64 stations")
            await pg.evaluate("document.querySelector('#apTable tr[data-c=\"M1AFY-7\"]').click()"); await pg.wait_for_timeout(200)
            chk("via G4CBQ" in await pg.evaluate("document.getElementById('apDetail').textContent"), f"{w} px: clicking a station gives the rest (heard via, on, packets)")
            for tab, tid in (("ais", "aisTable"), ("adsb", "adsbTable")):
                g = await pg.evaluate("""([tab, tid]) => { const t = document.querySelector(`[data-tab=${tab}]`); if (!t) return null; t.click(); const h = document.querySelector(`#${tid} th`), b = h && h.closest('.tablewrap'); return h && h.offsetParent ? Math.round(h.getBoundingClientRect().top - b.getBoundingClientRect().top) : null; }""", [tab, tid])
                chk(g is None or g <= 2, f"{w} px: {tab} headings at the top of their box ({g})")
            chk(not errs, f"{w} px: no errors {errs}")
        await b.close()
    print("OK" if not fails else "FAIL", fails)
    sys.exit(bool(fails))
asyncio.run(main())
