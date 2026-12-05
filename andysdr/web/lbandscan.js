/* Scan the Inmarsat L-band (1537–1546 MHz) on the main receiver (RSP2, Port B + bias-T) for live carriers and list
   them to click.  Client-side: it steps the VFO across the band, reads the spectrum frame at each step, finds narrow
   carriers above the noise, then restores the radio.  Future-proof – the fixed channel numbers drift, carriers don't. */
(function () {
  const $ = (id) => document.getElementById(id);
  const LO = 1537.0e6, HI = 1546.2e6, STEP = 1.6e6;      // ~1.6 MHz windows (RSP2 fs 2.4 MS/s, keep clear of the edges)
  let running = false;

  function latest() { return (typeof spec !== "undefined" && spec) ? spec : null; }
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  // pull carriers out of one spectrum frame: narrow peaks well above the local noise, DC spike and edges ignored
  function peaks(fr) {
    const { center, fs, data } = fr, n = data.length, out = [];
    const db = (i) => -130 + data[i] / 255 * 120;
    const sorted = Array.from(data).sort((a, b) => a - b);
    const floorDb = -130 + sorted[Math.floor(n / 2)] / 255 * 120;
    for (let i = 3; i < n - 3; i++) {
      const f = center - fs / 2 + i / n * fs;
      if (f < LO - 5000 || f > HI + 5000) continue;
      if (Math.abs(f - center) < 8000) continue;          // the receiver's own DC spike
      const v = db(i);
      if (v < floorDb + 10) continue;                     // at least 10 dB over the noise
      if (v < db(i - 1) || v < db(i + 1)) continue;       // a local peak
      if (v - db(i - 3) < 6 && v - db(i + 3) < 6) continue; // and reasonably narrow
      out.push({ freq: Math.round(f), snr: Math.round(v - floorDb) });
    }
    return out;
  }

  window.lbandScan = async function () {
    if (running) return;
    running = true;
    const box = $("lbandScanBox");
    const prevFreq = S.freq, prevDec = S.decoder, prevSub = S.decoder_sub;
    const found = [];
    try {
      if (S.decoder === "aero") send({ cmd: "decoder", id: "" });   // stop decoding while we sweep
      send({ cmd: "device_setting", key: "antenna", value: "Antenna B" });
      await sleep(300);
      const centres = [];
      for (let c = LO + STEP / 2; c < HI; c += STEP) centres.push(c);
      for (let k = 0; k < centres.length; k++) {
        box.innerHTML = `Scanning L-band… ${Math.round((k / centres.length) * 100)}%`;
        send({ cmd: "tune", freq: Math.round(centres[k]), mode: "DIG25" });
        await sleep(650);                                 // let the retune settle and a fresh frame arrive
        const fr = latest();
        if (fr) for (const p of peaks(fr)) {
          const near = found.find((q) => Math.abs(q.freq - p.freq) < 4000);
          if (near) { if (p.snr > near.snr) { near.snr = p.snr; near.freq = p.freq; } }
          else found.push(p);
        }
      }
      found.sort((a, b) => a.freq - b.freq);
      const startOn = (f) => {
        send({ cmd: "tune", freq: f, mode: "DIG25" });
        const sub = f < 1544e6 ? "stdc" : "auto";          // below ~1544 is STD-C territory; the AERO channels are 1545–1546
        $("aeroMode") && ($("aeroMode").value = sub);
        setTimeout(() => { send({ cmd: "decoder", id: "aero", sub }); setTimeout(() => send({ cmd: "aero_centre" }), 2500); }, 200);
      };
      if (!found.length) {
        box.innerHTML = "No carriers found on the L-band. Check the patch is on Port B with bias-T on and pointed at the satellite, then try again.";
        send({ cmd: "tune", freq: prevFreq, mode: "DIG25" });
        if (prevDec === "aero") setTimeout(() => send({ cmd: "decoder", id: "aero", sub: prevSub }), 200);
      } else {
        const best = found.slice().sort((a, b) => b.snr - a.snr)[0];   // auto-start the strongest and let AERO lock it
        box.innerHTML = `<b>Carriers found</b> – auto-tuning the strongest (${(best.freq / 1e6).toFixed(4)} MHz, +${best.snr} dB) and starting AERO. Click another to switch:<br>` +
          found.map((p) => `<button class="btn sm lbandHit${p === best ? " running" : ""}" data-f="${p.freq}">${(p.freq / 1e6).toFixed(4)} MHz · +${p.snr} dB</button>`).join(" ");
        box.querySelectorAll(".lbandHit").forEach((b) => b.onclick = () => startOn(+b.dataset.f));
        startOn(best.freq);
      }
    } catch (e) {
      box.textContent = "Scan stopped: " + e;
      send({ cmd: "tune", freq: prevFreq, mode: "DIG25" });
      if (prevDec === "aero") setTimeout(() => send({ cmd: "decoder", id: "aero", sub: prevSub }), 200);
    } finally {
      running = false;
    }
  };
})();
