"""29 Dec: with its dongle refused, the discone's screen said "Discone - ADS-B" and "ADS-B is working".  It must say it is not running, and why.
Needs a server on :8077 (no dongles).  [folder for screenshots]"""
import asyncio, sys
from playwright.async_api import async_playwright

SPY = "window.__tx=[]; const ft=CanvasRenderingContext2D.prototype.fillText; CanvasRenderingContext2D.prototype.fillText=function(t,...a){ if(this.canvas.id==='spec') window.__tx.push(String(t)); return ft.call(this,t,...a); };"
async def main():
    fails = []
    def chk(ok, what):
        print("PASS" if ok else "FAIL", what)
        if not ok: fails.append(what)
    async with async_playwright() as p:
        b = await p.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
        for w, h in ((1456, 900), (400, 850)):
            ph = w < 600
            pg = await (await b.new_context(viewport={"width": w, "height": h}, screen={"width": w, "height": h}, is_mobile=ph, has_touch=ph)).new_page()
            errs = []; pg.on("pageerror", lambda e: errs.append(str(e)))
            await pg.add_init_script(SPY); await pg.goto("http://127.0.0.1:8077/"); await pg.wait_for_timeout(2500)
            await pg.evaluate("send({cmd:'rx3_cfg',device:'rtlsdr:HFV4L',enabled:true})"); await pg.wait_for_timeout(5000)
            await pg.evaluate("window.__tx=[]; setRxView('discone')"); await pg.wait_for_timeout(5000)
            tx = " ".join(await pg.evaluate("window.__tx")); print("  ", tx[:230])
            chk("Discone is not running" in tx and "was not found" in tx and "tries again every minute" in tx, f"{w} px: the empty spectrum says it is not running, and why")
            chk("ADS-B" not in tx, f"{w} px: ... and nothing about ADS-B")
            lab = await pg.evaluate("(()=>{const s=document.getElementById('tRxSel'); return s.options[s.selectedIndex]?.textContent})()"); chk(lab == "Discone · not running", f"{w} px: the RX list says so ({lab})")
            if len(sys.argv) > 1: await pg.evaluate("document.getElementById('spec').scrollIntoView({block:'center'})"); await pg.wait_for_timeout(300); await pg.screenshot(path=f"{sys.argv[1]}/dead_{w}.png")
            # and it goes back to normal by itself: working, doing aircraft, listening (states made up here, there is no dongle)
            r = await pg.evaluate("""(() => { const o = {}, put = (rx3, rx) => { window.RX3S = Object.assign({}, RX3S, rx3); window.RXS = RXS.map((x) => x.id === 'discone' ? Object.assign({}, x, rx) : x); window.__tx = []; scopeDead(); scopeIdle(); return [rxLabel('discone'), window.__tx.join(' ')]; };
              o.man = put({ running: true, error: '', mode: 'manual' }, { running: true, error: '', doing: '144.8001 MHz NFM' }); o.adsb = put({ running: true, error: '', mode: 'adsb' }, { running: true, error: '', doing: 'ADS-B aircraft' });
              o.off = put({ enabled: false, running: false, error: '', mode: null }, { running: false, error: '', doing: '' }); return o; })()"""); print("  ", r)
            chk(r["man"][0] == "Discone · Manual" and "not running" not in r["man"][1], f"{w} px: listening again: no message left over")
            chk(r["adsb"][0] == "Discone · ADS-B" and "ADS-B is working" in r["adsb"][1], f"{w} px: really on aircraft: the ADS-B text is right there")
            chk(r["off"][0] == "Discone", f"{w} px: switched off: just its name")
            await pg.evaluate("send({cmd:'rx3_cfg',enabled:false}); setRxView('lband')"); await pg.wait_for_timeout(800)
            chk(not errs, f"{w} px: no errors {errs}")
        await b.close()
    print("OK" if not fails else "FAIL", fails); sys.exit(bool(fails))
asyncio.run(main())
