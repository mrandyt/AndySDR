"""Unknown-signal captures: the Download IQ / Sound buttons save the file into the Downloads folder when the window is
on the radio PC (the desktop window cannot do browser downloads).  Needs a server on :8077 started with
HOME=/tmp/sdrhome APPDATA=/tmp/sdrhome and a capture folder made by this script."""
import asyncio, json, os, wave
from playwright.async_api import async_playwright

HOME = "/tmp/sdrhome"
CID = "20261220_104414_453.1000MHz"
d = os.path.join(HOME, ".andysdr", "recordings", "unknown", CID)
os.makedirs(d, exist_ok=True)
payload = bytes(range(256)) * 400
open(os.path.join(d, "iq.cu8"), "wb").write(payload)
with wave.open(os.path.join(d, "audio.wav"), "wb") as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(48000); w.writeframes(b"\0\0" * 4800)
json.dump({"id": CID, "when": "Sun 20 Dec 10:44:14", "freq_hz": 453100000, "centre_hz": 453350000, "fs": 960000,
           "mode": "USB", "pre_s": 10.1, "post_s": 20.0, "iq_bytes": len(payload), "auto": {}}, open(os.path.join(d, "info.json"), "w"))
dl = os.path.join(HOME, "Downloads")
for f in (f"{CID}_960000sps.cu8", f"{CID}.wav"):
    try: os.remove(os.path.join(dl, f))
    except OSError: pass

async def main():
    fails = []
    async with async_playwright() as p:
        b = await p.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
        ctx = await b.new_context(viewport={"width": 1456, "height": 819}, accept_downloads=True)
        pg = await ctx.new_page()
        errs = []; pg.on("pageerror", lambda e: errs.append(str(e)))
        browser_downloads = []; pg.on("download", lambda x: browser_downloads.append(x.suggested_filename))
        await pg.goto("http://127.0.0.1:8077/"); await pg.wait_for_timeout(2500)
        await pg.evaluate("send({cmd:'unknown_list'})"); await pg.wait_for_timeout(1200)
        n = await pg.evaluate("document.querySelectorAll('.unkcard a.dl[data-kind=recordings]').length")
        print(("PASS" if n == 2 else "FAIL"), "both download buttons use the desktop save route:", n)
        if n != 2: fails.append("buttons")
        await pg.evaluate("document.querySelector('.unkcard a.dl[download$=\".cu8\"]').click()")
        await pg.evaluate("document.querySelector('.unkcard a.dl[download$=\".wav\"]').click()")
        await pg.wait_for_timeout(1500)
        for f, want in ((f"{CID}_960000sps.cu8", len(payload)), (f"{CID}.wav", 9644)):
            pth = os.path.join(dl, f); ok = os.path.isfile(pth) and os.path.getsize(pth) == want
            print(("PASS" if ok else "FAIL"), f"saved into Downloads: {f}", os.path.getsize(pth) if os.path.isfile(pth) else "missing")
            if not ok: fails.append(f)
        print(("PASS" if not browser_downloads else "FAIL"), "no browser-style download was started:", browser_downloads)
        if browser_downloads: fails.append("browser download")
        print("errors", errs); print("OK" if not fails and not errs else "FAIL", fails)
        await b.close()
asyncio.run(main())
