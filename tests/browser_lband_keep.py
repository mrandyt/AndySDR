"""28 Dec: L-band runs on the RSP2, and an aircraft text button took the RSP2 away from it.  Now airband, VHF and UHF go to the
discone by themselves while L-band is on; without L-band, or without a discone, nothing changes.  Needs a server on :8077."""
import asyncio, sys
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
        await pg.goto("http://127.0.0.1:8077/"); await pg.wait_for_timeout(3500)
        # what the page sends is caught here; nothing reaches the server, so the pretend state stays as set
        await pg.evaluate("""window.OUT = []; ws.send = (x) => { const o = JSON.parse(x); if (['tune','decoder','rx_cmd','search','rx3_cfg'].includes(o.cmd)) OUT.push(o); }; ws.onmessage = null;
          window.pretend = (dec, dis, view) => { S.decoder = dec; S.hf_only = false; S.freq = 1537101782; window.RXS = [{id:'lband',running:true,freq:1537101782},{id:'meteor',running:true}].concat(dis ? [{id:'discone',running:true,freq:137076500,mode:'DIG'}] : []);
            window.RX3S = dis ? {running:true, manual:true, m_freq:137076500, m_mode:'DIG'} : {}; window.RXID = view || 'lband'; OUT.length = 0; }""")
        async def run(setup, act):
            await pg.evaluate(setup); await pg.evaluate(act); await pg.wait_for_timeout(500)
            return await pg.evaluate("({view: RXID, out: OUT.slice()})")
        on_dis = lambda r, f: r["view"] == "discone" and any(o["cmd"] == "rx_cmd" and o["id"] == "discone" and o["action"] == "tune" and o["freq"] == f for o in r["out"]) and not any(o["cmd"] in ("tune", "decoder") for o in r["out"])
        r = await run("pretend('aero', true)", "document.querySelector('#acarsFreqs button[data-f=\"131725000\"]').click()"); print("  ", r)
        chk(on_dis(r, 131725000) and any(o.get("action") == "decoder" and o["value"] == "acars" for o in r["out"]), "an aircraft text channel goes to the discone, decoder and all")
        r = await run("pretend('aero', true)", "document.getElementById('acarsStart').click()")
        chk(on_dis(r, 131725000), "Start ACARS too, on an ACARS channel")
        r = await run("pretend('aero', true)", "send({cmd:'tune', freq:145500000, mode:'NFM'})"); chk(on_dis(r, 145500000), "2 m goes to the discone")
        r = await run("pretend('aero', true)", "send({cmd:'decoder', id:'dsd', sub:'auto'})"); chk(r["view"] == "discone" and r["out"][-1]["cmd"] == "rx_cmd", "DMR goes to the discone")
        r = await run("pretend('aero', true)", "send({cmd:'search', start:144000000, stop:146000000, step:12500, mode:'NFM'})"); chk(r["view"] == "discone" and r["out"][-1]["cmd"] == "rx3_cfg", "a VHF search goes to the discone")
        for f, what in ((1539455000, "another L-band channel"), (7100000, "shortwave (you asked the RSP2 for it)")):
            r = await run("pretend('aero', true)", f"send({{cmd:'tune', freq:{f}, mode:'DIG25'}})"); chk(r["view"] == "lband" and r["out"][-1]["cmd"] == "tune", f"{what} stays on the RSP2")
        r = await run("pretend('', true)", "send({cmd:'tune', freq:145500000, mode:'NFM'})"); chk(r["view"] == "lband" and r["out"][-1]["cmd"] == "tune", "no L-band running: the RSP2 tunes as before")
        r = await run("pretend('aero', false)", "send({cmd:'tune', freq:145500000, mode:'NFM'})"); chk(r["view"] == "lband" and r["out"][-1]["cmd"] == "tune", "no discone: the RSP2 tunes as before")
        r = await run("pretend('aero', true)", "send({cmd:'decoder', id:'', main:true})"); chk(r["view"] == "lband", "stopping L-band is not touched")
        print("errors", errs); print("OK" if not fails and not errs else "FAIL", fails)
        await b.close()
    return 1 if fails or errs else 0
sys.exit(asyncio.run(main()))
