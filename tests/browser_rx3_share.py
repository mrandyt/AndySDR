"""21 Dec: the 'Share the discone with SDR++ / SDR# on another PC' switch on the Discone card: sends share, shows the address
to type into the other program, who is connected, and any error.  Needs a server on :8077."""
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
        txt = lambda: pg.evaluate("document.getElementById('rx3ShareStat').textContent")
        base = "{enabled: true, device: 'rtlsdr:DISCONE', devices: [{key: 'rtlsdr:DISCONE', label: 'Nooelec'}], gain: 40, job: 'vdl2', share_port: 1234, "
        await pg.evaluate("window.SRVADDR = ['192.168.0.66', '100.88.197.95']")
        await pg.evaluate("renderRx3(%s share: false})" % base)
        chk(not await pg.evaluate("document.getElementById('rx3Share').checked") and await txt() == "", "switch off, no message")
        await pg.evaluate("renderRx3(%s share: true, shared: {running: true, client: '', idle_s: 120, mb: 0}})" % base)
        t = await txt()
        chk(await pg.evaluate("document.getElementById('rx3Share').checked") and "192.168.0.66" in t and "1234" in t and "8 min" in t, f"waiting: {t!r}")
        await pg.evaluate("renderRx3(%s share: true, shared: {running: true, client: '192.168.0.50', idle_s: 0, mb: 41.5}})" % base)
        t = await txt(); chk("Connected" in t and "192.168.0.50" in t and "41.5" in t, f"connected: {t!r}")
        await pg.evaluate("renderRx3(%s share: false, share_error: 'cannot listen on port 1234: in use'})" % base)
        t = await txt(); chk("Could not share" in t and "in use" in t, f"error: {t!r}")
        await pg.evaluate("renderRx3(%s share: true})" % base.replace("enabled: true", "enabled: false"))
        t = await txt(); chk("Tick On" in t, f"not enabled: {t!r}")
        # ticking the box sends it
        await pg.evaluate("window._sent = []; window._o = send; send = (m) => { window._sent.push(m); }")
        await pg.evaluate("document.getElementById('rx3Share').checked = true; document.getElementById('rx3Share').dispatchEvent(new Event('change'))")
        sent = await pg.evaluate("window._sent.filter(m => m && m.cmd === 'rx3_cfg')")
        chk(len(sent) == 1 and sent[0].get("share") is True, f"ticking sends share: true ({sent})")
        print("errors", errs); print("OK" if not fails and not errs else "FAIL", fails)
        await b.close()
asyncio.run(main())
