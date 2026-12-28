/* The RECEIVER 2 screen (the Nooelec / RTL-SDR dongle) and the status strip shown under the tabs on every screen. */
const RX2_DURS = [[90, "90 seconds"], [300, "5 minutes"], [900, "15 minutes"], [3600, "1 hour"], [0, "Until I stop it"]];
const RX2 = { dur: (() => { try { const v = parseInt(localStorage.getItem("andysdr_rx2_dur"), 10); return RX2_DURS.some((d) => d[0] === v) ? v : 900; } catch (e) { return 900; } })(), tone: false, live: null, log: [], spec: null, best: null, ctlKey: "", wfLast: 0, preset: "meteor", custom: "", lastDraw: 0 };
const RX2_PRESETS = [
  { id: "meteor", label: "Meteor-M satellite, 137.900 MHz", f: 137.9e6, bw: 60e3, sat: true },
  { id: "meteor2", label: "Meteor-M satellite, 137.100 MHz", f: 137.1e6, bw: 60e3, sat: true },
  { id: "acars", label: "Aircraft messages (ACARS) 131.725 MHz – busy all day, good for aiming", f: 131.725e6, bw: 8e3 },
  { id: "acars2", label: "Aircraft messages (ACARS) 131.525 MHz", f: 131.525e6, bw: 8e3 },
  { id: "acars3", label: "Aircraft messages (ACARS) 131.825 MHz", f: 131.825e6, bw: 8e3 },
  { id: "custom", label: "Another frequency …", f: 0, bw: 12e3 },
];
const rx2Lbl = (t) => String(t || "").replace(/\s*::.*$/, "");
const rx2$ = (id) => document.getElementById(id);
const rx2Visible = () => { const e = rx2$("tab-rx2"); return !!(e && e.offsetParent); };
function rx2Cd(sec) {
  sec = Math.max(0, Math.round(sec));
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  return h ? `${h} h ${m} min` : m >= 5 ? `${m} min` : m ? `${m} min ${s} s` : `${s} s`;
}
const rx2Hm = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

/* ---------- what is it doing right now? (one place, used by the banner, the strip and the tiles) ---------- */
function rx2State() {
  const r = SCH && SCH.satrx;
  if (!r) return { k: "na", chip: "not available", title: "Not available", sub: "Waiting for the program to report in …" };
  const lv = RX2.live && RX2.live.on !== undefined ? RX2.live : r.live;
  const name = r.using || (r.devices && r.devices[0] && r.devices[0].label) || "";
  if (lv && lv.on) {
    if (lv.preview) return { k: "view", chip: `live view${lv.left != null ? " · " + rx2Cd(lv.left) + " left" : ""}`, title: "LIVE VIEW – nothing is being recorded",
      sub: `Listening on ${fmtMHz(lv.freq, 3)} MHz so you can see it working${lv.left != null ? " · stops by itself in " + rx2Cd(lv.left) : " · stays on until you press Stop"}` };
    return { k: "rec", chip: `RECORDING ${lv.name ? String(lv.name).split(" pass")[0] : ""}`.trim(), title: `RECORDING – ${lv.name ? String(lv.name).split(" pass")[0] : "a pass"}`,
      sub: `${fmtMHz(lv.freq, 4)} MHz · ${rx2Cd(lv.elapsed)} so far${lv.el != null ? " · satellite " + lv.el + "° up" : ""}${lv.images ? " · " + lv.images + " picture" + (lv.images > 1 ? "s" : "") + " so far" : ""}` };
  }
  if (!r.enabled) return { k: "off", chip: "switched off", title: "SWITCHED OFF", sub: "The Nooelec is not being used. Switch it on and the Meteor passes will be recorded on it." };
  if (!r.driver) return { k: "bad", chip: "driver missing", title: "PROBLEM – the RTL-SDR driver is missing", sub: "rtlsdr.dll was not found. Reinstall AndySDR." };
  if (!(r.devices || []).length) return { k: "bad", chip: "not found", title: "PROBLEM – no dongle found", sub: "Plug the Nooelec in (and check it uses the WinUSB driver in Zadig). The main radio will take the passes meanwhile." };
  if (!name) return { k: "bad", chip: "not found", title: "PROBLEM – the chosen dongle is not plugged in", sub: "Pick another one in Scheduler → Second receiver, or plug it back in." };
  if (r.error && r.fail_in > 0) return { k: "bad", chip: "problem", title: "PROBLEM – it could not start", sub: `${r.error}. The main radio takes passes for the next ${rx2Cd(r.fail_in)}.` };
  const now = Date.now() / 1000, nx = (r.next || []).find((p) => p.los > now);
  if (!nx) return { k: "wait", chip: "ready", title: "READY – waiting", sub: SCH.sats && SCH.sats.observer ? "No Meteor pass in the next few days." : "Set your position in Scheduler so it can work out the passes." };
  if (nx.aos <= now + 120) return { k: "wait", chip: "pass starting", title: "PASS STARTING", sub: `${String(nx.name).split(" ")[0]} ${nx.name.replace(/^\S+\s*/, "")} is rising · up to ${nx.max_el}°` };
  return { k: "wait", chip: `next pass in ${rx2Cd(nx.aos - now)}`, title: "READY – waiting for the next pass",
    sub: `${nx.name} at ${rx2Hm(nx.aos)}, up to ${nx.max_el}° – starts in ${rx2Cd(nx.aos - now)}. It switches itself on and off.` };
}

