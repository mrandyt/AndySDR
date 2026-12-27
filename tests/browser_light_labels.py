"""Labels must be readable in every colour style (27 Dec: pale green on white).  Needs a server on :8077 with the simulator."""
import asyncio
import os
import sys
from playwright.async_api import async_playwright

RATIO = """(sel) => { const el = document.querySelector(sel); const P = (c) => { const x = document.createElement('canvas').getContext('2d', {willReadFrequently: true}); x.fillStyle = c; x.fillRect(0,0,1,1); const d = x.getImageData(0,0,1,1).data; return [d[0],d[1],d[2],d[3]/255]; };
  let chain = [], e = el; while (e) { chain.unshift(P(getComputedStyle(e).backgroundColor)); e = e.parentElement; }
  let bg = [255,255,255]; for (const c of chain) if (c[3]) bg = bg.map((v,i) => v*(1-c[3]) + (c[3] ? c[i] : 0)*c[3]);
  const t = P(getComputedStyle(el).color), L = (c) => { const [r,g,b] = c.map(v => { v/=255; return v<=.03928 ? v/12.92 : Math.pow((v+.055)/1.055,2.4); }); return .2126*r+.7152*g+.0722*b; };
  const a = L(t.slice(0,3)), b = L(bg); return (Math.max(a,b)+.05)/(Math.min(a,b)+.05); }"""

SELS = ["#sigChip", "#tOk", "#tNo", "#aeroStat"]


async def main():
    bad = []
    async with async_playwright() as p:
        b = await p.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
        pg = await (await b.new_context(viewport={"width": 1456, "height": 819})).new_page()
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        await pg.goto("http://127.0.0.1:8077/")
        await pg.wait_for_timeout(2500)
        for theme in ("andysdr", "graphite", "crimson", "midnight", "arctic", "mist", "softlight"):
            await pg.evaluate("(t) => { $('themeSel').value = t; $('themeSel').dispatchEvent(new Event('change')); }", theme)
            await pg.wait_for_timeout(300)
            # set, measure and photograph-ready in one go: the live page redraws these labels several times a second
            res = await pg.evaluate("""([ratio, sels]) => { window.RXID = 'lband'; S.decoder = 'dsd';
              S.signal = {label: 'NXDN 4800 or dPMR (4FSK 2400 Bd)', kind: 'NXDN / dPMR', decoder: 'dsd', stable: false, snr: 20, bw: 5}; renderSignal();
              document.querySelectorAll('.t-lock').forEach(e => e.remove());
              document.querySelector('.rxs-chip').insertAdjacentHTML('beforeend', '<span class="rxs-lock ok t-lock" id="tOk">STD-C LOCKED</span><span class="rxs-lock t-lock" id="tNo">STD-C NOT LOCKED</span>');
              $('aeroStat').textContent = 'LOCKED'; $('aeroStat').style.color = 'var(--ok)';
              const f = eval(ratio), c = $('sigChip');
              return {r: sels.map(f), text: c.textContent, cut: c.scrollWidth > c.clientWidth + 1}; }""", [RATIO, SELS])
            for sel, r in zip(SELS, res["r"]):
                print("PASS" if r >= 4.5 else "FAIL", theme, sel, round(r, 1))
                if r < 4.5:
                    bad.append((theme, sel))
            fits = not res["cut"] and "NXDN 4800 or dPMR" in res["text"]
            print("PASS" if fits else "FAIL", theme, "name fits:", res["text"])
            if not fits:
                bad.append((theme, "cut"))
            if theme == "arctic" and len(sys.argv) > 1:
                await pg.screenshot(path=sys.argv[1], clip={"x": 420, "y": 60, "width": 1036, "height": 180})
        print("errors", errs)
        await b.close()
    print("ALL OK" if not bad and not errs else f"FAILED {bad}")
    sys.exit(1 if bad or errs else 0)

asyncio.run(main())
