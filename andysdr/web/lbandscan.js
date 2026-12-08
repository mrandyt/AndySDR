/* Scan the Inmarsat L-band (1537–1546 MHz) on the main receiver (RSP2, Port B + bias-T) for live carriers, list them,
   keep an activity log, and optionally lock onto one carrier and follow its drift.  Client-side: steps the VFO across
   the band, reads each spectrum frame, finds narrow carriers above the noise, then restores the radio.
   No call audio, no codec, no message content — this only shows that a channel is active and what kind it is. */
(function () {
  const $ = (id) => document.getElementById(id);
  // ~1.6 MHz windows (RSP2 fs 2.4 MS/s, keep clear of the edges). The range follows the choice next to the Scan button:
  // Inmarsat (1525-1559 MHz, ~15 s) or everything the patch can hear (1500-1660 MHz: also satnav and Iridium, ~1 min)
  const RANGES = { inmarsat: [1525.0e6, 1559.0e6], full: [1500.0e6, 1660.0e6], quick: [1537.0e6, 1546.2e6] };
  let LO = 1537.0e6, HI = 1546.2e6;
  const STEP = 1.6e6;
  let running = false, lock = null, stopAsked = false;                       // lock = {freq, type, timer} while following a carrier

  function latest() { return (typeof spec !== "undefined" && spec) ? spec : null; }
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  // ---- pure, testable helpers (also on window.LBAND for the node test) ----
  function classify(p) {
    const mhz = p.freq / 1e6, w = p.width || 0;
    if (mhz >= 1610 && mhz < 1626.5) return { t: "Iridium – shown only, not decoded", sub: "", data: false, voice: false };
    if (mhz >= 1559 && mhz < 1610) return { t: "Satellite navigation (GPS / Galileo / GLONASS) – not decoded", sub: "", data: false, voice: false };
    if (mhz >= 1626.5) return { t: "Other L-band carrier – not decoded", sub: "", data: false, voice: false };
    if (mhz < 1525) return { t: "Below the Inmarsat band – not decoded", sub: "", data: false, voice: false };
    if (mhz < 1544) return w <= 3000 ? { t: "Ship data (STD-C / EGC)", sub: "stdc", data: true, voice: false }
                                     : { t: "Inmarsat-C channel", sub: "stdc", data: true, voice: false };
    if (w >= 7000) return { t: "AERO-H data (10.5 kbit/s)", sub: "p10500", data: true, voice: false };
    if (w >= 5000) return { t: "Voice / call channel (AERO-C) — not decoded", sub: "auto", data: false, voice: true };
    return { t: "Aircraft data (AERO 600/1200)", sub: "auto", data: true, voice: false };
  }

  // merge one scan's carriers into the activity log: same carrier (within 5 kHz) accumulates first/last/duration/peak.
  function logMerge(store, found, now) {
    for (const p of found) {
      const cls = p.cls || classify(p);
      let e = store.find((q) => Math.abs(q.freq - p.freq) < 5000);
      if (!e) { e = { freq: p.freq, type: cls.t, voice: cls.voice, first: now, last: now, seen: 0, peak: p.snr }; store.push(e); }
      e.last = now;
      e.seen += 1;
      e.freq = Math.round(e.freq * 0.7 + p.freq * 0.3);   // track small drift
      e.type = cls.t; e.voice = cls.voice;
      if (p.snr > e.peak) e.peak = p.snr;
    }
    store.sort((a, b) => a.freq - b.freq);
    return store;
  }
  window.LBAND = { classify, logMerge };

  function loadLog() { try { return JSON.parse(localStorage.getItem("andysdr_lband_log") || "[]"); } catch (e) { return []; } }
  function saveLog(s) { try { localStorage.setItem("andysdr_lband_log", JSON.stringify(s.slice(-200))); } catch (e) { /* */ } }
  const dur = (e) => { const s = Math.max(0, Math.round((e.last - e.first) / 1000)); return s < 60 ? s + "s" : Math.round(s / 60) + "m"; };
  const ago = (t) => { const s = Math.round((Date.now() - t) / 1000); return s < 60 ? s + "s ago" : s < 3600 ? Math.round(s / 60) + "m ago" : Math.round(s / 3600) + "h ago"; };

  function peaks(fr) {
    const { center, fs, data } = fr, n = data.length, out = [];
    const db = (i) => -130 + data[i] / 255 * 120;
    const sorted = Array.from(data).sort((a, b) => a - b);
    const floorDb = -130 + sorted[Math.floor(n / 2)] / 255 * 120;
    for (let i = 3; i < n - 3; i++) {
      const f = center - fs / 2 + i / n * fs;
      if (f < LO - 5000 || f > HI + 5000) continue;
      if (Math.abs(f - center) < 8000) continue;
      const v = db(i);
      if (v < floorDb + 10) continue;
      if (v < db(i - 1) || v < db(i + 1)) continue;
      if (v - db(i - 3) < 6 && v - db(i + 3) < 6) continue;
      const binHz = fs / n; let lo = i, hi = i;
      while (lo > 1 && db(lo - 1) > v - 6) lo--;
      while (hi < n - 2 && db(hi + 1) > v - 6) hi++;
      out.push({ freq: Math.round(f), snr: Math.round(v - floorDb), width: Math.round((hi - lo + 1) * binHz) });
    }
    return out;
  }

  // find the strongest carrier within ±tolHz of a frequency in the current frame (for follow-drift)
  function peakNear(fr, freq, tolHz) {
    let best = null;
    for (const p of peaks(fr)) if (Math.abs(p.freq - freq) <= tolHz && (!best || p.snr > best.snr)) best = p;
    return best;
  }

  function renderLog() {
    const box = $("lbandLogBox"); if (!box) return;
    const store = loadLog();
    if (!store.length) { box.innerHTML = '<p class="small muted">No L-band activity logged yet. Run a scan.</p>'; return; }
    const rows = store.slice().sort((a, b) => b.last - a.last).map((e) =>
      `<tr${lock && Math.abs(lock.freq - e.freq) < 5000 ? ' class="running"' : ""}><td>${(e.freq / 1e6).toFixed(4)}</td><td>${e.type}</td>` +
      `<td>+${e.peak} dB</td><td>${dur(e)}</td><td>${ago(e.last)}</td>` +
      `<td><button class="btn sm" data-lock="${e.freq}" data-type="${e.voice ? "voice" : "data"}">${lock && Math.abs(lock.freq - e.freq) < 5000 ? "Unlock" : "Lock"}</button></td></tr>`).join("");
    box.innerHTML = `<table class="tbl"><tr><th>Freq MHz</th><th>Type</th><th>Peak</th><th>Active</th><th>Last</th><th></th></tr>${rows}</table>` +
      `<div class="row" style="margin-top:6px"><button class="btn sm" id="lbandLogClear">Clear log</button></div>`;
    $("lbandLogClear").onclick = () => { saveLog([]); renderLog(); };
    box.querySelectorAll("[data-lock]").forEach((b) => b.onclick = () => toggleLock(+b.dataset.lock, b.dataset.type));
  }

  // lock onto a carrier and follow its drift: re-centre the VFO on the strongest peak within ±6 kHz every few seconds.
  // Voice/call channels are followed and logged as active, never decoded.
  function toggleLock(freq, type) {
    if (lock) { clearInterval(lock.timer); if (Math.abs(lock.freq - freq) < 5000) { lock = null; renderLog(); return; } lock = null; }
    send({ main: true, cmd: "tune", freq, mode: "DIG25" });
    if (type === "voice" && typeof toast === "function")
      toast("Following a voice / call channel: AndySDR shows it is active but does not decode the call.", "info");
    lock = { freq, type, timer: 0 };
    lock.timer = setInterval(() => {
      const fr = latest(); if (!fr) return;
      const p = peakNear(fr, lock.freq, 6000);
      const store = loadLog(), now = Date.now();
      if (p) {
        if (Math.abs(p.freq - lock.freq) > 300) { lock.freq = p.freq; send({ main: true, cmd: "tune", freq: p.freq, mode: "DIG25" }); }
        logMerge(store, [{ freq: p.freq, snr: p.snr, width: p.width, cls: classify(p) }], now);
        saveLog(store);
      }
      renderLog();
    }, 3000);
    renderLog();
  }
  window.lbandUnlock = () => { if (lock) { clearInterval(lock.timer); lock = null; renderLog(); } };

  const scanBtn = () => document.querySelector('#aeroFreqs button[data-m="scan"]');
  window.lbandScan = async function () {
    if (running) { stopAsked = true; return; }          // pressing the button again while it sweeps stops it
    running = true; stopAsked = false;
    const rsel = $("lbandRange"), rk = (rsel && rsel.value) || "inmarsat";
    [LO, HI] = RANGES[rk] || RANGES.inmarsat;
    const sb = scanBtn(); if (sb) { sb.textContent = "■ Stop scan"; sb.classList.add("on"); }
    const box = $("lbandScanBox");
    const prevFreq = S.freq, prevDec = S.decoder, prevSub = S.decoder_sub;
    const found = [];
    try {
      if (S.decoder === "aero") send({ main: true, cmd: "decoder", id: "" });
      send({ main: true, cmd: "device_setting", key: "antenna", value: "Antenna B" });
      await sleep(300);
      const centres = [];
      for (let c = LO + STEP / 2; c < HI; c += STEP) centres.push(c);
      for (let k = 0; k < centres.length; k++) {
        if (stopAsked) throw "you stopped it – back where you were";
        box.innerHTML = `Scanning L-band… ${Math.round((k / centres.length) * 100)}%`;
        send({ main: true, cmd: "tune", freq: Math.round(centres[k]), mode: "DIG25" });
        await sleep(650);
        const fr = latest();
        if (fr) for (const p of peaks(fr)) {
          const near = found.find((q) => Math.abs(q.freq - p.freq) < 4000);
          if (near) { if (p.snr > near.snr) { near.snr = p.snr; near.freq = p.freq; } }
          else found.push(p);
        }
      }
      found.sort((a, b) => a.freq - b.freq);
      for (const p of found) p.cls = classify(p);
      const store = logMerge(loadLog(), found, Date.now());   // keep every carrier in the activity log
      saveLog(store); renderLog();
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
        box.innerHTML = `<b>${found.length} carriers found</b> – auto-tuning the strongest data channel. Click any to tune, or Lock it in the activity log below:<table class="tbl" style="margin-top:4px"><tr><th>Freq</th><th>Signal</th><th>Width</th><th>Type</th></tr>` +
          found.map((p) => `<tr class="lbandHit${p === best ? " running" : ""}" data-f="${p.freq}" data-sub="${p.cls.sub}" style="cursor:pointer"><td>${(p.freq / 1e6).toFixed(4)}</td><td>+${p.snr} dB</td><td>${(p.width / 1000).toFixed(1)} kHz</td><td>${p.cls.t}</td></tr>`).join("") + "</table>";
        box.querySelectorAll(".lbandHit").forEach((b) => b.onclick = () => startOn(+b.dataset.f, b.dataset.sub));
        startOn(best.freq, best.cls.sub);
      }
    } catch (e) {
      box.textContent = "Scan stopped: " + e;
      send({ main: true, cmd: "tune", freq: prevFreq, mode: "DIG25" });
      if (prevDec === "aero") setTimeout(() => send({ main: true, cmd: "decoder", id: "aero", sub: prevSub }), 200);
    } finally {
      running = false; stopAsked = false;
      const sb = scanBtn(); if (sb) { sb.textContent = "🔍 Scan L-band"; sb.classList.remove("on"); }
    }
  };
  function initRange() {
    const r = $("lbandRange"); if (!r) return;
    try { r.value = localStorage.getItem("andysdr_lband_range") || "inmarsat"; } catch (e) { /* private */ }
    r.onchange = () => { try { localStorage.setItem("andysdr_lband_range", r.value); } catch (e) { /* private */ } };
  }
  const boot = () => { renderLog(); initRange(); };
  if (document.readyState !== "loading") boot(); else document.addEventListener("DOMContentLoaded", boot);
})();