/* ---------- the strip under the tabs (both receivers, on every screen) ---------- */
function rx1Lock() {
  // a big lock light on Receiver 1 while a satellite data decoder runs (AERO / STD-C)
  if (S.decoder !== "aero") return "";
  let st = {}; try { st = DL.status.aero || {}; } catch (e) { /* not loaded yet */ }
  const lk = st.running && st.state === "locked";
  const what = S.decoder_sub === "stdc" ? "STD-C" : "AERO";
  return `<span class="rxs-lock ${lk ? "ok" : ""}" title="${what} decoder: ${lk ? "locked on – decoding" : "not locked"}"><i class="led lockled ${lk ? "locked on" : "red on"}"></i>${what} ${lk ? "LOCKED" : "NOT LOCKED"}</span>`;
}

function rx3Chip() {
  const d = window.RX3S;
  const on = d && d.running;
  const name = d && d.device ? (d.device.replace("rtlsdr:", "Nooelec ")) : "not in use";
  const line = on ? (d.mode === "scan" ? "Searching" : d.mode === "meteor" ? `Meteor pings – ${d.pings || 0}` : d.mode === "adsb" ? "ADS-B aircraft (1090 MHz)" : d.mode === "vdl2" ? `VDL2/ACARS – ${d.acars || 0} msgs` : d.mode === "manual" ? "Manual radio" : `Weather balloons – ${d.detail || "searching"}`) : (d && d.error ? d.error : "off");
  return `<div class="rxs-chip ${on ? "on" : "off"}" role="button" tabindex="0" data-go3 title="Third receiver (discone): ADS-B, VDL2, search, meteor showers, manual listening"><i class="rxs-dot ${on ? "ok" : ""}"></i><div><small>RECEIVER 3</small><b>${esc(name)}</b><span>${esc(line)}</span></div></div>`;
}

function rx4Chip() {
  // Receiver 4: STD-C on the L-band patch's own dongle (Settings > Receivers > Fourth receiver)
  const d = window.RX4S;
  if (!d || !d.enabled) return `<div class="rxs-chip off" title="A spare RTL-SDR can run STD-C on the L-band patch all the time (Settings > Receivers > Fourth receiver)"><i class="rxs-dot"></i><div><small>RECEIVER 4</small><b>spare</b><span>not in use</span></div></div>`;
  const on = !!d.running, lk = on && d.locked;
  const snr = d.snr != null ? d.snr : d.off_snr;
  const line = on ? `${d.doing || "starting"}${snr != null ? " · " + (+snr).toFixed(1) + " dB" : ""}` : (d.error || "off");
  return `<div class="rxs-chip ${on ? "on" : "off"}" title="Fourth receiver: STD-C on its own dongle (${esc(d.device || "")})"><i class="rxs-dot ${lk ? "ok" : ""}"></i><div><small>RECEIVER 4</small><b>STD-C dongle</b><span>${esc(line)}</span></div></div>`;
}

function rx5Chip() {
  // Receiver 5: ADS-B on its own dongle (Settings > Receivers > Fifth receiver). Click it to open the ADS-B tab.
  const d = window.RX5S;
  if (!d || !d.enabled) return `<div class="rxs-chip off" title="A spare RTL-SDR on a 1080-1090 MHz aerial can run ADS-B all the time (Settings > Receivers > Fifth receiver)"><i class="rxs-dot"></i><div><small>RECEIVER 5</small><b>spare</b><span>not in use</span></div></div>`;
  const on = !!d.running, n = d.aircraft;
  const line = on ? (n != null ? `${n} aircraft \u00b7 ${d.rate != null ? d.rate : 0} msg/s${d.max_range ? " \u00b7 " + d.max_range + " NM" : ""}` : "starting") : (d.error || "off");
  return `<div class="rxs-chip ${on ? "on" : "off"}" role="button" tabindex="0" data-go5 title="Fifth receiver: ADS-B on its own dongle (${esc(d.device || "")}). Click to open the ADS-B tab."><i class="rxs-dot ${on && n ? "ok" : ""}"></i><div><small>RECEIVER 5</small><b>ADS-B dongle</b><span>${esc(line)}</span></div></div>`;
}

