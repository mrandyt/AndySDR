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
      // estimate the carrier's width (bins within 6 dB of the peak) -> kHz, to classify the signal type
      const binHz = fs / n; let lo = i, hi = i;
      while (lo > 1 && db(lo - 1) > v - 6) lo--;
      while (hi < n - 2 && db(hi + 1) > v - 6) hi++;
      const widthHz = (hi - lo + 1) * binHz;
      out.push({ freq: Math.round(f), snr: Math.round(v - floorDb), width: Math.round(widthHz) });
    }
    return out;
  }

  function classify(p) {
    const mhz = p.freq / 1e6, w = p.width || 0;
    if (mhz < 1544) return w <= 3000 ? { t: "Ship data (STD-C / EGC)", sub: "stdc", data: true } : { t: "Inmarsat-C channel", sub: "stdc", data: true };
    // AERO region 1544-1547
    if (w >= 7000) return { t: "AERO-H data (10.5 kbit/s)", sub: "p10500", data: true };
    if (w >= 5000) return { t: "Voice / call channel (AERO-C) — not decoded", sub: "auto", data: false };
    return { t: "Aircraft data (AERO 600/1200)", sub: "auto", data: true };
  }

  window.lbandScan = async function () {
    if (running) return;
    running = true;
    const box = $("lbandScanBox");
    const prevFreq = S.freq, prevDec = S.decoder, prevSub = S.decoder_sub;
    const found = [];
    try {
      if (S.decoder === "aero") send({ main: true, cmd: "decoder", id: "" });   // stop decoding while we sweep
      send({ main: true, cmd: "device_setting", key: "antenna", value: "Antenna B" });
      await sleep(300);
      const centres = [];
      for (let c = LO + STEP / 2; c < HI; c += STEP) centres.push(c);
      for (let k = 0; k < centres.length; k++) {
        box.innerHTML = `Scanning L-band… ${Math.round((k / centres.length) * 100)}%`;
        send({ main: true, cmd: "tune", freq: Math.round(centres[k]), mode: "DIG25" });
        await sleep(650);                                 // let the retune settle and a fresh frame arrive
        const fr = latest();
        if (fr) for (const p of peaks(fr)) {
          const near = found.find((q) => Math.abs(q.freq - p.freq) < 4000);
          if (near) { if (p.snr > near.snr) { near.snr = p.snr; near.freq = p.freq; } }
          else found.push(p);
        }
      }
      found.sort((a, b) => a.freq - b.freq);
      // classify by frequency region and width (like OnAir): what kind of signal each carrier is
      for (const p of found) p.cls = classify(p);
      const startOn = (f, sub) => {
        send({ main: true, cmd: "tune", freq: f, mode: "DIG25" });
        sub = sub || (f < 1544e6 ? "stdc" : "auto");
        $("aeroMode") && ($("aeroMode").value = sub);
        setTimeout(() => { send({ main: true, cmd: "decoder", id: "aero", sub }); setTimeout(() => send({ main: true, cmd: "aero_centre" }), 2500); }, 200);
      };
      if (!found.length) {
        box.innerHTML = "No carriers found on the L-band. Check the patch is on Port B with bias-T on and pointed at the satellite, then try again.";
        send({ main: true, cmd: "tune", freq: prevFreq, mode: "DIG25" });
        if (prevDec === "aero") setTimeout(() => send({ main: true, cmd: "decoder", id: "aero", sub: prevSub }), 200);
      } else {
        const dataHits = found.filter((p) => p.cls.data);
        const best = (dataHits.length ? dataHits : found).slice().sort((a, b) => b.snr - a.snr)[0];
        box.innerHTML = `<b>${found.length} carriers found</b> – auto-tuning the strongest data channel. Click any to switch:<table class="tbl" style="margin-top:4px"><tr><th>Freq</th><th>Signal</th><th>Width</th><th>Type</th></tr>` +
          found.map((p) => `<tr class="lbandHit${p === best ? " running" : ""}" data-f="${p.freq}" data-sub="${p.cls.sub}" style="cursor:pointer"><td>${(p.freq / 1e6).toFixed(4)}</td><td>+${p.snr} dB</td><td>${(p.width / 1000).toFixed(1)} kHz</td><td>${p.cls.t}</td></tr>`).join("") + "</table>";
        box.querySelectorAll(".lbandHit").forEach((b) => b.onclick = () => startOn(+b.dataset.f, b.dataset.sub));
        startOn(best.freq, best.cls.sub);
      }
    } catch (e) {
      box.textContent = "Scan stopped: " + e;
      send({ main: true, cmd: "tune", freq: prevFreq, mode: "DIG25" });
      if (prevDec === "aero") setTimeout(() => send({ main: true, cmd: "decoder", id: "aero", sub: prevSub }), 200);
    } finally {
      running = false;
    }
  };
})();
