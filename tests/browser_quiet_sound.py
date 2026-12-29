"""29 Dec: "i seem to have lost sound".  AUDIO ON is remembered over a restart, and a line under the key says which decoder keeps the sound off.
Needs a server on :8077 with the simulator and multimon-ng.  python tests/browser_quiet_sound.py [folder for screenshots]"""
import asyncio, sys, tempfile
from playwright.async_api import async_playwright

URL = "http://127.0.0.1:8077/"
TAP = """window.__an=null; const oc=AudioNode.prototype.connect;
  AudioNode.prototype.connect=function(d,...r){ if(d instanceof AudioDestinationNode){ const a=this.context.createAnalyser(); a.fftSize=2048; oc.call(this,a); window.__an=a; } return oc.call(this,d,...r); };"""
WINDOW = ["--no-sandbox", "--autoplay-policy=no-user-gesture-required"]            # what main.py gives the AndySDR window
BROWSER = ["--no-sandbox", "--autoplay-policy=document-user-activation-required"]  # an ordinary browser that wants a click first

async def main():
    fails = []
    def chk(ok, what):
        print("PASS" if ok else "FAIL", what)
        if not ok: fails.append(what)
    async with async_playwright() as p:
        async def opened(folder, args, w=1456, h=900, wait=2500):
            c = await p.chromium.launch_persistent_context(folder, executable_path="/usr/bin/google-chrome", args=args, viewport={"width": w, "height": h}, screen={"width": w, "height": h}, is_mobile=w < 600, has_touch=w < 600)
            pg = c.pages[0]; pg.errs = []; pg.on("pageerror", lambda e: pg.errs.append(str(e)))
            await pg.add_init_script(TAP); await pg.goto(URL); await pg.wait_for_timeout(wait)
            return c, pg
        async def level(pg):
            m = 0
            for _ in range(25):
                m = max(m, await pg.evaluate("(()=>{const a=window.__an; if(!a) return 0; const d=new Float32Array(a.fftSize); a.getFloatTimeDomainData(d); let s=0; for(const x of d)s+=x*x; return Math.sqrt(s/d.length)})()"))
                await pg.wait_for_timeout(100)
            return m
        label = lambda pg: pg.evaluate("document.getElementById('pwrTxt').textContent")
        msg = lambda pg: pg.evaluate("(()=>{const e=[...document.querySelectorAll('.quiet-msg')].find(x=>x.offsetParent); return e? [e.querySelector('span').textContent, !e.querySelector('button').hidden] : null})()")
        prof = tempfile.mkdtemp()

        # ---- remembered over a restart
        c, pg = await opened(prof, WINDOW)
        await pg.evaluate("send({cmd:'decoder',id:''}); send({cmd:'tune',freq:145500000,mode:'NFM'}); send({cmd:'squelch',value:-120})")
        chk(await label(pg) == "MUTED" and await level(pg) < 0.0005, "first time ever: starts muted, as before")
        await pg.click("#pwrBtn"); await pg.wait_for_timeout(1500); await c.close()
        c, pg = await opened(prof, WINDOW)
        chk(await label(pg) == "AUDIO ON" and await level(pg) > 0.001, "sound was on: after a restart it is on by itself, and really heard")
        chk(await pg.evaluate("knobs.vol.value") == 15, "... at 15 % volume")
        await pg.click("#pwrBtn"); await pg.wait_for_timeout(1500)
        chk(await label(pg) == "MUTED", "one press mutes it"); await c.close()
        c, pg = await opened(prof, WINDOW)
        chk(await label(pg) == "MUTED" and await level(pg) < 0.0005, "it was muted by hand: stays muted after a restart")
        await pg.click("#pwrBtn"); await pg.wait_for_timeout(1500); await c.close()

        # ---- an ordinary browser that refuses: the key must not claim AUDIO ON, and one press must work (also while it is still trying)
        c, pg = await opened(prof, BROWSER, wait=1200)
        chk(await label(pg) == "MUTED", "browser that wants a click: says MUTED while it tries")
        await pg.click("#pwrBtn"); await pg.wait_for_timeout(1200)
        chk(await label(pg) == "AUDIO ON" and await level(pg) > 0.001, "... a press in that moment switches the sound on, not off"); await c.close()
        c, pg = await opened(prof, BROWSER, wait=5000)
        chk(await label(pg) == "MUTED" and await pg.evaluate("player.on") is False, "... and after it gave up it still says MUTED")
        await pg.click("#pwrBtn"); await pg.wait_for_timeout(1200)
        chk(await label(pg) == "AUDIO ON" and await level(pg) > 0.001, "... one press starts it"); await c.close()

        # ---- the line under the key
        for w, h in ((1456, 900), (400, 850)):
            c, pg = await opened(prof, WINDOW, w, h)
            await pg.evaluate("send({cmd:'decoder',id:''}); send({cmd:'tune',freq:145500000,mode:'NFM'})"); await pg.wait_for_timeout(1500)
            chk(await label(pg) == "AUDIO ON" and await msg(pg) is None, f"{w} px: no decoder, no line")
            await pg.evaluate("send({cmd:'auto_identify',on:true}); send({cmd:'tune',freq:144800000,mode:'NFM'}); send({cmd:'decoder',id:'data'})"); await pg.wait_for_timeout(2500)
            chk(await msg(pg) == ["Quiet: APRS decoder is on", True] and await level(pg) < 0.0005, f"{w} px: APRS on - it says so, and it is silent: {await msg(pg)}")
            chk(await pg.evaluate("(()=>{const e=[...document.querySelectorAll('.quiet-msg')].find(x=>x.offsetParent), r=e.getBoundingClientRect(); return e.scrollWidth<=e.clientWidth+1 && r.right<=innerWidth && r.height<80})()"), f"{w} px: it fits")
            if len(sys.argv) > 1:
                await pg.evaluate("[...document.querySelectorAll('.quiet-msg')].find(x=>x.offsetParent).scrollIntoView({block:'center'})"); await pg.wait_for_timeout(300); await pg.screenshot(path=f"{sys.argv[1]}/quiet_{w}.png")
            await pg.evaluate("document.getElementById('pwrBtn').click()"); await pg.wait_for_timeout(400)
            chk(await msg(pg) is None, f"{w} px: MUTED - the key says it, no second line")
            await pg.evaluate("document.getElementById('pwrBtn').click()"); await pg.wait_for_timeout(600)
            await pg.evaluate("[...document.querySelectorAll('.quiet-msg')].find(x=>x.offsetParent).querySelector('button').click()"); await pg.wait_for_timeout(1500)
            chk(await pg.evaluate("S.decoder") in ("", None) and await msg(pg) is None and await level(pg) > 0.001, f"{w} px: Turn off stops the decoder and the sound is back")
            await pg.wait_for_timeout(9000)                      # the simulator sends APRS packets here and Auto ID is ticked: it came back after 3 s
            chk(await pg.evaluate("S.decoder") in ("", None) and await msg(pg) is None, f"{w} px: ... and Auto ID leaves it off")
            # the discone and the data-only receivers: their state is made up here (no dongle in the test)
            r = await pg.evaluate("""(() => { const out = {}, was = [window.RXID, window.RX3S], sent = [], os = ws.send.bind(ws); ws.send = (m) => { sent.push(m); };
              const on = (id, x) => { window.RXID = id; window.RX3S = x; renderQuiet(); const e = [...document.querySelectorAll('.quiet-msg')].find((q) => q.offsetParent); return e ? [e.querySelector('span').textContent, !e.querySelector('button').hidden] : null; };
              out.aprs = on('discone', { decoder: 'data', manual: true, mode: 'manual', running: true });
              [...document.querySelectorAll('.quiet-msg')].find((q) => q.offsetParent).querySelector('button').click(); out.sent = sent.map((m) => JSON.parse(m)).filter((m) => m.action === 'decoder' || m.cmd === 'decoder');
              out.dmr = on('discone', { decoder: 'dsd', manual: true, mode: 'manual', running: true });
              out.adsb = on('discone', { decoder: '', manual: false, mode: 'adsb', running: true }); out.stdc = on('stdc', {});
              const d = S.decoder; S.decoder = 'aero'; out.lband = on('lband', {}); S.decoder = 'data'; S.mute_digital_audio = false; out.unmuted = on('lband', {}); S.mute_digital_audio = true; S.decoder = d;
              ws.send = os; window.RXID = was[0]; window.RX3S = was[1]; renderQuiet(); return out; })()""")
            chk(r["aprs"] == ["Quiet: APRS decoder is on", True] and len(r["sent"]) == 1 and r["sent"][0].get("id") == "discone" and r["sent"][0].get("value") == "", f"{w} px: discone - says so, and Turn off goes to the discone only {r['sent']}")
            chk(r["dmr"] is None, f"{w} px: DMR plays its calls: no line")
            chk(r["adsb"] == ["No sound here: this is data, not voice", False] and r["stdc"][1] is False and r["lband"] == ["No sound here: this is data, not voice", False], f"{w} px: ADS-B and L-band STD-C say there is no sound, without a button")
            chk(r["unmuted"] is None, f"{w} px: 'Mute coded noise' unticked - it can be heard, no line")
            chk(not pg.errs, f"{w} px: no errors {pg.errs}"); await c.close()
    print("OK" if not fails else "FAIL", fails)
    sys.exit(bool(fails))
asyncio.run(main())