function rxStripRender() {
  const el = rx2$("rxStrip"); if (!el || !S) return;
  if (document.activeElement && document.activeElement.id === "rxsAnt") return;   // don't close the antenna list while it is open
  let main = "Listening";
  if (S.scan === "scan") main = "Scanning the memory"; else if (S.scan === "search") main = "Searching for signals";
  else if (S.freq) main = `Tuned to ${fmtMHz(S.freq, 4)} MHz ${S.mode || ""}`;
  const run = SCH && SCH.running;
  if (run) main = `Recording: ${String(run.name).split(" pass")[0]} until ${run.until}`;
  const st = rx2State(), r = SCH && SCH.satrx;
  const dev2 = r && (r.using || (r.devices && r.devices[0] && r.devices[0].label)) || "";
  // 20 Dec: only a receiver with several aerial inputs (the RSP2) gets the input box. An RTL dongle such as the V4L has one
  // socket, and the box used to show RSP2 inputs that did nothing there.
  const ants = (typeof DEV !== "undefined" && DEV && DEV.antennas) || [];
  const antBox = ants.length > 1
    ? `<select class="rxs-ant" id="rxsAnt" title="Which aerial input of this receiver is in use (RSP2: A is the HF loop, B the discone - keep bias-T off)">${ants.map(a => `<option ${(S.ant_now || DEV.antenna) === a ? "selected" : ""}>${esc(a)}</option>`).join("")}</select>` : "";
  el.innerHTML = `<div class="rxs-chip on"><i class="rxs-dot ok"></i><div><small>RECEIVER 1</small><b>${esc(S.device || "–")}</b><span>${esc(main)}</span></div>
    ${rx1Lock()}
    ${antBox}</div>
    <div class="rxs-chip rx2s ${st.k}" role="button" tabindex="0" data-go="rx2" title="Open the 2nd receiver screen"><i class="rxs-dot"></i><div><small>RECEIVER 2</small><b title="${esc(dev2)}">${esc(rx2Lbl(dev2) || (r && r.enabled ? "no dongle found" : "not in use"))}</b><span>${esc(st.chip)}</span></div></div>
    ${rx3Chip()}
    ${rx4Chip()}
    ${rx5Chip()}`;
  const ant = rx2$("rxsAnt");
  if (ant) { ant.onclick = (e) => e.stopPropagation(); ant.onchange = () => send({ cmd: "device_setting", key: "antenna_now", value: ant.value }); }
  const g3 = el.querySelector("[data-go3]");
  if (g3) g3.onclick = () => { const c = document.getElementById("rx3Card"); if (c) c.open = true; window.showSettings("receivers", "rx3Card"); };
  const g5 = el.querySelector("[data-go5]");
  if (g5) g5.onclick = () => showTab("adsb");
  const go = el.querySelector("[data-go]");
  go.onclick = () => showTab("rx2");
  const b = rx2$("rx2Badge"); if (b) b.hidden = st.k !== "rec" && st.k !== "view";
}

/* ---------- manual RF gain (works while it is recording or in live view, and is remembered) ---------- */
const RX2G = { drag: false, sendT: 0, last: null };
function rx2GainSet(v, final) {
  const r = SCH && SCH.satrx; if (!r) return;
  v = Math.max(r.gain_min, Math.min(r.gain_max, Math.round(v * 2) / 2));
  rx2$("rx2GVal").textContent = v.toFixed(1) + " dB"; rx2$("rx2GRange").value = v;
  const now = Date.now();
  if (final || now - RX2G.sendT > 150) { RX2G.sendT = now; RX2G.last = v; send({ cmd: "satrx_gain", gain: v, final: !!final }); }
}
(function () {
  const rg = rx2$("rx2GRange"); if (!rg) return;
  rg.oninput = () => { RX2G.drag = true; rx2GainSet(+rg.value, false); };
  rg.onchange = () => { rx2GainSet(+rg.value, true); setTimeout(() => (RX2G.drag = false), 400); };
  rx2$("rx2GDn").onclick = () => rx2GainSet(+rg.value - 1, true);
  rx2$("rx2GUp").onclick = () => rx2GainSet(+rg.value + 1, true);
})();
/* ---------- use both receivers for a pass ---------- */
(function () {
  const b = rx2$("rx2Both"); if (!b) return;
  b.onchange = () => send({ cmd: "satrx_cfg", both: b.checked });
})();
function rx2BothShow() {
  const r = SCH && SCH.satrx, b = rx2$("rx2Both"); if (!r || !b) return;
  if (document.activeElement !== b) b.checked = !!r.both;
  // A satellite that has been given its own answer on the Scheduler ignores this tick.  Without saying so, this box
  // looks as though it has changed itself whenever the two disagree.
  const own = r.both_own || [], note = rx2$("rx2BothOwn");
  if (!note) return;
  note.hidden = !own.length;
  if (own.length) {
    note.innerHTML = "\u26a0 <b>" + own.map((n) => n.replace(/\s*\(.*$/, "")).join("</b> and <b>") + "</b> " +
      (own.length === 1 ? "has its own" : "have their own") + " <b>Both receivers</b> tick on the Scheduler, which wins. " +
      "This one only applies to satellites that have not been given an answer of their own.";
  }
}
function rx2GainShow() {
  const r = SCH && SCH.satrx, rg = rx2$("rx2GRange"); if (!r || !rg) return;
  rg.min = r.gain_min; rg.max = r.gain_max;
  const lv = RX2.live && RX2.live.on ? RX2.live : null;
  const g = lv && lv.gain != null ? Number(lv.gain) : r.gain;
  if (!RX2G.drag && document.activeElement !== rg) { rg.value = g; rx2$("rx2GVal").textContent = g.toFixed(1) + " dB"; }
  rx2$("rx2GHelp").textContent = r.gain_mode === "auto"
    ? "'Learn the best' is on (Settings): each pass starts from this number and the program tries a little lower and higher on later passes. Changing it here sets the new starting point."
    : "Turn it up until the background noise (the grass on the trace) just starts to rise, but stop before the waterfall turns bright all over or lots of false spikes appear – that means it is too high. There is no single right number - it depends on your antenna and dongle, so try a few steps over a pass and keep the one that gives the best SNR.";
}

/* ---------- the screen ---------- */
function rx2Render() {
  const r = SCH && SCH.satrx; if (!r || !rx2Visible()) return;
  const st = rx2State(), lv = (RX2.live && RX2.live.on !== undefined ? RX2.live : r.live) || { on: false };
  const ban = rx2$("rx2Banner"); ban.className = "rx2-banner " + st.k;
  rx2$("rx2Title").textContent = st.title; rx2$("rx2Sub").textContent = st.sub;
  const btn = [];
  if (!r.enabled) btn.push(`<button class="btn primary" data-a="on">Switch it on</button>`);
  btn.push(`<button class="btn" data-a="check" ${lv.on && !lv.preview ? "disabled" : ""}>Check it</button>`);
  btn.push(`<button class="btn" data-a="settings">⚙ Settings</button>`);
  const bb = rx2$("rx2Btns"); bb.innerHTML = btn.join("");
  bb.querySelectorAll("button").forEach((b) => (b.onclick = () => {
    const a = b.dataset.a;
    if (a === "on") send({ cmd: "satrx_cfg", enabled: true });
    else if (a === "check") { send({ cmd: "satrx_check" }); toast("Checking the second receiver …"); }
    else showSettings("receivers", "satRxBox");
  }));

  const nx = (r.next || []).find((p) => p.los > Date.now() / 1000), lp = r.last;
  const now = Date.now() / 1000;
  const mode = r.gain_mode === "auto" ? "learning the best" : "fixed";
  const tile = (t, big, sm) => `<div class="rx2-tile"><small>${t}</small><b>${big}</b><span>${sm || ""}</span></div>`;
  rx2$("rx2Tiles").innerHTML =
    tile("DONGLE", esc(rx2Lbl(r.using || (r.devices && r.devices[0] && r.devices[0].label)) || "none found"), `gain ${r.gain} dB (${mode})${r.bias ? " · Bias-T on" : ""}`) +
    tile("NEXT PASS", nx ? esc(String(nx.name).replace(/ \(.*/, "")) : "–", nx ? `${rx2Hm(nx.aos)} · up to ${nx.max_el}° · in ${rx2Cd(Math.max(0, nx.aos - now))}` : "none soon") +
    tile("RIGHT NOW", lv.on ? (lv.snr == null ? "measuring …" : `${lv.snr} dB`) : "idle",
      lv.on ? (lv.preview ? "signal above the noise" : `${lv.el != null ? lv.el + "° up · " : ""}${lv.range ? lv.range + " km away" : "signal above the noise"}`) : "it only wakes up for a pass") +
    tile("LAST PASS", lp ? esc(String(lp.name || lp.sat).replace(/ \(.*/, "")) : "none yet", lp ? `${fmtLocal(lp.start)} · ${esc(lp.result)}${lp.snr != null ? " · best " + lp.snr + " dB" : ""}` : "nothing recorded on this one yet");

  // live view controls
  const key = [lv.on, lv.preview, RX2.preset, RX2.dur, r.enabled, !!(r.devices || []).length].join("|");
  if (key !== RX2.ctlKey) {
    RX2.ctlKey = key;
    const pv = lv.on && lv.preview, busy = lv.on && !lv.preview;
    rx2$("rx2Ctl").innerHTML = `<label class="small">Look at <select id="rx2Pre" ${lv.on ? "disabled" : ""}>${RX2_PRESETS.map((p) => `<option value="${p.id}" ${p.id === RX2.preset ? "selected" : ""}>${esc(p.label)}</option>`).join("")}</select></label>
      <input class="inp" id="rx2Cus" placeholder="MHz" style="width:6.5em" value="${esc(RX2.custom)}" ${RX2.preset === "custom" && !lv.on ? "" : "hidden"}>
      <label class="small">for <select id="rx2Dur" ${lv.on ? "disabled" : ""}>${RX2_DURS.map((d) => `<option value="${d[0]}" ${d[0] === RX2.dur ? "selected" : ""}>${d[1]}</option>`).join("")}</select></label>
      ${pv ? `<button class="btn danger" id="rx2Go">■ Stop live view</button>` : `<button class="btn primary" id="rx2Go" ${busy || !r.enabled || !(r.devices || []).length ? "disabled" : ""}>▶ Watch live</button>`}
      <label class="small" title="A tone that rises as the signal gets stronger, so you can listen while you turn the antenna"><input type="checkbox" id="rx2Tone" ${RX2.tone ? "checked" : ""}> 🔊 Tone</label>
      <button class="btn sm" id="rx2Reset" title="Forget the best reading so far">Reset best</button>
      <span class="muted small">${busy ? "A pass is being recorded – this is its live view." : "Opens the dongle for the time you pick, nothing is recorded. A real pass always takes over."}</span>`;
    const sel = rx2$("rx2Pre"); if (sel) sel.onchange = () => { RX2.preset = sel.value; RX2.ctlKey = ""; rx2Render(); };
    const du = rx2$("rx2Dur"); if (du) du.onchange = () => { RX2.dur = parseInt(du.value, 10); try { localStorage.setItem("andysdr_rx2_dur", String(RX2.dur)); } catch (e) { /* not kept */ } RX2.ctlKey = ""; rx2Render(); };
    const tn = rx2$("rx2Tone"); if (tn) tn.onchange = () => { RX2.tone = tn.checked; if (RX2.tone) rx2ToneStart(); else rx2ToneStop(); };
    const cu = rx2$("rx2Cus"); if (cu) cu.oninput = () => (RX2.custom = cu.value);
    rx2$("rx2Reset").onclick = () => { RX2.best = null; rx2Meter(); };
    rx2$("rx2Go").onclick = () => {
      if (pv) { send({ cmd: "satrx_view", on: false }); return; }
      const p = RX2_PRESETS.find((x) => x.id === RX2.preset) || RX2_PRESETS[0];
      let f = p.f;
      if (p.id === "custom") { f = parseFloat(String(RX2.custom).replace(",", ".")) * 1e6; if (!(f >= 30e6 && f <= 1700e6)) { toast("Type a frequency in MHz, e.g. 137.9", "warn"); return; } }
      RX2.best = null; send({ cmd: "satrx_view", on: true, freq: Math.round(f), bw: p.bw, secs: RX2.dur });
    };
  }
  const idle = rx2$("rx2Idle");
  idle.hidden = !!lv.on;
  idle.innerHTML = lv.on ? "" : `<b>Nothing to show right now</b><span>${st.k === "wait" ? "This lights up by itself when a pass starts, or press “Watch live” to look at it now." : st.k === "off" ? "Switch the second receiver on first." : "Fix the problem above, then press “Check it”."}</span>`;
  rx2$("rx2LiveNote").textContent = lv.on ? `${fmtMHz(lv.freq, 4)} MHz · gain ${lv.gain != null ? Number(lv.gain).toFixed(1) : "–"} dB` : "";
  rx2$("rx2Hint").textContent = lv.on && lv.freq < 136e6
    ? "Aircraft messages are short bursts, so the bar jumps only while a plane is sending – watch the “best so far”. Turn the antenna a little, wait a minute, and compare. Reset between tries."
    : "The red box marks where a Meteor-M signal appears (a soft hump about 120 kHz wide). It drifts a little as the satellite passes (Doppler).";
  rx2GainShow();
  rx2BothShow();
  rx2Meter();
  rx2Pics(lv);
  rx2Passes();
  rx2LogRender();
  rx2PanelShow();
}

/* ---------- aiming tone: the pitch rises with the signal (needs the Tone box ticked; only ever plays while a live view is on) ---------- */
const RX2_TONE = { ctx: null, osc: null, gain: null };
function rx2ToneStart() {
  try {
    if (!RX2_TONE.ctx) {
      const AC = window.AudioContext || window.webkitAudioContext; if (!AC) { toast("This browser cannot play the tone", "warn"); return; }
      RX2_TONE.ctx = new AC();
    }
    if (RX2_TONE.ctx.state === "suspended") RX2_TONE.ctx.resume();
    if (RX2_TONE.osc) return;
    const o = RX2_TONE.ctx.createOscillator(), g = RX2_TONE.ctx.createGain();
    o.type = "sine"; o.frequency.value = 200; g.gain.value = 0;
    o.connect(g); g.connect(RX2_TONE.ctx.destination); o.start();
    RX2_TONE.osc = o; RX2_TONE.gain = g;
  } catch (e) { /* the tone is a bonus - never break the screen */ }
}
function rx2ToneStop() {
  try { if (RX2_TONE.osc) { RX2_TONE.osc.stop(); RX2_TONE.osc.disconnect(); RX2_TONE.gain.disconnect(); } } catch (e) { /* already stopped */ }
  RX2_TONE.osc = RX2_TONE.gain = null;
}
function rx2ToneSet(snr) {
  try {
    const on = RX2.tone && RX2.live && RX2.live.on && snr != null;
    if (RX2.tone && !RX2_TONE.osc) rx2ToneStart();
    if (!RX2_TONE.osc) return;
    const t = RX2_TONE.ctx.currentTime;
    // 0 dB -> 250 Hz, 15 dB -> 1450 Hz; silent while there is no reading
    RX2_TONE.osc.frequency.setTargetAtTime(250 + Math.max(0, Math.min(15, snr == null ? 0 : snr)) * 80, t, 0.05);
    RX2_TONE.gain.gain.setTargetAtTime(on ? 0.12 : 0, t, 0.05);
  } catch (e) { /* ignore */ }
}

function rx2Meter() {
  const lv = RX2.live;
  const snr = lv && lv.on ? lv.snr : null;
  if (snr != null && (RX2.best == null || snr > RX2.best)) RX2.best = snr;
  rx2ToneSet(snr);                                   // before the visibility check: the tone was silent on every page
  if (!rx2Visible()) return;                          // but the Satellites one, e.g. while watching the meter on Radio (9 Dec)
  const fill = rx2$("rx2Fill"), txt = rx2$("rx2SnrTxt");
  const pct = snr == null ? 0 : Math.max(0, Math.min(100, snr / 15 * 100));
  fill.style.width = pct + "%";
  fill.className = snr == null ? "" : snr < 1.5 ? "lo" : snr < 4 ? "mid" : "hi";
  const word = snr == null ? (lv && lv.on ? "measuring …" : "no reading – the receiver is idle") : snr < 1.5 ? "no signal" : snr < 3 ? "very faint" : snr < 5 ? "weak" : snr < 8 ? "good" : "strong";
  txt.innerHTML = `<b class="rx2-big">${snr == null ? "–" : snr.toFixed(1)} dB</b> ${word}${RX2.best != null ? ` <span class="muted">· best so far ${RX2.best.toFixed(1)} dB</span>` : ""}`;
  const c = rx2$("rx2Spark"), dpr = window.devicePixelRatio || 1, w = c.clientWidth, h = c.clientHeight;
  if (!w) return;
  if (c.width !== w * dpr) { c.width = w * dpr; c.height = h * dpr; }
  const g = c.getContext("2d"); g.clearRect(0, 0, c.width, c.height);
  const hist = (lv && lv.hist) || []; if (hist.length < 2) return;
  g.strokeStyle = getComputedStyle(document.body).getPropertyValue("--scope-line") || "#6cf"; g.lineWidth = 1.5 * dpr; g.beginPath();
  hist.forEach((v, i) => { const x = i / (hist.length - 1) * c.width, y = c.height - Math.max(0, Math.min(1, v / 15)) * (c.height - 4 * dpr) - 2 * dpr; i ? g.lineTo(x, y) : g.moveTo(x, y); });
  g.stroke();
}

function rx2Pics(lv) {
  const el = rx2$("rx2Pics"), rec = (lv && lv.recent) || (SCH.satrx && SCH.satrx.live && SCH.satrx.live.recent) || [];
  const sig = rec.join("|"); if (el.dataset.sig === sig) return; el.dataset.sig = sig;
  el.innerHTML = rec.length ? rec.map((f) => `<img loading="lazy" src="${imgUrl(f)}" data-f="${esc(f)}" title="${esc(f)}">`).join("")
    : `<span class="muted small">No pictures from this receiver since AndySDR started. Pictures from every receiver are collected in WEATHER IMAGES.</span>`;
  el.querySelectorAll("img").forEach((im) => (im.onclick = () => {
    const v = document.createElement("div"); v.className = "imgview";
    v.innerHTML = `<div class="imgbar"><span>${esc(im.dataset.f)}</span><span class="muted small">click anywhere to close</span></div><img src="${im.src}">`;
    v.onclick = () => v.remove(); document.body.appendChild(v);
  }));
}
function rx2Passes() {
  const rows = ((SCH && SCH.pass_log) || []).filter((x) => x.rx === "rx2").slice(0, 8);
  if (document.activeElement && document.activeElement.classList.contains("pn-in")) return;     // a note is being typed
  bindPassNotes(rx2$("rx2Passes").querySelector("tbody"), rx2Passes);
  rx2$("rx2Passes").querySelector("tbody").innerHTML = rows.length ? rows.map((r) =>
    `<tr><td>${fmtLocal(r.start)}</td><td>${esc(r.name || r.sat)}${passNoteHtml(r)}</td><td>${r.max_el == null ? "–" : Math.round(r.max_el) + "°"}</td><td>${r.gain == null ? "–" : r.gain}</td><td>${r.snr == null ? "–" : r.snr + " dB"}</td><td${r.images > 0 ? ' style="color:var(--ok,#4ddb7a)"' : ""}>${esc(r.result)}</td><td>${framesCell(r)}</td><td>${r.fill == null ? "–" : r.fill + "%"}${r.merged_fill != null ? ` <span class="muted small">→ ${r.merged_fill}%</span>` : ""}</td></tr>`).join("")
    : `<tr><td colspan="8" class="muted">No pass has been recorded on this receiver yet.</td></tr>`;
}
function rx2LogRender() {
  rx2$("rx2Log").innerHTML = RX2.log.length ? RX2.log.map((e) => `<li class="${e.level || ""}"><span class="muted">${new Date(e.t).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })}</span> ${esc(e.text)}</li>`).join("")
    : `<li class="muted">Nothing since the program started.</li>`;
}

/* ---------- live spectrum + waterfall (frames arrive only while the dongle is working) ---------- */
function rx2OnSpec(center, fs, freq, data) {
  RX2.spec = { center, fs, freq, data };
  const ts = performance.now(); if (ts - RX2.lastDraw < 90) return; RX2.lastDraw = ts;
  rx2DrawScope("rx2pSpec", "rx2pWf", RX2P);   // the panel that is always on screen
  if (!rx2Visible()) return;
  rx2DrawScope();
}
function rx2DrawScope(specId, wfId, st) {
  specId = specId || "rx2Spec"; wfId = wfId || "rx2Wf"; st = st || RX2;
  const sp = RX2.spec, c = rx2$(specId), wc = rx2$(wfId); if (!sp || !c || !wc) return;
  if (!c.clientWidth || !c.clientHeight) return;              // not on screen (a hidden tab): nothing to draw
  const dpr = window.devicePixelRatio || 1, W = Math.floor(c.clientWidth * dpr), H = Math.floor(c.clientHeight * dpr), WH = Math.floor(wc.clientHeight * dpr);
  if (!W) return;
  if (c.width !== W || c.height !== H) { c.width = W; c.height = H; }
  if (wc.width !== W || wc.height !== WH) { wc.width = W; wc.height = WH; }
  const { center, fs, freq, data } = sp, n = data.length, span = 300e3, f0 = freq - span / 2, binHz = fs / n, fLo = center - fs / 2;
  const col = new Float32Array(W);
  for (let x = 0; x < W; x++) {
    const ba = (f0 + x / W * span - fLo) / binHz, bb = (f0 + (x + 1) / W * span - fLo) / binHz;
    let m = 0; for (let i = Math.max(0, Math.floor(ba)); i <= Math.min(n - 1, Math.max(Math.floor(ba), Math.floor(bb))); i++) if (data[i] > m) m = data[i];
    col[x] = -130 + m / 255 * 120;
  }
  const sorted = Array.from(col).sort((a, b) => a - b), floor = sorted[Math.floor(W / 2)];
  st.lo = st.lo == null ? floor - 6 : st.lo * 0.9 + (floor - 6) * 0.1;
  const lo = st.lo, hi = lo + 45, g = c.getContext("2d");
  g.fillStyle = "#07090b"; g.fillRect(0, 0, W, H);
  const bw = (RX2.live && RX2.live.bw) || 60e3, xa = (freq - bw - f0) / span * W, xb = (freq + bw - f0) / span * W;
  g.fillStyle = "rgba(255,60,60,0.14)"; g.fillRect(xa, 0, xb - xa, H);
  g.strokeStyle = "rgba(255,80,80,0.8)"; g.lineWidth = dpr; g.strokeRect(xa, 1, xb - xa, H - 2);
  g.fillStyle = "rgba(255,255,255,0.5)"; g.font = `${11 * dpr}px Consolas, monospace`;
  for (let k = -1; k <= 1; k++) { const f = freq + k * 100e3, x = (f - f0) / span * W; g.fillText(fmtMHz(f, 3), Math.min(W - 60 * dpr, Math.max(2, x - 20 * dpr)), H - 4); }
  const y = (v) => H - Math.max(0, Math.min(1, (v - lo) / (hi - lo))) * H;
  g.beginPath(); g.moveTo(0, H); for (let x = 0; x < W; x++) g.lineTo(x, y(col[x])); g.lineTo(W, H); g.closePath();
  g.fillStyle = getComputedStyle(document.body).getPropertyValue("--scope-fill") || "rgba(80,160,255,.3)"; g.fill();
  g.beginPath(); for (let x = 0; x < W; x++) x ? g.lineTo(x, y(col[x])) : g.moveTo(x, y(col[x]));
  g.strokeStyle = getComputedStyle(document.body).getPropertyValue("--scope-line") || "#6cf"; g.lineWidth = 1.2 * dpr; g.stroke();
  const w = wc.getContext("2d"), k = Math.max(1, Math.round(dpr));
  w.drawImage(wc, 0, 0, W, WH - k, 0, k, W, WH - k);
  const row = w.createImageData(W, 1);
  for (let x = 0; x < W; x++) {
    const p = Math.max(0, Math.min(255, Math.round((col[x] - lo) / (hi - lo) * 255))), cc = (typeof palette !== "undefined" && palette[p]) || [p, p, p];
    row.data[x * 4] = cc[0]; row.data[x * 4 + 1] = cc[1]; row.data[x * 4 + 2] = cc[2]; row.data[x * 4 + 3] = 255;
  }
  for (let j = 0; j < k; j++) w.putImageData(row, 0, j);
}

/* ---------- the always-visible second-receiver panel ---------- */
const RX2P = { lo: null };

// Everything the panel shows comes from the same state the Receiver 2 page uses; it is only laid out smaller.
function rx2PanelShow() {
  const r = SCH && SCH.satrx, box = rx2$("rx2Panel");
  if (!box) return;
  if (!r) { box.hidden = true; return; }
  box.hidden = false;
  const live = RX2.live && RX2.live.on ? RX2.live : null;
  const set = (id, t) => { const e = rx2$(id); if (e && e.textContent !== t) e.textContent = t; };
  set("rx2pName", r.using || r.device || "no receiver chosen");
  let state = "Off", cls = "off";
  if (!r.enabled) { state = "Off"; cls = "off"; }
  else if (live && live.preview) { state = "Live view"; cls = "live"; }
  else if (live) { state = "Recording " + (live.name || "a pass"); cls = "rec"; }
  else if (!r.ready) { state = r.error ? "Not ready" : "Starting"; cls = "off"; }
  else { state = "Ready – asleep until the next pass"; cls = "idle"; }
  set("rx2pState", state);
  const chip = rx2$("rx2pDot"); if (chip) chip.className = "rx2p-dot " + cls;
  const nx = (r.next && r.next[0]) || null;
  set("rx2pNextLbl", live ? "LISTENING ON" : "NEXT");   // while it is working, that figure is where it is, not what is next
  set("rx2pNext", live ? (live.freq ? fmtMHz(live.freq, 3) + " MHz" : "")
    : nx ? `${nx.name} · ${fmtClock(nx.aos)} · up to ${Math.round(nx.max_el)}°` : "no pass due");
  set("rx2pSig", live && live.snr != null ? live.snr.toFixed(1) + " dB" : "–");
  set("rx2pGain", (live && live.gain != null ? live.gain : r.gain) != null
    ? Number(live && live.gain != null ? live.gain : r.gain).toFixed(0) + " dB" : "–");
  const el = rx2$("rx2pEl");
  if (el) el.textContent = live && live.el != null ? live.el.toFixed(0) + "°" : "–";
}
function fmtClock(ts) {
  try { return new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }); } catch (e) { return ""; }
}
(function () {
  const b = rx2$("rx2pOpen");
  if (b) b.onclick = () => {
    showTab("satellites");
    const t = document.querySelector('button.tab[data-tab="rx2"]');
    if (t) t.click();
  };
})();

/* ---------- hooks used by app.js ---------- */
function rx2OnLive(d) {
  const was = RX2.live && RX2.live.on;
  RX2.live = d;
  if (!d.on && was) { RX2.lo = null; const c = rx2$("rx2Wf"); if (c) c.getContext("2d").clearRect(0, 0, c.width, c.height); }
  if (d.on && !was) { RX2.ctlKey = ""; }
  if (!rx2Visible()) rx2ToneSet(d.on ? d.snr : null);  // the aiming tone keeps playing on other pages
  if (rx2Visible()) { if (d.on !== was) rx2Render(); else { rx2Meter(); const st = rx2State(); rx2$("rx2Title").textContent = st.title; rx2$("rx2Sub").textContent = st.sub; rx2$("rx2LiveNote").textContent = d.on ? `${fmtMHz(d.freq, 4)} MHz · gain ${d.gain != null ? Number(d.gain).toFixed(1) : "–"} dB` : ""; } }
  rxStripRender();
  rx2PanelShow();
  if (!d.on && was) { const c = rx2$("rx2pWf"); if (c) { RX2P.lo = null; c.getContext("2d").clearRect(0, 0, c.width, c.height); } }
}
function rx2OnEvent(d) {
  if (d && (d.rx2 || /^Second receiver/.test(d.text || ""))) { RX2.log.unshift({ t: Date.now(), text: d.text, level: d.level }); RX2.log.length = Math.min(RX2.log.length, 12); if (rx2Visible()) rx2LogRender(); }
}
function rx2OnSchedule() { RX2.ctlKey = ""; rxStripRender(); rx2PanelShow(); rx2Render(); }
rx2$("rx2AllPics").onclick = () => showTab("img");
setInterval(() => { try { rxStripRender(); rx2PanelShow(); if (rx2Visible()) { RX2.ctlKey = RX2.ctlKey; rx2Render(); } } catch (e) { /* the screen must never break the app */ } }, 1000);

/* ---------- find the best gain for the second receiver ---------- */
function rx2GcalEvent(d) {
  const run = !!d.running, R = (id) => rx2$(id);
  if (!R("rx2GcalRun")) return;
  R("rx2GcalRun").hidden = run; R("rx2GcalStop").hidden = !run;
  R("rx2GcalProgress").hidden = !run;
  if (run) {
    R("rx2GcalBarFill").style.width = (d.steps ? Math.round(100 * d.step / d.steps) : 0) + "%";
    R("rx2GcalStep").textContent = `Trying ${d.gain != null ? d.gain.toFixed(1) : "?"} dB \u2013 step ${d.step} of ${d.steps}`;
    R("rx2GcalResult").hidden = true;
    return;
  }
  if (!d.done) { if (d.why) toast("Gain test " + d.why); return; }
  R("rx2GcalResult").hidden = false;
  R("rx2GcalResult").innerHTML = `<div class="gcal-res"><b>${d.gain.toFixed(1)} dB</b> for the Meteor band` +
    `<div class="small">${esc(d.why || "")}</div>` +
    `<div class="small muted">Was ${Number(d.was).toFixed(1)} dB \u00b7 <a href="#" id="rx2GcalUndo">put it back</a></div></div>`;
  const u = rx2$("rx2GcalUndo");
  if (u) u.onclick = (e) => { e.preventDefault(); send({ cmd: "satrx_gain", gain: d.was }); toast("Gain put back to " + Number(d.was).toFixed(0) + " dB"); };
}
(function () {
  const r = rx2$("rx2GcalRun"), st = rx2$("rx2GcalStop");
  if (r) r.onclick = () => send({ cmd: "satrx_gain_cal" });
  if (st) st.onclick = () => send({ cmd: "satrx_gain_cal", stop: true });
})();
