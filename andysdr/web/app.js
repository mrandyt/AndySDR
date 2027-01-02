/* AndySDR front panel – works locally (desktop window) and remotely (any browser). */
"use strict";
const $ = (id) => document.getElementById(id);
/* LCD text lines: when the text is wider than the line it slides to and fro so all of it can be read */
const ONAIR = { until: 0, t: null };     // "now on air" talkgroup / caller on the display (see onAir)
function lcdText(el, text) {
  if (!el) return;
  if (el._txt === text) return;
  const sp = el.firstElementChild, was = el._txt || "";
  // the same line with other figures in it ("81 AIRCRAFT" -> "82 AIRCRAFT"): change the figures and let it go on sliding.  Starting
  // again from the left every second made the line jerk to and fro (2 Jan 2027)
  if (sp && was && Math.abs(was.length - text.length) <= 2 && was.replace(/[\d.,]+/g, "#") === text.replace(/[\d.,]+/g, "#")) {
    el._txt = text; sp.textContent = text;
    const over = Math.ceil(sp.offsetWidth - el.clientWidth), on = el.classList.contains("scrolling");
    if (on !== over > 2) lcdFit(el);
    else if (on) { if (Math.abs(over - parseFloat(sp.style.getPropertyValue("--sh") || "0")) > 6) sp.style.setProperty("--sh", over + "px"); el.title = text; }
    return;
  }
  el._txt = text;
  el.classList.remove("scrolling");
  el.textContent = "";
  const s = document.createElement("span");
  s.textContent = text;
  el.appendChild(s);
  lcdFit(el);
}
function lcdFit(el) {
  const s = el.firstElementChild;
  if (!s) return;
  s.style.animation = "none";
  const over = Math.ceil(s.offsetWidth - el.clientWidth);
  el.classList.toggle("scrolling", over > 2);
  if (over > 2) {
    s.style.setProperty("--sh", over + "px");
    s.style.animation = "";
    s.style.animationDuration = Math.max(5, over / 25 + 4) + "s";
  }
  el.title = over > 2 ? el._txt : "";
}
window.addEventListener("resize", () => document.querySelectorAll("#lcdTag, #lcdDecode").forEach(lcdFit));
const fmtMHz = (hz, d = 5) => (hz / 1e6).toFixed(d);

const MODES = ["NFM", "FM", "AM", "WFM", "USB", "LSB", "CW", "DIG", "DIG25"];
const STDC_BWS = [[5000, "5 kHz – narrow"], [10000, "10 kHz"], [25000, "25 kHz"], [50000, "50 kHz – wide"]];   // L-band receiver: extra channel filter in front of the STD-C decoder
const MODE_BW = { NFM: 6000, FM: 8500, WFM: 100000, AM: 4500, USB: 1500, LSB: 1500, CW: 250, DIG: 6250, DIG25: 12500 };
const STEPS = [100, 500, 1000, 5000, 6250, 8330, 10000, 12500, 25000, 50000, 100000];
const THEME_TEXT = {      // one layout (sliders, drop-downs, compact) - the themes only change colours (Andy, 11 Dec 2026)
  andysdr: ["1000 CHANNEL · PROGRAMMABLE", "SDR SCANNER"],
  graphite: ["1000 CHANNEL · PROGRAMMABLE", "SDR SCANNER"],
  crimson: ["1000 CHANNEL · PROGRAMMABLE", "SDR SCANNER"],
  midnight: ["1000 CHANNEL · PROGRAMMABLE", "SDR SCANNER"],
  arctic: ["1000 CHANNEL · PROGRAMMABLE", "SDR SCANNER"],
  mist: ["1000 CHANNEL · PROGRAMMABLE", "SDR SCANNER"],
  softlight: ["1000 CHANNEL · PROGRAMMABLE", "SDR SCANNER"],
};
const THEME_GONE = { modernlight: "arctic", bluelight: "arctic" };   // retired light themes go to a light one, the rest to AndySDR
const UK_PRESETS = [
  ["Airband", 118, 137, 8330, "AM"], ["2m Amateur", 144, 146, 12500, "NFM"],
  ["70cm Amateur", 430, 440, 12500, "NFM"], ["PMR446", 446.0, 446.2, 6250, "NFM"],
  ["Marine VHF", 156, 162.025, 25000, "NFM"], ["CB 27/81", 27.60125, 27.99125, 10000, "NFM"],
  ["VHF business", 163, 174, 12500, "NFM"], ["UHF business", 453, 470, 12500, "NFM"],
  ["FM broadcast", 87.5, 108, 100000, "WFM"], ["Weather sats", 137, 138, 25000, "DIG25"],
  ["Pagers", 153, 154, 12500, "DIG"],
];

// the phone app keeps the password token between launches (it is the user's own phone); a browser forgets it when the tab closes
const tokStore = (() => { try { return /AndySDRRemote/.test(navigator.userAgent) ? localStorage : sessionStorage; } catch (e) { return sessionStorage; } })();
let ws = null, token = tokStore.getItem("andysdr_token") || "", isLocal = true;
let S = {};           // radio state
let BWS = {};         // selectable bandwidths per mode (from the server)
let MEM = null;       // memory banks
let DEV = {};         // device info
let curBank = 0;
let memPage = 0, memLastBank = -1, memLastPlay = "";
let memPer = 20;           // stations per page of the Memory list (0 = all)
try { const v = localStorage.getItem("andysdr_mempp"); if (v !== null && [0, 10, 15, 20, 30, 50].includes(+v)) memPer = +v; } catch (e) {}
let entry = "";       // keypad entry
let bankMode = false;
let decoders = [];
let spec = null;      // last spectrum frame
let SCH = null;       // scheduler status

/* ======================================================= connection */
let wsLastMsg = performance.now();                    // when the last message arrived, to spot a dead ("zombie") socket
function reconnectNow() {                              // drop a dead socket and open a fresh one straight away
  try { if (ws) { ws.onclose = null; ws.close(); } } catch (e) { /* already gone */ }
  ws = null; setConn(false); connect();
}
function connect() {
  if (ws && (ws.readyState === 0 || ws.readyState === 1)) return;   // already connecting or open: never open a second
  const proto = location.protocol === "https:" ? "wss" : "ws";
  ws = new WebSocket(`${proto}://${location.host}/ws`);
  ws.binaryType = "arraybuffer";
  ws.onopen = () => {
    setConn(true);
    if (window.RXID && window.RXID !== "lband") send({ cmd: "rx_view", id: window.RXID });   // the server forgets the view on reconnect
    if (window.RXID === "discone") send({ cmd: "rx3_set", audio: true });                     // ... and the discone's sound
    send({ cmd: "receivers" });
    // after a dropped link (server restart, update, Wi-Fi blip) the server has forgotten this screen wants sound
    if (typeof player !== "undefined" && player.live() && $("myAudio").checked) send({ cmd: "audio", on: true });
  };
  ws.onclose = () => { setConn(false); setTimeout(connect, 2000); };
  ws.onmessage = (ev) => {
    wsLastMsg = performance.now();
    if (typeof ev.data === "string") { onJSON(JSON.parse(ev.data)); return; }
    const dv = new DataView(ev.data);
    const t = dv.getUint8(0);
    // a frame for a receiver this screen has just switched away from is dropped: one already on its way repainted
    // the RSP2's L-band trace under the dipole's readout after the switch
    const lbv = (window.RXID || "lband") === "lband";
    if (t === 1) { if (lbv) onSpectrum(dv.getFloat64(1, true), dv.getFloat64(9, true), dv.getFloat64(17, true), new Uint8Array(ev.data, 25)); }
    else if (t === 2) player.push(new Int16Array(ev.data.slice(1)));
    else if (t === 3 && typeof rx2OnSpec === "function") rx2OnSpec(dv.getFloat64(1, true), dv.getFloat64(9, true), dv.getFloat64(17, true), new Uint8Array(ev.data, 25));
    else if (t === 4 && window.rx3Spectrum) rx3Spectrum(dv.getFloat64(1, true), dv.getFloat64(9, true), dv.getFloat64(17, true), new Uint8Array(ev.data, 25));
    else if (t === 5 && window.rx3Audio) rx3Audio(ev.data.slice(1));
    else if (t === 6) {                             // remaster: the receiver this screen is viewing, one format
      const i = dv.getUint8(1), a = [dv.getFloat64(2, true), dv.getFloat64(10, true), dv.getFloat64(18, true)];
      if (!lbv && i === ({ meteor: 1, discone: 2, stdc: 3, adsb: 4 })[window.RXID]) onSpectrum(...a, new Uint8Array(ev.data, 26));
      if (i === 1 && typeof rx2OnSpec === "function") rx2OnSpec(...a, new Uint8Array(ev.data, 26));
      else if (i === 2 && window.rx3Spectrum) rx3Spectrum(...a, new Uint8Array(ev.data, 26));
    } else if (t === 7) player.push(new Int16Array(ev.data.slice(2)));
    else if (t === 8) {                             // the receiver in view with its fine waterfall row: normal row, then the fine one
      const i = dv.getUint8(1), a = [dv.getFloat64(2, true), dv.getFloat64(10, true), dv.getFloat64(18, true)], n = dv.getUint32(26, true);
      const row = new Uint8Array(ev.data, 30, n);
      if (i === ({ lband: 0, meteor: 1, discone: 2, stdc: 3, adsb: 4 })[window.RXID || "lband"]) onSpectrum(...a, row, new Uint8Array(ev.data, 30 + n));
      if (i === 1 && typeof rx2OnSpec === "function") rx2OnSpec(...a, row);
      else if (i === 2 && window.rx3Spectrum) rx3Spectrum(...a, row);
    }
  };
}
function mhzToHz(v) {                                 // typed frequency -> Hz. 118144 (no dot) is read as kHz = 118.144 MHz
  if (v > 1e6) return Math.round(v);                  // already Hz
  if (v > 6000) return Math.round(v * 1e3);           // kHz (no receiver here goes above 6 GHz)
  return Math.round(v * 1e6);
}
function send(o) {
  let id = window.RXID || "lband";
  if (o && !o.main && id === "lband" && S.hf_only) {       // the RSP2 is HF only (12 Dec): above 30 MHz the discone takes over
    const up = (o.cmd === "tune" && o.freq > 30e6) || (o.cmd === "search" && o.start >= 24e6 && o.stop > 30e6);
    if (up) {
      setRxView("discone"); id = "discone";
      toast("Above 30 MHz – using the discone (the RSP2 is HF only)", "info");
    }
  }
  // L-band is running on the RSP2: airband, VHF and UHF go to the discone, so L-band carries on (Andy, 28 Dec: an aircraft
  // text button took the RSP2 to 131.725 MHz and L-band was gone for 40 minutes - "I thought it would do that for me?")
  if (o && !o.main && id === "lband" && lbandBusy()) {
    const vhf = (f) => +f > 30e6 && +f < 1.4e9, c = o.cmd === "recall" && typeof MEM !== "undefined" && MEM ? ((MEM.banks[o.bank] || {}).channels || {})[o.ch] : null;
    if ((o.cmd === "tune" && vhf(o.freq)) || (o.cmd === "search" && +o.start >= 24e6 && vhf(o.stop)) || (o.cmd === "decoder" && o.id !== "adsb" && DEC_DISCONE_WHEN_HF.includes(o.id)) || (c && vhf(c.freq))) {
      setRxView("discone"); id = "discone";
      toast("Using the discone, so L-band carries on on the RSP2", "info");
    }
  }
  // each band to the receiver with the antenna for it (14 Dec: the discone tuned to 1537.1 MHz showed only noise and it
  // looked as if L-band was lost - "I thought it would switch over automatically")
  if (o && !o.main && o.cmd === "tune" && id !== "lband" && id !== "stdc" && +o.freq > 0) {
    const hasL = (window.RXS || []).some((r) => r.id === "stdc");
    if (hasL && o.freq >= 1525e6 && o.freq <= 1660e6) {
      setRxView("stdc");
      toast("L-band – showing Receiver 4 (the L-band patch); the discone cannot hear Inmarsat", "info");
      return;                                                // Receiver 4 stays on its STD-C channel
    }
    if (o.freq < 30e6) {
      setRxView("lband"); id = "lband";
      toast("Below 30 MHz – using the RSP2 and its HF loop", "info");
    }
  }
  if (freqLocked && o && (o.cmd === "tune" || o.cmd === "step")) { toast("Frequency locked — tap 🔓 LOCK to unlock", "info"); return; }
  if (o && !o.main) {                                        // each decoder starts on the receiver whose antenna suits it
    if (o.cmd === "adsb_start") o = { cmd: "decoder", id: "adsb" };
    else if (o.cmd === "adsb_stop" && viewDecoder("discone") === "adsb") o = { cmd: "rx_cmd", id: "discone", action: "decoder", value: "" };
    if (o.cmd === "decoder") {
      let to = DEC_RX[o.id] || id;
      if (S.hf_only && DEC_DISCONE_WHEN_HF.includes(o.id)) to = "discone";
      if (to === "discone" && id !== "discone" && o.id) { setRxView("discone"); toast("Decoding on the discone (the RSP2 is kept for HF)", "info"); }
      if (to !== "lband") o = { cmd: "rx_cmd", id: to, action: "decoder", value: o.id || "", sub: o.sub || "auto" };
    }
  }
  if (id !== "lband" && o && !o.main && o.cmd === "search") {  // SRCH while viewing another receiver used to start the search on
    if (id !== "discone") { toast("Search runs on the RSP2 or the discone – switch RX to one of those", "info"); return; }   // the RSP2 (12 Dec)
    if (window.RX3S && RX3S.manual) send({ cmd: "rx3_manual", on: false });   // hand-tuning would keep the search from running
    o = { cmd: "rx3_cfg", job: "scan", scan_lo: o.start, scan_hi: o.stop, scan_step: o.step || 12500,
          scan_mode: ["NFM", "FM", "AM", "WFM"].includes(o.mode) ? o.mode : "NFM" };
    toast(`Discone searching ${(o.scan_lo / 1e6).toFixed(3)}–${(o.scan_hi / 1e6).toFixed(3)} MHz – ADS-B paused until you stop it`, "info");
  }
  if (o && !o.main && id !== "lband") {                      // ---- the receiver you view, not the RSP2 (audit, 12 Dec) ----
    const nm = (RX_NAMES[id] || "this receiver").split(" ")[0];
    if (o.cmd === "store") {                                  // PGM / Store: the frequency you are listening to
      const l = disconeLive();
      if (!l || !l.f || !(window.RX3S && RX3S.manual)) { toast(`Tune the ${nm} to a frequency first, then store it`, "info"); return; }
      o = Object.assign({}, o, { freq: l.f, mode: String(l.m || "NFM").toUpperCase(), decoder: (window.RX3S && RX3S.decoder) || "" });
    } else if (o.cmd === "record") {
      if (id !== "discone") { toast(`REC is not available on the ${nm}`, "info"); return; }
      o = { cmd: "rx_cmd", id, action: "record", value: !(window.RX3S && RX3S.recording) };
    } else if (o.cmd === "stepsize") {                        // STEP: this receiver's own step
      RX_STEP[id] = +o.hz || 12500;
      try { localStorage.setItem("andysdr_rxstep", JSON.stringify(RX_STEP)); } catch (e) { /* */ }
      renderLCD(); return;
    } else if (o.cmd === "scan") {
      if (id !== "discone") { toast("Memory SCAN runs on the RSP2 or the discone – switch RX to one of those", "info"); return; }
      if (window.RX3S && RX3S.scan_src === "memory" && (RX3S.job === "scan" || RX3S.mode === "scan") && !RX3S.manual) {   // SCAN again: stop; after a HOLD it carries on instead (20 Dec)
        if (RX3S.manual) send({ cmd: "rx3_manual", on: false });
        o = { cmd: "rx3_cfg", job: "back" };
        toast("Memory scan stopped – the discone is back on its usual job", "info");
      } else {
        if (window.RX3S && RX3S.manual) send({ cmd: "rx3_manual", on: false });
        o = { cmd: "rx3_cfg", job: "scan", scan_src: "memory" };
        toast("Discone scanning your memory channels (above 30 MHz) – ADS-B paused until you press SCAN again", "info");
      }
    } else if (o.cmd === "bandwidth" && (id === "discone" || id === "stdc")) {   // BW filter on the discone too (13 Dec: RSP2 only); the L-band receiver has its own channel filter (19 Dec)
      o = { cmd: "rx_cmd", id, action: "bandwidth", value: o.auto ? 0 : (+o.bw || 0) };
    } else if (["bandwidth", "notch", "agc", "priority", "lockout_temp"].includes(o.cmd)) {
      toast(`${({ bandwidth: "The bandwidth filter", notch: "The notch filter", agc: "AGC", priority: "PRI", lockout_temp: "Temporary lockout" })[o.cmd]} is on the RSP2 only – not on the ${nm}`, "info"); return;
    }
  }
  if (o && !o.main && o.cmd === "recall" && typeof MEM !== "undefined" && MEM) {   // a memory channel plays on the receiver that suits it
    const c = ((MEM.banks[o.bank] || {}).channels || {})[o.ch];
    if (c && c.freq && (id === "discone" || (id === "lband" && S.hf_only && c.freq > 30e6))) {
      if (id !== "discone") { setRxView("discone"); id = "discone"; toast("Above 30 MHz – using the discone (the RSP2 is HF only)", "info"); }
      send({ cmd: "tune", freq: c.freq, mode: c.mode || "NFM" });
      if (c.decoder) setTimeout(() => send({ cmd: "decoder", id: c.decoder }), 600);
      return;
    }
  }
  if (id === "discone" && o && !o.main && (o.cmd === "skip" || o.cmd === "lockout")) {
    o = { cmd: "rx_cmd", id, action: o.cmd };              // SKIP / L/O act on the discone's search, not the RSP2's (12 Dec)
  }
  if (id === "discone" && o && !o.main && o.cmd === "manual" && window.RX3S && RX3S.job === "scan") {
    if (RX3S.manual && RX3S.auto_hold) {                       // the search stopped by itself to decode: HOLD keeps it here
      o = { cmd: "rx_cmd", id, action: "tune", freq: +RX3S.m_freq, mode: RX3S.m_mode };
      toast(`HOLD on ${(RX3S.m_freq / 1e6).toFixed(4)} MHz – SRCH to carry on searching, MAN again to stop the search`, "info");
    } else if (!RX3S.manual) {
      // HOLD (13 Dec): while the discone searches, MAN holds it on the frequency it is on - the decoders start there and
      // you hear it decoded. SRCH carries the search on; MAN again ends the search (back to ADS-B).
      const f = +RX3S.scan_freq || +RX3S.m_freq;
      if (!f) return;
      o = { cmd: "rx_cmd", id, action: "tune", freq: f, mode: ["NFM", "FM", "AM", "WFM"].includes(RX3S.scan_mode_now || RX3S.scan_mode) ? (RX3S.scan_mode_now || RX3S.scan_mode) : "NFM" };
      toast(`HOLD on ${(f / 1e6).toFixed(4)} MHz – SRCH to carry on searching, MAN again to stop the search`, "info");
    } else {
      send({ cmd: "rx3_manual", on: false });
      o = { cmd: "rx3_cfg", job: "back" };                    // end the search: back to the job it had before (ADS-B, meteor showers …)
      toast("Search stopped – the discone is back on its usual job", "info");
    }
  }
  if (id !== "lband" && o && !o.main && o.cmd === "mode") {             // the MODE buttons act on the receiver being viewed too - they used
    const f = vfoFreq();                                      // to change the RSP2's mode while you looked at the discone (WFM stuck on airband)
    if (!(f > 0)) { toast("This receiver isn't tuned to anything to change the mode of", "info"); return; }
    const rv = rxView(), job = rv && ["ADSB", "VDL2", "SCAN", "AIS"].includes((rv.mode || "").toUpperCase());
    if (job) {
      // a MODE button while the discone runs ADS-B / VDL2 / scan used to switch it to manual WFM on 1090 MHz,
      // silently stopping the ADS-B decoder (8 Dec). Tune a frequency first to listen.
      toast(`The discone is running ${rv.mode.toUpperCase()} – type or click a frequency to listen on, then choose the mode`, "info");
      return;
    }
    o = { cmd: "rx_cmd", id, action: "tune", freq: f, mode: o.mode };
  }
  if (id !== "lband" && o && !o.main && RX_ACTIONS[o.cmd]) {            // the VFO, gain and squelch act on the receiver being viewed
    const r = { cmd: "rx_cmd", id, action: RX_ACTIONS[o.cmd] };
    if (o.cmd === "tune") {
      r.freq = o.freq; if (o.mode) r.mode = o.mode;
      if (id === "discone" && window.RX3S) { RX3S.manual = true; RX3S.m_freq = o.freq; if (o.mode) RX3S.m_mode = o.mode; setTimeout(renderLCD, 0); }
    } else r.value = o.value;
    o = r;
  }
  if (ws && ws.readyState === 1) { vfoNote(o); ws.send(JSON.stringify(o)); }
}
const RX_ACTIONS = { tune: "tune", gain: "gain", squelch: "squelch" };
// which receiver a decoder belongs on, whatever you are viewing; every other decoder starts on the receiver you are viewing
const DEC_RX = { adsb: "discone", vdl2: "discone", hfdl: "lband", aero: "lband", goes: "lband", metop: "lband", lrpt: "lband", meshsdr: "discone", ism: "lband", tetra: "discone", tetrapol: "discone" };
// with the RSP2 kept for HF (Andy, 12-13 Dec) every VHF / UHF decoder runs on the discone, whichever receiver you are viewing;
// the HF ones (WEFAX, FT8, WSPR, RTTY, MORSE, SSTV) stay on the RSP2 and its loop
const lbandBusy = () => S.decoder === "aero" && !S.hf_only && (window.RXS || []).some((r) => r.id === "discone" && r.running);
const DEC_DISCONE_WHEN_HF = ["dsd", "tetra", "tetrapol", "pager", "data", "acars", "sonde", "adsb", "vdl2"];
function viewDecoder(id) {                            // the decoder running on a receiver ("" = none)
  id = id || window.RXID || "lband";
  if (id === "lband") return S.decoder || "";
  const r = (window.RXS || []).find((x) => x.id === id);
  return r ? (r.decoder || "") : "";
}
const RX_NAMES = { lband: "RSP2 \u00b7 HF loop", meteor: "Dipole \u00b7 137 MHz", discone: "Discone", stdc: "L-band \u00b7 STD-C", adsb: "ADS-B \u00b7 1090 MHz" };
function syncMainRxName() {              // 20 Dec: the HF test runs on the V4L (serial HFV4L) as Receiver 1, so the lights and list must not call it the RSP2
  // 28 Dec: with the L-band patch on the RSP2 the list still said "RSP2 · HF loop", so "L-band · STD-C" (the old dongle) looked like the one to pick
  const lb = typeof S !== "undefined" && S && S.freq >= 1.4e9;
  RX_NAMES.lband = (/HFV4L/i.test((typeof DEV !== "undefined" && DEV && DEV.label) || "") ? "V4L" : "RSP2") + (lb ? " \u00b7 L-band" : " \u00b7 HF loop");
}
/* Receivers 4 (L-band dongle) and 5 (ADS-B dongle) are only in the server's list while they are switched on. The screen
   remembers the one you last looked at, so after the L-band dongle was switched off (its patch moved to the RSP2) every
   start opened on it: "idle - no spectrum to show yet", with the RSP2 receiving behind it (Andy, 28 Dec). */
const RX_OPTIONAL = { stdc: "The L-band dongle", adsb: "The ADS-B dongle" }, RX_GONE_MS = 4000;
const rxListed = (id) => !RX_OPTIONAL[id] || (window.RXS || []).some((r) => r.id === id);
function rxViewCheck() {
  const id = window.RXID || "lband";
  if (rxListed(id) || performance.now() - (setRxView.at || -1e9) < RX_GONE_MS) return;     // just picked: it may still be starting
  setRxView("lband");
  toast(`${RX_OPTIONAL[id]} is switched off \u2013 showing the ${RX_NAMES.lband.split(" ")[0]}`, "info");
}
try { window.RXID = localStorage.getItem("andysdr.rxview") || "lband"; } catch (e) { window.RXID = "lband"; }
if (!RX_NAMES[window.RXID]) window.RXID = "lband";
function rxView() { return (window.RXS || []).find((r) => r.id === (window.RXID || "lband")); }
let freqLocked = false;
try { freqLocked = localStorage.getItem("andysdr_freqlock") === "1"; } catch (e) { /* private window */ }
function setFreqLock(on) {                            // dial lock: stop the frequency being moved by accident (scroll, click, keypad, step)
  freqLocked = !!on;
  try { localStorage.setItem("andysdr_freqlock", freqLocked ? "1" : "0"); } catch (e) { /* */ }
  const btn = $("qFlock"); if (btn) { btn.classList.toggle("on", freqLocked); btn.textContent = freqLocked ? "🔒 LOCKED" : "🔓 LOCK"; }
  if (typeof renderVfo === "function") renderVfo();
}
/* Step size of the receiver you view. The RSP2 keeps its own (S.step); the others had none and borrowed it - 100 Hz
   from an HF session made the discone crawl across a 12.5 kHz channel plan (12 Dec). */
const RX_STEP = {};
try { Object.assign(RX_STEP, JSON.parse(localStorage.getItem("andysdr_rxstep") || "{}")); } catch (e) { /* */ }
// 8.33 kHz airband channels are 25000/3 Hz apart; stored as 8330, which drifted off the channels (13 Dec)
function exactStep(st) { st = +st || 12500; return st >= 8300 && st <= 8340 ? 25000 / 3 : st; }
function viewStep() {
  const id = window.RXID || "lband";
  if (id === "lband") return S.step || 12500;
  if (RX_STEP[id]) return RX_STEP[id];
  const f = vfoFreq(), m = vfoMode();
  if (m === "WFM") return 100000;
  if (f >= 108e6 && f < 137e6) return 25000;             // airband
  if (m === "USB" || m === "LSB" || m === "CW") return 100;
  return 12500;
}
function wheelTune(dir) {                             // scroll tunes the receiver you are viewing, not always the main radio
  if (freqLocked) { toast("Frequency locked — tap 🔓 LOCK to unlock", "info"); return; }
  const id = window.RXID || "lband";
  if (id === "lband") { send({ cmd: "step", dir }); return; }
  if (id === "adsb") { toast("The ADS-B dongle is fixed on 1090 MHz", "info"); return; }
  const f0 = vfoFreq(); if (!(f0 > 0)) return;
  const step = exactStep(viewStep());
  send({ cmd: "tune", freq: Math.round(Math.round((f0 + dir * step) / step) * step) });   // on the channel grid; routed to the viewed receiver
}
function disconeLive() {                              // the discone's own status (pushed at once) - the receivers list is polled every 3 s,
  const d = window.RX3S;                                // so tuning it looked laggy: the VFO caught up seconds later (12 Dec)
  if (window.RXID !== "discone" || !d) return null;
  if (d.manual) return { f: d.m_freq, m: d.m_mode };
  if (d.mode === "scan") return { f: d.scan_freq, m: d.scan_mode };
  return null;
}
/* The tuning line and readout move the moment you do, instead of waiting for the radio to answer with its next screen
   update (Andy, 23 Dec: "the vfo movement ... it's more smooth" in SDR++). What you asked for is shown until 1.5 s after
   your last move, then the radio's own figure takes over again (so a refused tune corrects itself). */
const VFO_HOLD_MS = 1500;
let vfoWant = null, vfoRaf = 0, vfoDrawn = null, vfoDrawnT = 0;
function vfoAsk(f, rx) {
  rx = rx || window.RXID || "lband";
  f = +f;
  if (!(f > 0) || freqLocked || rx === "adsb") return;           // locked, or a receiver that cannot be tuned
  vfoWant = { f, rx, t: performance.now() };
  if (!vfoRaf) vfoRaf = requestAnimationFrame(() => { vfoRaf = 0; renderLCD(); renderVfo(); queueDraw(); });
}
function vfoPend(real) {                                       // the frequency to show: yours while the radio catches up
  if (!vfoWant) return real;
  if (vfoWant.rx !== (window.RXID || "lband") || performance.now() - vfoWant.t > VFO_HOLD_MS) { vfoWant = null; return real; }
  return vfoWant.f;
}
function vfoGlide(f, span) {                                   // where to draw the line: it slides to a new spot, not hops
  const now = performance.now(), dt = Math.min(100, now - vfoDrawnT);
  vfoDrawnT = now;
  if (!vfoWant || vfoDrawn === null || Math.abs(f - vfoDrawn) > span / 4) vfoDrawn = f;   // scanning or a big jump: go straight there
  else vfoDrawn += (f - vfoDrawn) * (1 - Math.exp(-dt / 30));
  if (Math.abs(f - vfoDrawn) < span / 2000) vfoDrawn = f;
  return vfoDrawn;
}
function vfoNote(o) {                                          // called for everything sent to the radio
  if (!o) return;
  if (o.cmd === "gain" || (o.cmd === "rx_cmd" && o.action === "gain")) peakD = null;     // levels at another gain do not compare
  if (o.cmd === "tune") vfoAsk(o.freq, o.main ? "lband" : null);
  else if (o.cmd === "rx_cmd" && o.action === "tune") vfoAsk(o.freq, o.id);
  else if (o.cmd === "step" && !["scan", "search", "hold"].includes(S.scan)) {          // the RSP2 steps from its own figure
    const raw = +S.step || 12500, st = exactStep(raw), f0 = vfoPend(S.freq || 0), d = o.dir > 0 ? 1 : -1;
    if (f0 > 0) vfoAsk(st !== raw ? Math.round((f0 + d * st) / st) * st : f0 + d * raw, "lband");
  } else if (/^(scan|search|recall|manual|skip|rx3_manual|rx3_cfg)$/.test(o.cmd)) vfoWant = null;   // the radio picks the frequency now
}
function vfoFreq() { const l = disconeLive(); if (l && l.f) return vfoPend(l.f); const r = rxView(); return vfoPend((window.RXID || "lband") !== "lband" && r ? (r.freq || 0) : (S.freq || 0)); }
function vfoMode() { const l = disconeLive(); if (l && l.m) return String(l.m).toUpperCase(); const r = rxView(); return (window.RXID || "lband") !== "lband" && r ? (r.mode || "").toUpperCase() : (S.mode || ""); }
function setRxView(id) {
  window.RXID = id; setRxView.at = performance.now();
  try { decApplyFilter(); } catch (e) { /* the log filter is not ready yet */ }
  try { localStorage.setItem("andysdr.rxview", id); } catch (e) { /* private mode */ }
  smooth = null; wfReset();   // start the trace and waterfall fresh for the new receiver
  ONAIR.until = 0; { const cb = $("lcdCaller"); if (cb && callerCard.rx && callerCard.rx !== id) { cb.hidden = true; cb.classList.remove("live"); } }   // another receiver's caller does not follow you to this view (21 Dec)
  // ...and forget the last receiver's picture: an idle receiver sends no spectrum, so the RSP2's L-band trace and its
  // "VFO 1537.10165" label stayed on screen under the dipole's 137.900 readout (9 Dec). Its bottom line goes too.
  spec = null; lcdText($("lcdDecode"), ""); scopeIdle(); clearTimeout(setRxView.t); setRxView.t = setTimeout(scopeIdle, 1500);
  send({ cmd: "rx_view", id: id === "lband" ? null : id });   // L-band keeps the full classic stream
  if (id === "discone") send({ cmd: "rx3_set", audio: true });
  renderTopRx(); if (typeof renderLCD === "function") renderLCD(); if (typeof renderBw === "function") renderBw(); try { renderRx4Centre(); } catch (e) { /* page not ready */ }
  send({ cmd: "receivers" }); rxGainKnob();
}
function rxGainKnob() {                             // the gain knob's range and value follow the viewed receiver
  // set(..., false): only SHOW the receiver's gain. set(..., true) sent it back to the receiver, whose reply re-ran this -
  // a loop sending the gain ~12 times a second, and every send made the discone retune and drop samples: frozen waterfall.
  const k = typeof knobs !== "undefined" && knobs.gain; if (!k) return;
  const r = rxView(), lb = (window.RXID || "lband") === "lband";
  // while you are turning it (and for 2 s after) the receiver's last reported gain is out of date: showing it snapped
  // the knob back (to 40 on the discone) between your clicks, so every click started again from the old value
  if (k.dragging || performance.now() - (k.userT || -1e9) < 2000) return;
  if (lb || !r) { if (DEV && DEV.gain_max != null) { k.min = DEV.gain_min; k.max = gainMax(); } if (S.gain != null) k.set(S.gain, false); }
  else { if (r.gain_max != null) { k.min = r.gain_min; k.max = r.gain_max; } if (r.gain != null) k.set(r.gain, false); }
  k.render();
}
const RX3_JOB_NAME = { ais: "AIS", adsb: "ADS-B", scan: "Search", manual: "Manual", vdl2: "VDL2", sonde: "Sondes", meteor: "Meteor pass", showers: "Meteors" };
function rxLabel(id) {                                  // the discone's name follows what it is doing (it said "ADS-B" while searching)
  if (id === "discone" && window.RX3S && RX3S.enabled !== false && RX3S.running === false && RX3S.error) return "Discone \u00b7 not running";   // it said "ADS-B" (29 Dec)
  if (id === "discone" && window.RX3S && RX3S.mode) return "Discone \u00b7 " + (RX3_JOB_NAME[RX3S.mode] || String(RX3S.mode).toUpperCase());
  return RX_NAMES[id];
}
// Receiver lights: green = running well, solid orange = fine but waiting (a pass, or still locking on), flashing red = a fault.
// "Not locked" only becomes a fault after RX_FAULT_MS; the L-band receiver in an AERO test mode is never a fault for that.
const RX_FAULT_MS = 10 * 60 * 1000, RX_UNLOCKED_SINCE = {};
function rxLightClass(r) {
  if (r.error) return "red blink on";                                       // the device is missing, no samples, the decoder stopped
  if (!r.running) return r.id === "meteor" && /waiting/.test(r.doing || "") ? "orange on" : "";   // the dipole between passes is fine
  const aeroTest = r.id === "stdc" && window.RX4S && window.RX4S.mode && window.RX4S.mode !== "stdc";
  if (r.locked === false && r.id !== "meteor") {
    const now = Date.now(), t = RX_UNLOCKED_SINCE[r.id] || (RX_UNLOCKED_SINCE[r.id] = now);
    return !aeroTest && now - t > RX_FAULT_MS ? "red blink on" : "orange on";   // still locking on, or only testing
  }
  delete RX_UNLOCKED_SINCE[r.id];
  return "ok on";
}
function renderRxLights() {
  syncMainRxName();
  const sel = $("tRxSel");
  if (sel) sel.querySelectorAll("option").forEach((o) => { const t = rxLabel(o.value); if (t && o.textContent !== t) o.textContent = t; });
  const lg = document.querySelector('#decSrc option[value="lband"]'); if (lg && lg.textContent !== RX_NAMES.lband) lg.textContent = RX_NAMES.lband;   // the log's Show box uses the same name
  const box = $("tRxLeds"); if (!box) return;
  box.innerHTML = (window.RXS || []).map((r) => {
    const cls = rxLightClass(r);
    const tip = `${RX_NAMES[r.id] || r.name}: ${r.error || r.doing || (r.running ? "running" : "idle")}` +
      (r.freq ? ` \u00b7 ${(r.freq / 1e6).toFixed(4)} MHz` : "") + (r.locked === true ? " \u00b7 LOCKED" : r.locked === false ? " \u00b7 not locked" : "");
    return `<span class="rxled${r.id === (window.RXID || "lband") ? " cur" : ""}" data-rx="${r.id}" title="${esc(tip)}"><span class="led ${cls}"></span>${esc((RX_NAMES[r.id] || r.name).split(" ")[0])}</span>`;
  }).join("");
  box.querySelectorAll("[data-rx]").forEach((el) => (el.onclick = () => setRxView(el.dataset.rx)));
}
setInterval(() => send({ cmd: "receivers" }), 3000);
function setConn(on) {
  if ($("ledLink")) $("ledLink").classList.toggle("on", on);
  $("conn").textContent = on ? "CONNECTED" : "OFFLINE";
  $("conn").className = "pill " + (on ? "pill-on" : "pill-off");
}

function onJSON(m) {
  const d = m.data;
  switch (m.type) {
    case "auth_required":
      $("loginModal").hidden = false;
      if (token) { send({ cmd: "auth", password: token }); }
      setTimeout(() => $("loginPass").focus(), 50);
      break;
    case "auth_failed":
      token = ""; tokStore.removeItem("andysdr_token"); sessionStorage.removeItem("andysdr_token");
      $("loginErr").textContent = "Wrong password";
      break;
    case "hello": onHello(d); wfAskFine(); break;
    case "hidden_buttons": custRemote(d); break;
    case "gaincal": gcalEvent(d); break;
    case "satgaincal": rx2GcalEvent(d); break;
    case "gaincal_saved": gcalSaved(d); break;
    case "trunk": trunkRender(d); break;
    case "trunk_list": trunkList(d); break;
    case "autostart": showAutostart(d); break;
    case "receivers": if (Array.isArray(d)) { window.RXS = d; rxViewCheck(); scopeDead(); { const sel = $("tRxSel"); if (sel && Object.keys(RX_OPTIONAL).some((o) => (rxListed(o) || window.RXID === o) !== !!sel.querySelector(`option[value="${o}"]`))) renderTopRx(); } renderRxLights(); if ((window.RXID || "lband") !== "lband") { renderLCD(); renderState(); rxGainKnob(); } if (typeof renderTop === "function") renderTop(); if (typeof adsbStat === "function") adsbStat(); } else if (d && d.error) toast(d.error, "warn"); break;
    case "state": S = d; renderState(); adsbStat(); runGlow(); decGoHome(); hfdlRender(); break;
    case "memory": MEM = d; renderMemory(); break;
    case "activity": renderActivity(d); break;
    case "device": DEV = d; renderDevice(); break;
    case "bias": renderBias(d); break;
    case "hotspot_ports": renderHsPorts(d); break;
    case "gps": renderGps(d); if ($("tab-rep").classList.contains("active")) repAskSoon(); break;
    case "devices": renderDevices(d); break;
    case "decoder": decLine(d.text, d.t, d.decoder, d.rx); break;
    case "decoders": decoders = d; renderDecoders(); break;
    case "image": addImage(d.file); break;
    case "ft8": onFt8(d); break;
    case "sondehub": onSondeHub(d); break;
    case "morse": onMorse(d); break;
    case "acars": addAcars(d); break;
    case "hfdl_msg": hfdlAdd(d); break;
    case "rtty": rttyOn(d); break;
    case "navtex": nvxOn(d); break;
    case "hfdl_band": HFDL.band = `${d.label.replace(/ \(.*\)/, "")}${d.auto ? " (auto)" : ""}`; hfdlRender(); break;
    case "acars_info": acarsInfoShow(d); break;
    case "sonde": addSonde(d); break;
    case "datalink_all": DL.acars = d.acars || []; DL.sondes = {}; (d.sondes || []).forEach((r) => (DL.sondes[r.id] = r)); renderAcars(); renderSondes(); break;
    case "datalink_status": dlStatus(d); break;
    case "signal": S.signal = d; renderSignal(); break;
    case "schedule": SCH = d; renderSchedule(); if (typeof rx2OnSchedule === "function") rx2OnSchedule(); break;
    case "satrx_live": if (typeof rx2OnLive === "function") rx2OnLive(d); break;
    case "geo_look": renderGeo(d); break;
    case "antenna_map": renderAntennaMap(d); break;
    case "images": renderImages(d); break;
    case "prop": renderProp(d); break;
    case "recordings": renderRecordings(d); break;
    case "unknown": renderUnknown(d); break;
    case "unknown_added": unkAdded(d); break;
    case "mesh": MESH = d; renderMesh(); break;
    case "mesh_msg": meshAddMsg(d); break;
    case "mesh_history": MESHMSG = d; renderMeshList(); renderMeshMsgs(); break;
    case "mesh_ble": meshBleFound(d); break;
    case "adsb": onAdsb(d); break;
    case "ais": onAis(d); break;
    case "aprs": if (window.onAprs) onAprs(d); break;
    case "rt950": if (window.onRt950) onRt950(d); break;
    case "zombie": onZombie(d); break;
    case "space": spaceOn(d); break;
    case "space_live": SPACE.live = d; spaceStat(); break;
    case "packets": packetsOn(d); break;
    case "packets_live": PKT.live = d; pkStat(); break;
    case "meshsdr": onMeshSdr(d); break;
    case "adsb_cfg": ADS.cfg = d; adsbCfg(); adsbStat(); break;
    case "check_result": chkShow(d); break;
    case "heard": lhUpsert(d); break;
    case "ism": ismUpsert(d); break;
    case "ism_status": ISM.status = d; ismStat(); break;
    case "ism_all": ismHello(d); break;
    case "watch_alert": watchPopup(d); break;
    case "heard_all": LH.rows = d || []; renderHeard(); break;
    case "dmrdb": lhDb(d); break;
    case "repeaters": repShow(d); break;
    case "repeaters_status": REP.st = d; repStatus(); repMarksStatus(d); break;
    case "rep_marks": repMarksGot(d); break;
    case "pager": addPager(d); break;
    case "pager_cfg": PAG.cfg = d; renderPager(); break;
    case "pager_all": PAG.msgs = d.messages || []; PAG.cfg = d; renderPager(); break;
    case "update": onUpdate(d); break;
    case "update_progress": UPD.progress = d.progress; renderUpdateBar(); break;
    case "tm_list": renderTm(d.calls || []); break;
    case "rtl_dongles": renderRtlSer(d.list || []); break;
    case "rx3_level": {                               // the discone's live signal meter, 5 times a second
      const r = (window.RXS || []).find((x) => x.id === "discone");
      if (r) { r.level = d.level; if (window.RXID === "discone") renderLCD(); }
      break;
    }
    case "rx3": window.RX3S = d; renderRx3(d); try { aisStat(); } catch (e) {} if (window.RXID === "discone") { renderSignal(); renderLCD(); renderBw(); } if (typeof renderQuick === "function") renderQuick(); window.rx3RadioStatus && rx3RadioStatus(d); break;
    case "rx4": window.RX4S = d; renderRx4(d); renderRx4Centre(); renderRxLights(); try { renderAero(); } catch (e) { /* page not ready */ } try { renderBw(); } catch (e) { /* page not ready */ } if (typeof rxStripRender === "function") rxStripRender(); break;
    case "rx5": window.RX5S = d; renderRx5(d); if (typeof rxStripRender === "function") rxStripRender(); break;
    case "stdc": stdcAdd(d); break;
    case "survey_report": renderSurvey(d); break;
    case "msg_results": if (d.tag === "navtex") nvxRows(d); else renderHist(d); break;
    case "event": if (typeof rx2OnEvent === "function") rx2OnEvent(d); toast(d.text, d.level); if (d.level === "error") decLine("! " + d.text); break;
    case "bm_tg": renderBmTg(d); TGP.prof = d; renderTgPanel(); break;
    case "bm_tg_all": TGP.all = d.all || []; renderTgAll(); break;
    case "bm_status":
      $("bmStat").textContent = d.error ? d.error : ({ connecting: "Connecting…", connected: `Connected${d.modem ? " · dongle " + d.modem.split(" ")[0] : ""} · ${d.calls} call${d.calls === 1 ? "" : "s"}` +
        (d.last ? ` · last ${d.last.src} → ${d.last.private ? "ID" : "TG"} ${d.last.dst} (TS${d.last.slot})` : ""), off: "Off" })[d.state] || "";
      break;
    case "import_result":
      $("csvResult").textContent = `Imported ${d.added} channels` + (d.file ? ` from ${d.file}` : "") + (d.talkgroups ? `, ${d.talkgroups} talkgroups` : "") +
        (d.duplicates ? `, ${d.duplicates} duplicate frequencies left out` : "") + (d.skipped ? `, skipped ${d.skipped} rows` : "") + (d.overflow ? `, ${d.overflow} did not fit – raise "using … bank(s)" (only empty banks are used) or split the file` : "");
      toast($("csvResult").textContent);
      break;
  }
}

function onHello(h) {
  $("loginModal").hidden = true;
  // the server only listens to a screen that has logged in, so ask for the sound now (asking when the link opened was ignored on a password-protected radio)
  if (typeof player !== "undefined" && player.live() && $("myAudio").checked) send({ cmd: "audio", on: true });
  if (h.token) { token = h.token; tokStore.setItem("andysdr_token", token); }
  if (h.token && window.AndyBridge) { try { window.AndyBridge.setToken(h.token); } catch (e) { /* not the Android app */ } }   // lets the Android app's alert service log in
  isLocal = h.local;
  document.querySelectorAll(".local-only").forEach((e) => (e.style.display = isLocal ? "" : "none"));
  if (h.bias) renderBias(h.bias);
  if (h.gps) renderGps(h.gps);
  S = h.state; MEM = h.memory; DEV = h.device; applyDeviceBandplan(); decoders = h.decoders; BWS = h.bandwidths || BWS;
  renderDevices(h.devices); renderDevice(); renderMemory(); renderActivity(h.activity);
  renderDecoders(); renderImages(h.images); renderState();
  if (CR.on) Object.values(CR.docks).forEach((d) => d.page && tabEffects(d.page));
  if (h.schedule) { SCH = h.schedule; renderSchedule(); }
  if (h.mesh) { MESH = h.mesh; MESHMSG = h.mesh_history || []; renderMesh(); }
  if (h.meshsdr) onMeshSdr(h.meshsdr);
  if (h.datalink) dlHello(h.datalink);
  if (h.hfdl_log) { HFDL.rows = h.hfdl_log; hfdlList(); }
  if (h.rtty_log) { RTTY.rows = h.rtty_log; rttyList(); }
  if (h.ais) onAis(h.ais);
  if (h.rt950 && window.onRt950) onRt950(h.rt950);
  if (h.aprs && window.onAprs) onAprs(h.aprs);
  if (h.zombie) onZombie(h.zombie);
  $("chkZipLink").href = `/api/diagnostics.zip?token=${encodeURIComponent(token)}`;
  $("chkZipLink").hidden = !!isLocal; $("chkZipLocal").hidden = !isLocal;
  LH.rows = (h.lastheard || []).map((r) => Object.assign(r, { _rx: Date.now() - (r.live ? 0 : 60000) })); renderHeard(); lhDb(h.dmrdb);
  $("lhAuto").checked = (h.settings || {}).dmr_db_auto !== false;
  repMarksAsk();
  if (h.ism) ismHello(h.ism);
  $("ismExport").href = `/api/ism.csv?token=${encodeURIComponent(token)}`;
  $("lhExport").href = `/api/heard.csv?token=${encodeURIComponent(token)}`;
  $("acarsExport").href = `/api/acars.csv?token=${encodeURIComponent(token)}`;
  $("sondeExport").href = `/api/sondes.csv?token=${encodeURIComponent(token)}`;
  if (h.pager) { PAG.msgs = h.pager.messages || []; PAG.cfg = h.pager; PAG.unseen = 0; renderPager(); }
  $("pagExport").href = `/api/pager.csv?token=${encodeURIComponent(token)}`;
  $("adsbExport").href = `/api/adsb.csv?token=${encodeURIComponent(token)}`;
  if (h.adsb) adsbHello(h.adsb);
  FT8.msgs = h.ft8 || []; renderFt8();
  if (Array.isArray(h.stdc)) { STDC.length = 0; for (const m of h.stdc) STDC.unshift(m); STDC.length = Math.min(STDC.length, STDC_MAX); stdcRender(); }   // the same L-band list on every screen
  if (h.morse) { MORSE_TXT = h.morse.text || ""; renderMorse(); if (h.morse.status) morseStatus(h.morse.status); (h.morse.stations || []).forEach((st) => { MORSE_ST[st.call] = st; }); renderMorseStations(); }
  const st = h.settings || {};
  ISMW.pins = st.ism_pins || {};
  if ($("setStationsFolder") && document.activeElement !== $("setStationsFolder")) $("setStationsFolder").value = st.stations_folder || "";
  if (st.adsb_rx) { adsSetLS("rx", st.adsb_rx); adsRxUi(); }       // the receiver for ADS-B is kept on the PC, not only in this browser
  else if (adsLS("rx", "discone") === "rsp2") send({ cmd: "settings", values: { adsb_rx: "rsp2" } });   // chosen before 2.3.10: keep it
  if ($("setAfterJob")) { $("setAfterJob").value = st.after_job || "adsb"; $("setParkFreq").value = ((st.park_freq || 350e6) / 1e6).toFixed(3); }
  custRemote(st.hidden_buttons);
  $("alPager").checked = st.alert_pager !== false; $("alEmerg").checked = st.alert_emergency !== false;
  $("alPri").checked = st.alert_priority !== false; $("alCap").checked = st.alert_capture !== false;
  $("alPass").checked = st.alert_pass !== false; if ($("alHealth")) $("alHealth").checked = st.alert_health !== false; $("alWatch").checked = st.alert_watch !== false; watchSet(st.watch_list);
  if (st.bm_api_key_set && (st.bm_device_id || st.bm_id)) send({ cmd: "bm_tg", action: "list" });
  $("bdvStart").checked = !!st.start_bluedv; $("bdvPath").value = st.bluedv_path || "";
  $("bmDev").value = st.bm_device_id || ""; $("bmKey").placeholder = st.bm_api_key_set ? "saved – type to change" : "not set yet";
  $("bmId").value = st.bm_id || ""; $("bmCall").value = st.bm_callsign || ""; $("bmHost").value = st.bm_host || "51.68.220.36";
  $("hsPort").value = st.hotspot_modem_port || ""; $("fdTgs").value = st.freedmr_tgs || ""; $("hsPower").value = st.hotspot_rf_level != null ? st.hotspot_rf_level : 20;
  $("bmPort").value = st.bm_port || 62031; $("bmPass").placeholder = st.bm_password_set ? "saved – type to change" : "not set yet";
  $("ntfyOn").checked = !!st.ntfy_enabled; $("ntfyTopic").value = st.ntfy_topic || ""; $("ntfyServer").value = st.ntfy_server || "https://ntfy.sh";
  $("tidyFill").value = st.tidy_min_fill || 0;
  $("fillWide").checked = st.lrpt_fill_wide !== false;
  $("updAuto").checked = st.update_check !== false; $("updDl").checked = !!st.update_auto_download; $("updInst").checked = st.update_auto_install !== false;
  showAutostart(h.autostart, st.start_with_windows);
  gcalSaved(h.gaincal); gcalWhere();
  if (h.update) onUpdate(h.update, true);
  $("setDelay").value = st.scan_delay; $("setDwell").value = st.scan_dwell;
  $("setDeemph").value = String(st.deemphasis_us || 50);
  $("reqLocal").checked = !!st.require_password_local;
  if (!localStorage.getItem("andysdr_theme") && st.theme) setTheme(st.theme, false);
  const port = h.server.port;
  $("netAddrs").innerHTML = (h.server.addresses.length ? h.server.addresses : [location.hostname])
    .map((a) => `<span>http://${a}:${port}</span>`).join("") + `<span class="small muted">or http://${h.server.host}:${port}</span>`;
  window.SRVADDR = [...(h.server.addresses || []), ...(h.server.tailscale || [])];
  $("netPass").textContent = h.server.password || "(shown on the main PC only)";
  const ts = h.server.tailscale || [];
  if ($("netTs")) $("netTs").innerHTML = ts.length
    ? `<p>From anywhere (Tailscale on, on this PC and your phone):</p><div class="addr">${ts.map((a) => `<span>http://${a}:${port}</span>`).join("")}</div>`
    : `<p class="small muted">Away from home: install Tailscale on this PC and on your phone and sign both in to the same Tailscale account. The Tailscale address to use then appears here. Reinstall AndySDR once with "Allow other PCs on my network" ticked if the phone cannot connect.</p>`;
  $("csvExport").href = `/api/export.csv?token=${encodeURIComponent(token)}`;
  $("chirpExport").href = `/api/chirp.csv?token=${encodeURIComponent(token)}`;
  $("sStart").value = fmtMHz(S.search.start, 4); $("sStop").value = fmtMHz(S.search.stop, 4);
  $("sStep").value = String(S.search.step); $("sThr").value = S.search.threshold; $("sThrO").textContent = S.search.threshold + " dB";
  document.querySelector(`input[name=smode][value=${S.search.mode}]`).checked = true;
}

/* ======================================================= 7-segment LCD */
const SEGMAP = {
  "0": "abcdef", "1": "bc", "2": "abged", "3": "abgcd", "4": "fgbc", "5": "afgcd", "6": "afgedc", "7": "abc",
  "8": "abcdefg", "9": "abcdfg", "-": "g", " ": "", "E": "afged", "r": "eg", "o": "cdeg", "P": "abefg",
  "L": "fed", "C": "afed", "H": "fbgec", "n": "ceg", "_": "d", "A": "abcefg", "S": "afgcd",
};
function hseg(y) { return `9,${y} 12,${y - 3} 28,${y - 3} 31,${y} 28,${y + 3} 12,${y + 3}`; }
function vseg(x, a, b) { return `${x},${a} ${x + 3},${a + 3} ${x + 3},${b - 3} ${x},${b} ${x - 3},${b - 3} ${x - 3},${a + 3}`; }
const SEGS = { a: hseg(5), g: hseg(35), d: hseg(65), f: vseg(7, 7, 33), b: vseg(33, 7, 33), e: vseg(7, 37, 63), c: vseg(33, 37, 63) };
function segDigit(ch, dp, h) {
  const on = SEGMAP[ch] ?? "";
  let s = `<svg class="seg" viewBox="0 0 44 70" height="${h}" width="${h * 44 / 70}"><g transform="skewX(-7) translate(5,0)">`;
  for (const k in SEGS) s += `<polygon points="${SEGS[k]}" class="${on.includes(k) ? "s-on" : "s-off"}"/>`;
  s += `<circle cx="39" cy="65" r="3.2" class="${dp ? "s-on" : "s-off"}"/></g></svg>`;
  return s;
}
function segText(txt, len, h) {
  const out = [];
  for (let i = 0; i < txt.length; i++) {
    const c = txt[i];
    if (c === ".") { if (out.length) out[out.length - 1].dp = true; continue; }
    out.push({ c, dp: false });
  }
  while (out.length < len) out.unshift({ c: " ", dp: false });
  return out.slice(-len).map((o) => segDigit(o.c, o.dp, h)).join("");
}

const ROPE_Y0 = 42;                                   // % of the meter height above the slim (left) end of the wedge
const ROPE_STOPS = [[0, [23, 224, 107]], [30, [31, 214, 192]], [55, [74, 168, 255]], [78, [180, 140, 255]], [100, [255, 59, 92]]];   // green, teal, blue, violet, red - no orange
function ropeColour(p) {                              // colour of the track at this point, for the glow
  let a = ROPE_STOPS[0], b = ROPE_STOPS[ROPE_STOPS.length - 1];
  for (let i = 1; i < ROPE_STOPS.length; i++) if (p <= ROPE_STOPS[i][0]) { a = ROPE_STOPS[i - 1]; b = ROPE_STOPS[i]; break; }
  const t = b[0] === a[0] ? 0 : (p - a[0]) / (b[0] - a[0]);
  return `rgba(${a[1].map((v, k) => Math.round(v + (b[1][k] - v) * t)).join(",")},.85)`;
}
let lcdHover = null;                                   // the digit under the mouse: { n: places from the right, up: top half }
function lcdMark() {
  const d = $("lcdFreq").querySelectorAll(".seg");
  d.forEach((s, i) => { const h = lcdHover && d.length - i === lcdHover.n; s.classList.toggle("dig-up", !!h && lcdHover.up); s.classList.toggle("dig-down", !!h && !lcdHover.up); });
}
function digitTune(place, dir) {                      // move one digit of the frequency, carrying over like a counter
  if ((window.RXID || "lband") === "adsb") { toast("The ADS-B dongle is fixed on 1090 MHz", "info"); return; }
  const f = Math.round(vfoFreq()) + dir * place;
  if (f < 1000) return;                                // would go below zero
  send({ cmd: "tune", freq: f });
}
function renderLCD() {
  let ftxt;
  if (entry) ftxt = entry.length > 10 ? entry.slice(-10) : entry;
  else ftxt = fmtMHz(vfoFreq(), 5).replace(/^0+(?=\d)/, "");
  $("lcdFreq").innerHTML = segText(ftxt, 9, 84);
  if (lcdHover) lcdMark();
  $("lcdFreqTxt").textContent = entry ? entry + "_" : fmtMHz(vfoFreq(), 4);
  const ch = S.channel ? String(S.channel.bank * 100 + S.channel.ch).padStart(3, "0") : "---";
  $("lcdCh").innerHTML = segText(ch, 3, 30);
  $("lcdMode").textContent = vfoMode();
  const st = viewStep() || 0;
  $("lcdStep").textContent = st >= 1000 ? (st / 1000).toString().replace(/\.0+$/, "") + "k" : st + "Hz";
  renderStepSlider(st);
  let tag = "";
  const viewing = (window.RXID || "lband") !== "lband";
  const bandName = (f) => { const b = f ? bandsAt(f).filter((x) => !x.point)[0] : null; return b ? b.name.toUpperCase() : "MANUAL"; };
  if (entry) tag = bankMode ? "BANK ? (0-9)" : "ENTER FREQ (E) OR CH (MAN)";
  else if (viewing) {                                     // the band / job of the receiver you are viewing, not the main radio
    const r = rxView(), m = window.RXID === "discone" && window.RX3S && RX3S.running ? RX3S.mode : "";
    // short words that fit the display: the full job text ("ADS-B - aircraft positions on the map") scrolled and was
    // caught half way, cut off at both ends (12 Dec)
    const SHORT = { ais: "AIS · SHIPS", adsb: "ADS-B · AIRCRAFT MAP", vdl2: "VDL2 · AIRCRAFT TEXT", meteor: "METEOR PINGS · GRAVES", sonde: "WEATHER BALLOONS", scan: "SEARCHING" };
    const ac = window.RXID === "adsb" && r && /^(\d+ aircraft)/.exec(r.doing || "");     // the count fits without sliding; the rest is in STATE
    tag = (ac ? ac[1] : SHORT[m] || (m === "manual" ? bandName(vfoFreq()) : (r && r.doing ? r.doing : bandName(vfoFreq())))).toUpperCase();
  }
  else if (S.job) tag = "SCHEDULED: " + S.job.name.toUpperCase();
  else if (bankMode) tag = "PRESS 0-9 TO TOGGLE BANK";
  else if (S.channel) tag = S.channel.name || `BANK ${S.channel.bank} CH ${S.channel.ch}`;
  else if (S.scan === "search" || S.scan_prev === "search") tag = `SEARCH ${fmtMHz(S.search.start, 3)}-${fmtMHz(S.search.stop, 3)}`;
  else tag = bandName(S.freq);
  if (Date.now() > ONAIR.until) { lcdText($("lcdTag"), tag); $("lcdTag").classList.remove("onair"); }   // a call in progress keeps its caller / talkgroup
  const flag = (id, on) => $(id).classList.toggle("on", !!on);
  const r3 = viewing && window.RXID === "discone" ? (window.RX3S || {}) : null;   // the keys light for the receiver you view (12 Dec:
  const memScan = !!(r3 && r3.scan_src === "memory" && (r3.job === "scan" || r3.mode === "scan"));   // the discone scanning the memory banks (20 Dec)
  const sc = viewing ? (r3 && r3.job === "scan" && r3.manual ? (r3.auto_hold ? (memScan ? "scan" : "search") : "hold")
    : r3 && r3.mode === "scan" ? (r3.scan_parked ? "hold" : (memScan ? "scan" : "search")) : (r3 && r3.manual ? "manual" : "")) : S.scan;
  // the MAN key reads HOLD while a search or scan is running - that is what it does then (Andy, 13 Dec: "can't find hold button")
  const manKey = document.querySelector('.fkeys .key[data-k="man"]');
  if (manKey) {
    const searching = viewing ? !!(r3 && ((r3.mode === "scan" && !r3.manual) || (r3.manual && r3.auto_hold))) : ["scan", "search", "hold"].includes(S.scan);   // RSP2: MAN stops on the channel
    const held = viewing ? !!(r3 && r3.job === "scan" && r3.manual && !r3.auto_hold) : false;
    manKey.textContent = searching ? "HOLD" : held ? "STOP" : "MAN";
    manKey.title = searching ? "Hold on this frequency (decoders start here)" : held ? "Stop searching (SRCH carries on instead)" : "Manual: tune by hand";
  }
  const scPrev = viewing ? (memScan ? "scan" : "search") : S.scan_prev;                                  // MAN stayed lit while the discone searched)
  flag("fScan", sc === "scan" || (sc === "hold" && scPrev === "scan"));
  flag("fSrch", sc === "search" || (sc === "hold" && scPrev === "search"));
  flag("fHold", sc === "hold");
  $("lcdSkipRow").hidden = !(S.scan === "scan" || S.scan === "search" || S.scan === "hold"   // the SKIP button shows while scanning
    || (window.RXID === "discone" && window.RX3S && RX3S.mode === "scan"));                       // ...or while the discone searches
  flag("fMan", sc === "manual");
  flag("fPri", !!S.priority);
  flag("fLo", S.channel && S.channel.lockout);
  flag("fAgc", !viewing && S.agc);                           // the lights belong to the receiver you view
  flag("fRec", viewing ? !!(r3 && r3.recording) : S.recording);
  flag("fDec", viewing ? !!viewDecoder() : !!S.decoder);
  const chEntry = S.channel && MEM ? MEM.banks[S.channel.bank].channels[S.channel.ch] : null;
  flag("fDly", chEntry ? chEntry.delay !== false : true);
  // banks row
  if (MEM) {
    $("lcdBanks").innerHTML = Array.from({ length: 10 }, (_, b) => {
      const bk = MEM.banks[b];
      const cls = [(bk.enabled !== false && Object.keys(bk.channels).length) ? "on" : "",
        S.channel && S.channel.bank === b ? "cur" : ""].join(" ");
      return `<span class="${cls}">${b}</span>`;
    }).join("");
  }
  // S-meter: 24 bars, 0-50 dB above the receiver's own noise floor – shows the receiver chosen in the RX dropdown
  const mv = (window.RXID || "lband") !== "lband" ? rxView() : null;
  const mLvl = mv ? (mv.level ?? -120) : S.level, mSq = mv ? (mv.squelch ?? -120) : S.squelch;
  const bars = 24, flo = meterFloor(window.RXID || "lband", mLvl ?? -120), span = meterSpan(window.RXID || "lband");
  const lit = Math.round(Math.max(0, Math.min(1, ((mLvl ?? -120) - flo) / span)) * bars);
  const sqi = mSq <= -119 ? -1 : Math.round(Math.max(0, Math.min(1, (mSq - flo) / span)) * bars);
  $("smeter").innerHTML = Array.from({ length: bars }, (_, i) =>
    `<i class="${i < lit ? "on" : ""} ${i === sqi ? "sq" : ""}"></i>`).join("");
  // Receiver 4: the figure is the decoder's signal over the noise (the L-band panel's SNR), not the raw level -
  // "-58" beside a short bar while the panel said 9.5 dB looked like two different signals (14 Dec)
  const r5n = window.RXID === "adsb" && window.RX5S && RX5S.snr != null && Number.isFinite(+RX5S.snr);      // ADS-B: the strongest aircraft over the noise (2 Jan)
  const r4s = (window.RXID === "stdc" && window.RX4S && Number.isFinite(+RX4S.snr) && +RX4S.snr > 0) ? +RX4S.snr : r5n ? +RX5S.snr : null;
  const dbTxt = r4s != null ? r4s.toFixed(1) + " dB" : (mLvl ?? -120).toFixed(0).padStart(4, " ");
  $("lcdDb").textContent = dbTxt;
  $("lcdDb").title = r4s != null ? (r5n ? "The strongest aircraft over the noise (the bar is full at 25 dB)" : "Signal over the noise, as the STD-C decoder measures it (the bar is full at 20 dB)") : "Signal level, dB";
  // OLED meters (Modern styles): wedge signal meter green to red, neon green squelch bar.
  // Measured from THIS receiver's own noise floor: a fixed -110..-20 dB scale suits the RSP2 (noise near -100) but the
  // discone's and L-band dongles read their noise near -58 dB, so the bar sat over half full on nothing (14 Dec).
  const lvl = mLvl ?? -120, sqv = mSq ?? -120;
  const pct = (v) => Math.max(0, Math.min(1, (v - flo) / span)) * 100;
  const sg = pct(lvl), sq = sqv <= -119 ? 0 : pct(sqv);
  // wedge meter: slim and green on the left, widening through blue and violet into red; the colours stay put along the track
  const sig = $("ropeSig"), fill = sig.firstElementChild, f = sg / 100, topY = ROPE_Y0 * (1 - f);
  sig.style.width = sg.toFixed(1) + "%";
  fill.style.backgroundSize = (10000 / Math.max(sg, 1)).toFixed(0) + "% 100%";
  fill.style.clipPath = `polygon(0 ${ROPE_Y0}%, 100% ${topY.toFixed(2)}%, 100% ${(100 - topY).toFixed(2)}%, 0 ${100 - ROPE_Y0}%)`;
  sig.style.setProperty("--glow", ropeColour(sg));
  $("ropeSql").style.width = sq.toFixed(1) + "%";
  $("ropeTick").style.left = sq.toFixed(1) + "%"; $("ropeTick").style.display = sq > 0 ? "block" : "none";
  $("ropeDb").textContent = r4s != null ? dbTxt : lvl.toFixed(0);
  $("ropeSqDb").textContent = sqv <= -119 ? "OPEN" : sqv.toFixed(0);
}

const METER_SPAN_DB = 50;                     // a full bar = 50 dB above the receiver's noise floor
// L-band: a full bar at 20 dB over the noise. STD-C locks from about 6 dB and 15 dB is excellent; on the 50 dB scale a
// solid lock filled a fifth of the bar and looked weak (14 Dec)
const METER_SPAN_LBAND_DB = 20;
function meterSpan(id) { return id === "stdc" ? METER_SPAN_LBAND_DB : id === "adsb" ? 25 : METER_SPAN_DB; }
const _mFloor = {};
function meterFloor(id, lvl) {                // each receiver's noise floor: snaps down, rises very slowly (a held carrier is not noise)
  if (!Number.isFinite(lvl) || lvl <= -119) return -120;
  // Receiver 4 hears the STD-C carrier all the time: its decoder measures the signal over the noise, so use that
  const r4 = window.RX4S;
  if (id === "stdc" && r4 && Number.isFinite(+r4.snr) && +r4.snr > 0) return lvl - +r4.snr;
  const r5 = window.RX5S;
  if (id === "adsb" && r5 && r5.snr != null && Number.isFinite(+r5.snr)) return lvl - +r5.snr;
  const now = Date.now(), m = _mFloor[id];
  if (!m || lvl < m.f) { _mFloor[id] = { f: lvl, t: now }; return lvl; }
  const dt = Math.min(5, (now - m.t) / 1000);
  m.f += (lvl - m.f) * Math.min(1, dt / 900); m.t = now;        // ~15 minutes
  return m.f;
}

function renderState() {
  if (typeof renderSvPlan === "function") renderSvPlan();
  if (typeof renderHfDaily === "function") renderHfDaily();
  if ($("lcdTone")) {
    const fm = ["NFM", "FM"].includes(S.mode);
    const mt = S.meteors ? `Meteors ${S.meteors.hour}/h · ${S.meteors.today} today` : S.navtex ? `NAVTEX ${S.navtex.state}` : "";
    const mpt = fm && S.mpt && S.mpt.control ? `MPT1327 control · ${S.mpt.messages} msgs` : "";
    const tn = (fm && S.ctcss ? "CT " + S.ctcss.toFixed(1) : fm && S.dcs ? "DCS " + S.dcs : mpt || mt);
    $("lcdTone").hidden = !tn; if (tn && $("lcdTone").textContent !== tn) $("lcdTone").textContent = tn;
  }
  if ($("lcdRds")) {
    // RDS of the receiver you are looking at: the RSP2, or the discone on 88-108 MHz WFM
    const rv = (window.RXID || "lband") !== "lband" ? rxView() : null;
    const r = rv ? ((rv.mode || "").toUpperCase() === "WFM" && rv.rds ? rv.rds : null) : (S.mode === "WFM" && S.rds ? S.rds : null);
    const t = r ? [r.ps || "RDS " + r.pi, r.pty, r.rt].filter(Boolean).join(" · ") : "";
    $("lcdRds").hidden = !t;
    if (t && $("lcdRds").dataset.t !== t) {
      // long radio text scrolls across the display like a car radio; short text just sits there
      $("lcdRds").dataset.t = t;
      $("lcdRds").innerHTML = `<span class="rdsrun">${esc(t)}</span>`;
      requestAnimationFrame(() => {
        const box = $("lcdRds"), run = box.firstElementChild;
        const over = run && run.scrollWidth > box.clientWidth + 4;
        box.classList.toggle("scroll", !!over);
        if (over) run.style.animationDuration = Math.max(8, run.scrollWidth / 40) + "s";
      });
    }
    const tip = r ? (r.rt || "") + (r.pi ? `  (PI ${r.pi})` : "") : "";
    if ($("lcdRds").title !== tip) $("lcdRds").title = tip;
  }
  if ($("antNow")) {
    const sel = $("antSel") ? $("antSel").value : "", now = S.ant_now || "";
    const t = now && sel && now !== sel ? `in use now: ${now}` + (S.freq < 30e6 ? " (below 30 MHz)" : "") : "";
    if ($("antNow").textContent !== t) $("antNow").textContent = t;
  }
  try { hotspotSettings(false); } catch (e) { /* hotspot not set up */ }
  renderLCD();
  if (typeof morseOpen === "function" && !$("morseBox").hidden) renderMorse();
  renderVfo();
  renderSignal();
  $("autoId").checked = $("autoId2").checked = S.auto_identify !== false;
  $("muteDig").checked = S.mute_digital_audio !== false;
  if ($("dsdVia")) $("dsdVia").checked = S.dsd_audio_via_andysdr !== false;
  $("dsdGate").checked = !!S.dsd_gate;
  // Name both radios, and only mention other screens when there really are some - "1 connected" next to the
  // receiver's name read as though only one receiver was working.
  const rx2name = SCH && SCH.satrx && SCH.satrx.enabled && SCH.satrx.using ? SCH.satrx.using : "";
  $("devname").textContent = S.device ? `· ${S.device}${rx2name ? " + " + rx2name : ""}` : "";
  const r1 = $("rx1Name");
  if (r1) {
    const vr = (window.RXID || "lband") !== "lband" ? rxView() : null;
    r1.textContent = vr ? (vr.device || vr.name || "–") : (S.device || "–");
    const title = r1.previousElementSibling;                 // the "RECEIVER 1" caption
    if (title && title.classList.contains("scope-title")) title.textContent = vr ? (RX_NAMES[vr.id] ? RX_NAMES[vr.id].toUpperCase().replace(/ .*/, "") : "RECEIVER") : "RECEIVER 1";
  }
  // Only worth saying when somebody else is looking: on its own next to the receiver's name it read as a receiver count.
  const others = Math.max(0, (S.listeners || 1) - 1);
  $("listeners").textContent = others ? `· also open on ${others} other screen${others === 1 ? "" : "s"}` : "";
  $("listeners").title = others ? "Someone else has this radio open - another computer, a phone or a tablet" : "";
  if (!knobs.sq.dragging && performance.now() - (knobs.sq.userT || -1e9) > 1500) {   // (not while you are moving it: the old value coming back moved the thumb under your finger) the slider shows the squelch of the receiver you view (12 Dec: it showed
    const d = window.RX3S, v3 = window.RXID === "discone" && d;   // the RSP2's -75 while the discone's own was -50)
    knobs.sq.set(v3 ? (d.mode === "scan" ? d.scan_sq : d.m_squelch) : S.squelch, false);
  }
  if (!knobs.gain.dragging && performance.now() - (knobs.gain.userT || -1e9) > 2000 && (window.RXID || "lband") === "lband") knobs.gain.set(S.gain, false);   // only the main radio's gain drives the knob here; rxGainKnob() owns it for the other receivers
  if ((window.RXID || "lband") !== "lband") rxGainKnob(); else knobs.gain.render();
  $("agcChk").checked = !!S.agc;
  $("autoGain").checked = !!S.auto_gain;
  if ($("hfOnly")) $("hfOnly").checked = !!S.hf_only;
  try { hfOnlyRxSelects(); } catch (e) { /* page not ready */ }
  $("autoGainInfo").textContent = S.auto_gain && S.gain_eff != null ? `Strong signal – gain eased to ${S.gain_eff} (your knob: ${S.gain})` : "";
  $("gainAgc").classList.toggle("on", !!S.agc); $("gainAgc").style.fontWeight = S.agc ? "700" : "400"; $("gainAgc").textContent = S.agc ? "AGC ON" : "AGC OFF";
  renderQuick(); renderTop(); renderBw(); renderNotch(); renderHotspot();
  document.querySelectorAll("[data-k=scan]").forEach((b) => b.classList.toggle("on", S.scan === "scan"));
  document.querySelectorAll("[data-k=srch]").forEach((b) => b.classList.toggle("on", S.scan === "search"));
  document.querySelectorAll("[data-k=rec]").forEach((b) => b.classList.toggle("on", S.recording));
  document.querySelectorAll("#decBtns button").forEach((b) => b.classList.toggle("on", b.dataset.id === viewDecoder() || (DEC_RX[b.dataset.id] === "discone" && viewDecoder("discone") === b.dataset.id)));
  highlightMemRow();
  renderAero();
}

/* SDRplay RF gain: the raw scale runs 0-100, but the RSP2 starts to compress at about 70 on VHF (gain test at 167.9 MHz,
   11 Dec 2026). So the knob's top is raw 70 and it reads 0-100 % of THAT: 100 % on the knob = 70 raw. The receiver and
   the saved settings still use the raw number, so nothing already set changes. */
const RSP_TOP = 70;
const isRsp = () => DEV && (DEV.kind === "sdrplay" || /sdrplay/.test(DEV.key || ""));
const gainMax = () => (isRsp() ? RSP_TOP : DEV.gain_max);

/* ======================================================= knobs */
class Knob {
  constructor(el, out, o) {
    Object.assign(this, { el, out, min: o.min, max: o.max, step: o.step || 1, def: o.def, fmt: o.fmt, onChange: o.onChange, toPos: o.toPos, fromPos: o.fromPos, defFn: o.defFn });   // toPos/fromPos: optional warp between the value and the 0-1 travel (the squelch)
    this.value = o.value ?? o.def; this.dragging = false;
    el.tabIndex = 0;
    let y0 = 0, v0 = 0, p0 = 0;
    el.addEventListener("pointerdown", (e) => { if (explainOn) return; this.dragging = true; y0 = e.clientY; v0 = this.value; p0 = this.toPos ? this.toPos(this.value) : 0; el.setPointerCapture(e.pointerId); });
    el.addEventListener("pointermove", (e) => {
      if (!this.dragging) return;
      if (this.toPos) { this.set(this.fromPos(Math.max(0, Math.min(1, p0 + (y0 - e.clientY) / 180))), true); return; }
      const range = this.max - this.min;
      this.set(v0 + (y0 - e.clientY) / 180 * range, true);
    });
    const end = () => { this.dragging = false; };
    el.addEventListener("pointerup", end); el.addEventListener("pointercancel", end);
    el.addEventListener("wheel", (e) => { e.preventDefault(); this.set(this.value + (e.deltaY < 0 ? 1 : -1) * this.step, true); }, { passive: false });
    el.addEventListener("keydown", (e) => {
      if (e.key === "ArrowUp" || e.key === "ArrowRight") { this.set(this.value + this.step, true); e.preventDefault(); e.stopPropagation(); }
      if (e.key === "ArrowDown" || e.key === "ArrowLeft") { this.set(this.value - this.step, true); e.preventDefault(); e.stopPropagation(); }
    });
    el.addEventListener("dblclick", () => this.set(this.defFn ? this.defFn() : this.def, true));
    this.render();
  }
  set(v, user) {
    v = Math.max(this.min, Math.min(this.max, Math.round(v / this.step) * this.step));
    if (v === this.value && !user) { this.render(); return; }
    this.value = v; this.render();
    if (user) this.userT = performance.now();
    if (user && this.onChange) { clearTimeout(this.t); this.t = setTimeout(() => this.onChange(v), 60); }
  }
  render() {
    const p = this.toPos ? this.toPos(this.value) : (this.value - this.min) / ((this.max - this.min) || 1);
    this.el.querySelector(".knob-cap").style.setProperty("--rot", `${-135 + p * 270}deg`);
    this.out.textContent = this.fmt(this.value);
    if (this.slider) {
      // keep the slider's range in step with the knob's: the knob's range changes when the receiver is known
      // (an SDRplay runs 0-100 %, an RTL-SDR about 0-50 dB), and a stale max left the slider stuck part-way
      const sMin = this.toPos ? 0 : this.min, sMax = this.toPos ? 1000 : this.max;
      if (+this.slider.min !== sMin) this.slider.min = sMin;
      if (+this.slider.max !== sMax) this.slider.max = sMax;
      if (!this.sliding) this.slider.value = this.toPos ? Math.round(this.toPos(this.value) * 1000) : this.value;
      this.sliderOut.textContent = this.out.textContent;
    }
  }
  // a plain slider that drives the same value as the knob (the new style shows sliders instead of knobs)
  link(slider, out) {
    this.slider = slider; this.sliderOut = out;
    slider.min = this.toPos ? 0 : this.min; slider.max = this.toPos ? 1000 : this.max; slider.step = this.toPos ? 1 : this.step;
    slider.addEventListener("input", () => { if (explainOn) return; this.sliding = true; this.set(this.toPos ? this.fromPos(+slider.value / 1000) : +slider.value, true); this.sliding = false; });
    slider.addEventListener("dblclick", () => this.set(this.defFn ? this.defFn() : this.def, true));
    this.render();
  }
}
/* Squelch scale (20 Dec): the slider used to run -120 to -10 dB in a straight line, but the S-meter bar - and every signal worth
   squelching - lies within about 50 dB of the receiver's noise floor. At 42 dB gain the V4L's floor was -47 dB, so the first 65 % of
   the slider did nothing and the whole useful range was squeezed into the last third ("it goes up fast after 50 %"). Now the travel
   runs from just under the floor up to 50 dB over it - the same scale as the meter bar and its squelch tick - with OPEN at the far left.
   The squelch itself is still stored in dB; only the slider/knob mapping changed. Before the floor is known it stays the old line. */
const SQ_BELOW_DB = 3, SQ_LEGACY_LO = -120, SQ_LEGACY_HI = -10;
function sqScale() {
  const id = window.RXID || "lband", m = _mFloor[id];
  if (m && Number.isFinite(m.f) && m.f > -119) {
    const lo = m.f - SQ_BELOW_DB, hi = Math.min(SQ_LEGACY_HI, m.f + meterSpan(id));
    if (hi - lo >= 20) return { lo, hi };
  }
  return { lo: SQ_LEGACY_LO, hi: SQ_LEGACY_HI };
}
function sqToPos(v) {
  if (v <= -119) return 0;
  const s = sqScale(); return Math.max(0.01, Math.min(1, (v - s.lo) / (s.hi - s.lo)));
}
function sqFromPos(p) {
  if (p <= 0.004) return -120;
  const s = sqScale(); return Math.max(-119, Math.min(SQ_LEGACY_HI, s.lo + p * (s.hi - s.lo)));
}
const START_VOL = 15;       // 22 Dec: always 15 % when AndySDR opens or restarts (13 Dec it was 50 %; it came back at the last level, or 70 %, and was too loud)
const knobs = {
  vol: new Knob($("kVol"), $("oVol"), { min: 0, max: 100, step: 2, def: 50, value: START_VOL,
    fmt: (v) => v + "%", onChange: (v) => { localStorage.setItem("andysdr_vol", v); player.setVolume(v / 100); } }),
  sq: new Knob($("kSq"), $("oSq"), { min: -120, max: -10, step: 1, def: -60, value: -60, toPos: sqToPos, fromPos: sqFromPos, defFn: () => sqFromPos(0.25),
    fmt: (v) => (v <= -119 ? "OPEN" : v + "dB"), onChange: (v) => { send({ cmd: "squelch", value: v }); hotRemember(); } }),
  gain: new Knob($("kGain"), $("oGain"), { min: 0, max: 50, step: 1, def: 30, value: 30,
    fmt: (v) => (S.agc ? "AUTO" : isRsp() && (window.RXID || "lband") === "lband" ? Math.round(Math.min(v, RSP_TOP) / RSP_TOP * 100) + "%" : v.toFixed(0) + "dB"),
    onChange: (v) => { if (S.agc) send({ cmd: "agc", on: false }); send({ cmd: "gain", value: v }); hotRemember(); } }),
};

knobs.vol.link($("sVol"), $("sVolO")); knobs.sq.link($("sSq"), $("sSqO")); knobs.gain.link($("sGain"), $("sGainO"));

/* STEP-SLIDER-HELPERS (Andy, 22 Dec: "i think i need another slider ... the step size i cant find very easy"):
   the tuning step as a slider under RF GAIN. It is the same step as the STEP key and the small figure on the display,
   one notch for each entry of STEPS (100 Hz ... 100 kHz), and every receiver keeps its own (see RX_STEP). */
function stepName(st) { st = +st || 0; return st < 1000 ? st + " Hz" : Math.round(st / 10) / 100 + " kHz"; }
function stepIndex(st) { st = +st || 12500; let bi = 0; STEPS.forEach((s, i) => { if (Math.abs(s - st) < Math.abs(STEPS[bi] - st)) bi = i; }); return bi; }
/* END-STEP-SLIDER-HELPERS */
var stepSlTouched = 0;                                  // a moment after you move it, the radio's own echo of the step must not tug the handle back
function renderStepSlider(st) {                         // two copies: the PC layout (sStepSl) and the phone layout (phStep)
  if (Date.now() - stepSlTouched < 700) return;
  const i = stepIndex(st);
  ["sStepSl", "phStep"].forEach((id) => { const sl = $(id); if (sl && sl.value !== String(i)) sl.value = String(i); });
  ["sStepO", "phStepO"].forEach((id) => { const o = $(id); if (o) o.textContent = stepName(STEPS[i]); });
}
document.addEventListener("input", (e) => {             // one listener for both copies (the phone one is built later, by phone.js)
  const t = e.target;
  if (!t || (t.id !== "sStepSl" && t.id !== "phStep")) return;
  const hz = STEPS[Math.max(0, Math.min(STEPS.length - 1, +t.value))];
  stepSlTouched = Date.now();
  ["sStepO", "phStepO"].forEach((id) => { const o = $(id); if (o) o.textContent = stepName(hz); });
  ["sStepSl", "phStep"].forEach((id) => { const sl = $(id); if (sl && sl !== t) sl.value = t.value; });
  send({ cmd: "stepsize", hz });
});

/* ======================================================= keypad */
function key(k) {
  if (/^[0-9]$/.test(k)) {
    if (bankMode) { toggleBank(+k); bankMode = false; renderLCD(); return; }
    entry = (entry + k).slice(0, 12); renderLCD(); return;
  }
  switch (k) {
    case ".": if (!entry.includes(".")) entry = (entry || "0") + "."; break;
    case "clr": entry = ""; bankMode = false; break;
    case "e":
      if (entry) {
        const v = parseFloat(entry);
        if (v > 0) send({ cmd: "tune", freq: mhzToHz(v) });
        entry = "";
      }
      break;
    case "man":
      if (entry && !entry.includes(".")) { const n = parseInt(entry, 10); send({ cmd: "recall", bank: Math.floor(n / 100) % 10, ch: n % 100 }); }
      else send({ cmd: "manual" });
      entry = ""; break;
    case "scan": entry = ""; send({ cmd: "scan" }); break;
    case "srch": entry = ""; startSearch(); break;
    case "pgm": {
      if (entry && !entry.includes(".")) { const n = parseInt(entry, 10); send({ cmd: "store", bank: Math.floor(n / 100) % 10, ch: n % 100 }); }
      else send({ cmd: "store", bank: curBank });
      entry = ""; break;
    }
    case "skip": send({ cmd: "skip" }); break;
    case "mon": monToggle(); break;
    case "lo": send({ cmd: "lockout" }); break;
    case "pri":
      if (S.priority) send({ cmd: "priority" });
      else if (S.channel) send({ cmd: "priority", bank: S.channel.bank, ch: S.channel.ch });
      else toast("Recall a memory channel first, then press PRI", "warn");
      break;
    case "mode": send({ cmd: "mode", mode: MODES[(MODES.indexOf(S.mode) + 1) % MODES.length] }); break;
    case "step": send({ cmd: "stepsize", hz: STEPS[(STEPS.indexOf(viewStep()) + 1) % STEPS.length] }); break;
    case "bank":
      if (entry && /^\d$/.test(entry)) { toggleBank(+entry); entry = ""; }
      else bankMode = !bankMode;
      break;
    case "dly":
      if (S.channel && MEM) {
        const c = MEM.banks[S.channel.bank].channels[S.channel.ch];
        send({ cmd: "mem_update", bank: S.channel.bank, ch: S.channel.ch, fields: { delay: !(c.delay !== false) } });
      } else toast("DLY applies to memory channels", "warn");
      break;
    case "rec": send({ cmd: "record", on: !S.recording }); break;
    case "dec": showTab("dec"); break;
    case "up": wheelTune(1); break;                         // ▲ ▼ step the receiver you are viewing (they moved the RSP2, 12 Dec)
    case "down": wheelTune(-1); break;
  }
  renderLCD();
}
function toggleBank(b) {
  if (!MEM) return;
  const on = MEM.banks[b].enabled !== false;
  send({ cmd: "mem_bank", bank: b, fields: { enabled: !on } });
  toast(`Bank ${b} ${on ? "removed from" : "added to"} scan`);
}
/* tap-to-type frequency (replaces the on-screen number keypad) */
(function () {
  const go = $("lcdGo"), inp = $("lcdGoIn");
  if (!go || !inp) return;
  const open = () => { go.hidden = false; inp.value = ""; inp.focus(); };
  const close = () => { go.hidden = true; inp.blur(); };
  /* Tune by digits (Andy, 23 Dec: like SDR++). Scroll over a number to move just that number; click or tap its top half
     to raise it by one, its bottom half to lower it. The unlit places, or MHz, still open the box to type a frequency. */
  const lf = $("lcdFreq");
  const digitAt = (e) => {
    const d = [...lf.querySelectorAll(".seg")], k = d.findIndex((s) => { const r = s.getBoundingClientRect(); return e.clientX >= r.left && e.clientX < r.right; });
    if (k < 0 || entry || !(vfoFreq() > 0)) return null;
    const r = d[k].getBoundingClientRect();
    return { el: d[k], place: 10 ** (d.length - k), up: e.clientY < r.top + r.height / 2, lit: !!d[k].querySelector(".s-on") };   // the last digit is 10 Hz
  };
  lf.addEventListener("click", (e) => {
    if (explainOn) return;
    const d = digitAt(e);
    if (d && d.lit && go.hidden) digitTune(d.place, d.up ? 1 : -1); else (go.hidden ? open() : close());
  });
  lf.addEventListener("wheel", (e) => {
    const d = digitAt(e); if (!d || explainOn || !(e.deltaY || e.deltaX)) return;
    e.preventDefault(); digitTune(d.place, (e.deltaY || e.deltaX) < 0 ? 1 : -1);
  }, { passive: false });
  lf.addEventListener("pointermove", (e) => {
    const d = e.pointerType === "mouse" ? digitAt(e) : null;
    lcdHover = d && d.lit ? { n: Math.round(Math.log10(d.place)), up: d.up } : null; lcdMark();
  });
  lf.addEventListener("pointerleave", () => { lcdHover = null; lcdMark(); });
  const unit = document.querySelector(".lcd-unit");
  if (unit) { unit.title = "Click to type a frequency in MHz"; unit.addEventListener("click", () => { if (!explainOn) (go.hidden ? open() : close()); }); }
  $("lcdFreqTxt").addEventListener("click", () => { if (!explainOn) (go.hidden ? open() : close()); });
  inp.addEventListener("keydown", (e) => { if (e.key === "Escape") { e.stopPropagation(); close(); } });
  go.addEventListener("submit", (e) => {
    e.preventDefault();
    const v = parseFloat(inp.value.replace(",", "."));
    if (!(v > 0)) { toast("Type a frequency in MHz, e.g. 153.025", "warn"); return; }
    send({ cmd: "tune", freq: mhzToHz(v) });
    close();
  });
})();
document.querySelectorAll(".radio [data-k]").forEach((b) => b.addEventListener("click", () => { if (!explainOn) key(b.dataset.k); }));
/* the six less used keys (PGM MODE STEP BANK DLY DEC) fold behind MORE so the keypad is two rows, not four */
(function keysMoreInit() {
  const f = document.querySelector(".fkeys"), b = $("keysMore");
  const set = (on) => { f.classList.toggle("open", on); b.textContent = on ? "LESS ▴" : "MORE ▾"; b.title = on ? "Hide the less used keys" : "Show the less used keys"; try { localStorage.setItem("andysdr.keysmore", on ? "1" : "0"); } catch (e) { /* storage can be unavailable */ } };
  b.addEventListener("click", () => set(!f.classList.contains("open")));
  let was = "0"; try { was = localStorage.getItem("andysdr.keysmore") || "0"; } catch (e) { /* ignore */ }
  set(was === "1");
})();

/* The radio's keyboard shortcuts (▲▼ step, 0-9 . Enter, S M P L N) only work while the pointer is over the radio or the
   spectrum.  Anywhere else the keys do what they always do - ▲▼ scroll the page, Space presses the focused button - so
   scrolling a long tab with the arrow keys can no longer nudge the frequency by a step, or start a scan, by accident. */
let kbOver = false;
for (const q of ["#radio", ".panel.scope"]) {
  const el = document.querySelector(q);
  if (el) { el.addEventListener("pointerenter", () => { kbOver = true; }); el.addEventListener("pointerleave", () => { kbOver = false; }); }
}
document.addEventListener("keydown", (e) => {
  if (e.target.matches("input, select, textarea, [role=slider]") || !$("loginModal").hidden || document.body.classList.contains("set-open")) return;   // (the Settings page handles its own keys)
  if (e.ctrlKey || e.altKey || e.metaKey) return;                                  // browser shortcuts (Ctrl+S, Alt+Left ...) are never ours
  if (e.key === "Escape") { if (explainOn) setExplain(false); $("helpModal").hidden = true; $("acarsModal").hidden = true; $("tgModal").hidden = true; key("clr"); return; }
  if (e.key === "h" || e.key === "?") { openHelp(); return; }
  if (!kbOver) return;
  if (e.key === "Enter" && e.target.matches("button, a")) return;                 // Enter on a focused button presses that button
  const map = { Enter: "e", ArrowUp: "up", ArrowDown: "down", Backspace: "clr", ".": ".", s: "scan", m: "man", p: "pgm", l: "lo", n: "skip" };
  if (/^[0-9]$/.test(e.key)) key(e.key);
  else if (e.key === "i") send({ cmd: "lockout_temp", minutes: 10 });
  else if (map[e.key]) { key(map[e.key]); e.preventDefault(); }
});

/* ======================================================= audio */
const player = {
  ctx: null, gain: null, node: null, ring: new Float32Array(48000 * 4), w: 0, r: 0, buffering: true, on: false, vol: knobs.vol.value / 100,
  start() {
    try { this.ctx = new AudioContext({ sampleRate: 48000 }); } catch (e) { this.ctx = new AudioContext(); }
    this.r = this.w; this.buffering = true;
    this.gain = this.ctx.createGain(); this.gain.gain.value = this.muted ? 0 : this.vol * this.vol * 1.6;
    this.node = this.ctx.createScriptProcessor(2048, 0, 1);
    this.lastPull = performance.now();
    this.node.onaudioprocess = (ev) => { this.lastPull = performance.now(); this.failRestarts = 0; this.pull(ev.outputBuffer.getChannelData(0)); };
    this.node.connect(this.gain).connect(this.ctx.destination);
    this.ctx.onstatechange = () => this.wake();          // the system stopped the sound (another app, a call): start it again
    this.on = true;
    this.wake();
  },
  // browsers / WebView2 can leave the audio engine "suspended" (autoplay rules, minimised window, PC sleep): wake it
  wake() { if (this.on && this.ctx && this.ctx.state !== "running" && this.ctx.state !== "closed") this.ctx.resume().catch(() => {}); },
  stop() { if (this.ctx) { try { this.ctx.close(); } catch (e) { /* ignore */ } } this.ctx = null; this.on = false; this.r = this.w; this.buffering = true; },
  /* Rebuild the connection to the sound card. Pressing MUTED/AUDIO ON used to only change the volume, and the sound
     engine (WebView2) could stall for good after a sleep, a device change or hours of running: AUDIO ON stayed lit and
     nothing came out until AndySDR was restarted (20 Dec, twice in one morning). */
  restart(why) {
    if (!this.on) return;
    const m = this.muted;
    this.stop(); this.muted = m; this.start(); this.setVolume(this.vol);
    this.restarts = (this.restarts || 0) + 1; this.failRestarts = (this.failRestarts || 0) + 1; this.lastRestart = performance.now();
    try { console.log("sound restarted: " + why); } catch (e) { /* ignore */ }
    if (why !== "unmute" && typeof toast === "function") toast("Sound had stalled - restarted it", "info");
  },
  // a running player pulls a block every ~40 ms: no pull for 3 s means the output stalled even though it says "running"
  watch() {
    if (!this.on || !this.ctx) return;
    const now = performance.now();
    if (now - (this.lastRestart === undefined ? -1e9 : this.lastRestart) < 15000 || (this.failRestarts || 0) >= 3) return;   // not in a loop: 3 restarts that never got sound going, then leave it
    const idle = now - (this.lastPull || now);
    // "running" but silent for 3 s = stalled output; a context that never leaves "suspended" (no tap yet) is left alone for 20 s
    if (idle > (this.ctx.state === "running" ? 3000 : 20000)) this.restart("no audio callbacks for " + Math.round(idle / 1000) + " s");
  },
  muted: false,
  live() { return this.on && !this.muted && !soundTrying; },                  // sound is really coming out of this screen
  setVolume(v) { this.vol = v; if (this.gain) this.gain.gain.value = this.muted ? 0 : v * v * 1.6; },
  /* MUTE is a gain of zero on the running audio - instant, nothing is closed and rebuilt - and the server is told to stop
     sending sound to this screen while it is silent.  Un-mute starts from fresh audio, never a burst of stale sound. */
  setMuted(m) {
    this.muted = !!m;
    this.r = this.w; this.buffering = true;
    this.setVolume(this.vol);
    if (!this.muted) this.wake();
  },
  avail() { return (this.w - this.r + this.ring.length) % this.ring.length; },
  push(pcm) {
    if (!this.on || this.muted) return;
    const ratio = this.ctx.sampleRate / 48000, N = this.ring.length;
    const n = Math.floor(pcm.length * ratio);
    for (let i = 0; i < n; i++) {
      this.ring[this.w] = pcm[Math.min(pcm.length - 1, Math.floor(i / ratio))] / 32768;
      this.w = (this.w + 1) % N;
    }
    if (this.avail() > this.ctx.sampleRate * 0.8) this.r = (this.w - Math.floor(this.ctx.sampleRate * 0.25) + N) % N; // too much lag
  },
  pull(out) {
    const N = this.ring.length;
    if (this.buffering && this.avail() < this.ctx.sampleRate * 0.15) { out.fill(0); return; }
    this.buffering = false;
    // sound drifting behind the picture (the radio's clock runs a hair faster than the sound card's): above 0.35 s of
    // buffer, quietly skip one sample in 100 until it is back down - inaudible, and the delay stays short (12 Dec)
    const catchUp = this.avail() > this.ctx.sampleRate * 0.35;
    for (let i = 0; i < out.length; i++) {
      if (this.r === this.w) { out.fill(0, i); this.buffering = true; return; }
      out[i] = this.ring[this.r]; this.r = (this.r + 1) % N;
      if (catchUp && i % 100 === 99 && this.r !== this.w) this.r = (this.r + 1) % N;
    }
  },
};
player.setVolume(knobs.vol.value / 100);
setInterval(() => { player.wake(); player.watch(); }, 1500);
try {                                                  // the sound card changed (headphones, HDMI monitor, USB speaker): reconnect
  let dcT = 0;
  navigator.mediaDevices.addEventListener("devicechange", () => { clearTimeout(dcT); dcT = setTimeout(() => player.restart("sound device changed"), 800); });
} catch (e) { /* no media devices API */ }
for (const ev of ["click", "keydown", "touchstart", "focus", "visibilitychange"]) window.addEventListener(ev, () => player.wake(), true);
/* "Quiet: APRS decoder is on" under the AUDIO key (Andy, 29 Dec): the key said AUDIO ON and nothing came out, because a data
   decoder silences its coded noise. Says so, with a button that turns that decoder off. Receivers and decoders that never
   make sound (L-band, ADS-B ...) say that instead, without the button: STD-C must not be stopped by a stray click. */
const QUIET_DECS = { data: "APRS", pager: "Pager", tetra: "TETRA", tetrapol: "TETRAPOL" };      // rx3.py / engine.py MUTE_WHEN_DECODING, less DSD (it plays the voices)
const SILENT_DECS = ["adsb", "goes", "metop", "meshsdr", "ism", "aero", "ais"];                  // engine.py: these work on the raw samples, no audio
function quietWhy() {
  if (!player.live() || !$("myAudio").checked) return null;                                      // MUTED says it already
  const id = window.RXID || "lband", x = window.RX3S || {}, st = typeof S !== "undefined" && S ? S : {};
  if (id !== "lband" && id !== "discone") return { text: "No sound here: this receiver is data only" };
  const dec = (id === "discone" ? x.decoder || (["adsb", "vdl2"].includes(x.mode) ? x.mode : "") : st.decoder) || "";
  if (QUIET_DECS[dec]) return st.mute_digital_audio === false ? null : { text: `Quiet: ${QUIET_DECS[dec]} decoder is on`, off: true };
  if ((id === "lband" && SILENT_DECS.includes(dec)) || (id === "discone" && ["adsb", "vdl2"].includes(dec))) return { text: "No sound here: this is data, not voice" };
  return null;
}
let quietKey = "";
function renderQuiet() {
  const w = quietWhy(), k = w ? w.text + (w.off ? "+" : "") : "", els = document.querySelectorAll(".quiet-msg");
  if (k === quietKey && [...els].every((e) => e.hidden === !w)) return;
  quietKey = k;
  els.forEach((e) => { e.hidden = !w; if (w) { e.querySelector("span").textContent = w.text; e.querySelector("button").hidden = !w.off; } });
}
document.addEventListener("click", (e) => { if (e.target.closest && e.target.closest(".quiet-msg button") && !explainOn) send({ cmd: "decoder", id: "" }); });
// The audio key says AUDIO ON while sound is playing; otherwise it reads MUTED and glows slowly red so it is obvious nothing is coming out.
function syncPwr() {
  const live = player.live();
  renderQuiet();
  $("pwrLed").classList.toggle("on", live);
  $("pwrBtn").classList.toggle("is-muted", !live);
  $("pwrTxt").textContent = live ? "AUDIO ON" : "MUTED";
  $("pwrBtn").title = live ? "Sound is playing on this screen - click to mute" : "No sound - click to switch the sound on";
}
// ONE switch for sound, used by the big AUDIO key and by the MUTE quick button: the first press starts the audio (browsers need a
// press for that), after that it mutes / un-mutes.  Pressing it can never leave the key saying MUTED while the sound is on, or the other way round.
function toggleSound() {
  if (soundTrying) { soundTrying = false; player.wake(); }   // pressed while the sound was starting by itself: that press means ON
  else if (!player.on) { player.muted = false; player.start(); player.setVolume(knobs.vol.value / 100); }
  else { const m = !player.muted; player.setMuted(m); if (!m) player.restart("unmute"); }   // switching the sound back on rebuilds it, so MUTED then AUDIO ON is a real reset
  syncPwr();
  if (typeof renderQuick === "function") renderQuick();
  send({ cmd: "audio", on: player.live() && $("myAudio").checked });
  if (PHONE_APP) { try { localStorage.setItem("andysdr_audio_off", player.live() ? "0" : "1"); } catch (e) {} }   // the app remembers a deliberate Audio off
  else { try { localStorage.setItem("andysdr_audio_on", player.live() ? "1" : "0"); } catch (e) {} }               // ... and this screen remembers ON (29 Dec)
}
/* AUDIO ON is remembered (Andy, 29 Dec: "i seem to have lost sound" three minutes after an update). Every restart opened
   the window MUTED. The sound now starts by itself if it was on when this screen was last used, always at START_VOL.
   The AndySDR window allows that (main.py); an ordinary browser may refuse until you click, and then the key must go on
   saying MUTED: it only says AUDIO ON once the sound engine really runs. */
let soundTrying = false;
function soundAuto() {
  let was = false; try { was = localStorage.getItem("andysdr_audio_on") === "1"; } catch (e) {}
  if (PHONE_APP || !was || player.on) return;
  soundTrying = true; player.muted = false;
  player.start(); player.setVolume(knobs.vol.value / 100);
  const t0 = performance.now();
  const look = () => {
    if (!soundTrying) return;                                  // the key was pressed meanwhile
    if (player.ctx && player.ctx.state === "running") {
      soundTrying = false; syncPwr();
      if (typeof renderQuick === "function") renderQuick();
      send({ cmd: "audio", on: $("myAudio").checked });
    } else if (performance.now() - t0 > 3000) {                // refused: as before, one press on the key starts it
      soundTrying = false; player.stop(); syncPwr();
    } else setTimeout(look, 100);
  };
  look();
}
$("pwrBtn").addEventListener("click", () => { if (!explainOn) toggleSound(); });
// The Android app is allowed to start sound without a tap, so it switches the sound on by itself every time it opens
// (unless Audio was switched off by hand last time) - before this, every launch started silent until Audio was pressed.
const PHONE_APP = /AndySDRRemote/.test(navigator.userAgent);
function phoneAudioAuto() {
  let off = false; try { off = localStorage.getItem("andysdr_audio_off") === "1"; } catch (e) {}
  if (!PHONE_APP || off || player.on) return;
  player.start(); player.setVolume(knobs.vol.value / 100);
  syncPwr();
  send({ cmd: "audio", on: $("myAudio").checked });
}
phoneAudioAuto();
soundAuto();
syncPwr();
// the Android app calls this each time it comes back to the front
window.andyResume = () => {
  player.wake();
  if (!ws || ws.readyState > 1) connect();
  else if (player.live() && $("myAudio").checked) send({ cmd: "audio", on: true });
};
$("myAudio").addEventListener("change", (e) => { send({ cmd: "audio", on: e.target.checked && player.live() }); renderQuiet(); });

/* ======================================================= spectrum + waterfall */
const specC = $("spec"), wfC = $("wf");
const sctx = specC.getContext("2d"), wctx = wfC.getContext("2d");
let palette = [];
let autoLo = null;
const WF_PALETTES = {
  // SDR++'s own default colours ("Classic", by Youssef Touil; SDR++ is GPL-3 like AndySDR), evenly spaced
  sdrpp: ["000020", "000030", "000050", "000091", "1E90FF", "FFFFFF", "FFFF00", "FE6D16", "FE6D16", "FF0000", "FF0000", "C60000", "9F0000", "750000", "4A0000"]
    .concat("4A0000").map((h, i, a) => [i / (a.length - 1), [0, 2, 4].map((k) => parseInt(h.slice(k, k + 2), 16))]),
  blue: [[0, [0, 0, 10]], [0.25, [10, 30, 120]], [0.5, [20, 120, 220]], [0.72, [60, 200, 235]], [0.88, [170, 235, 250]], [1, [255, 255, 255]]],
  rainbow: [[0, [0, 0, 8]], [0.25, [10, 30, 110]], [0.45, [0, 140, 200]], [0.62, [60, 210, 90]], [0.78, [250, 230, 60]], [0.9, [255, 70, 90]], [1, [255, 255, 255]]],
  emerald: [[0, [0, 6, 2]], [0.3, [0, 50, 25]], [0.55, [10, 140, 70]], [0.75, [60, 220, 130]], [0.9, [180, 255, 210]], [1, [255, 255, 255]]],
  ice: [[0, [0, 2, 10]], [0.3, [5, 30, 70]], [0.55, [0, 110, 150]], [0.75, [30, 210, 235]], [0.9, [190, 250, 255]], [1, [255, 255, 255]]],
  purple: [[0, [4, 0, 10]], [0.3, [40, 10, 90]], [0.55, [110, 40, 200]], [0.75, [190, 110, 250]], [0.9, [240, 200, 255]], [1, [255, 255, 255]]],
  magma: [[0, [0, 0, 4]], [0.3, [50, 10, 90]], [0.55, [160, 30, 110]], [0.75, [235, 70, 90]], [0.9, [255, 190, 200]], [1, [255, 255, 255]]],
  grey: [[0, [0, 0, 0]], [1, [255, 255, 255]]],
};
try {                                                  // 24 Dec, Andy: "make the waterfall the same as SDR++" - set once, still yours to change
  if (localStorage.getItem("andysdr.wf_like_sdrpp") !== "1") {
    localStorage.setItem("andysdr_wfpal", "sdrpp"); localStorage.setItem("andysdr.wfsmooth", "0"); localStorage.setItem("andysdr.wf_like_sdrpp", "1");
  }
} catch (e) { /* private window */ }
let palGen = 0;                                        // goes up when the colours change, so the waterfall is repainted
function makePalette() {
  palGen++;
  let pick = "auto";
  try { pick = localStorage.getItem("andysdr_wfpal") || "sdrpp"; } catch (e) { /* private window */ }
  if (!WF_PALETTES[pick]) {                           // "Match the style": each colour theme its own waterfall (12 Dec: all were blue)
    const th = document.body.dataset.theme || "andysdr";
    pick = { andysdr: "blue", graphite: "grey", crimson: "magma", midnight: "purple", arctic: "ice", mist: "emerald", softlight: "rainbow" }[th] || "blue";
  }
  const stops = WF_PALETTES[pick];
  palette = [];
  for (let i = 0; i < 256; i++) {
    const p = i / 255; let k = 0;
    while (k < stops.length - 2 && p > stops[k + 1][0]) k++;
    const [p0, c0] = stops[k], [p1, c1] = stops[k + 1], t = (p - p0) / (p1 - p0);
    palette.push(c0.map((v, j) => Math.round(v + (c1[j] - v) * t)));
  }
}
if ($("wfPal")) {
  try { $("wfPal").value = localStorage.getItem("andysdr_wfpal") || "sdrpp"; } catch (e) { /* */ }
  $("wfPal").onchange = () => { try { localStorage.setItem("andysdr_wfpal", $("wfPal").value); } catch (e) { /* */ } makePalette(); queueDraw(); };
}
makePalette();
function sizeCanvases() {
  const dpr = window.devicePixelRatio || 1;
  for (const c of [specC, wfC, $("bandmap")]) {
    if (!c.clientWidth) continue;
    const w = Math.floor(c.clientWidth * dpr), h = Math.floor(c.clientHeight * dpr);
    if (c.width !== w || c.height !== h) {
      c.width = w; c.height = h;                        // the waterfall is repainted from its stored rows at the next draw
    }
  }
}
window.addEventListener("resize", sizeCanvases);
if (window.ResizeObserver) { const ro = new ResizeObserver(() => sizeCanvases()); ro.observe(wfC); ro.observe(specC); }   // the waterfall can change size with the layout
sizeCanvases();

// ---- adjustable spectrum / waterfall size ----
(function () {
  const sel = $("wfSize"), bar = $("splitter");
  if (!sel || !bar) return;
  let specH = +(localStorage.getItem("andysdr_specsize") || 0), wfH = +(localStorage.getItem("andysdr_wfsize") || 0);
  const apply = (save = true) => {
    const b = document.body;
    b.classList.toggle("sz-spec", specH > 0); b.classList.toggle("sz-wf", wfH > 0);
    if (specH > 0) b.style.setProperty("--user-spec", specH + "px");
    if (wfH > 0) b.style.setProperty("--user-wf", wfH + "px");
    sel.value = [...sel.options].some((o) => +o.value === wfH) ? String(wfH) : "0";
    if (!wfH) sel.value = "0";
    if (save) { localStorage.setItem("andysdr_specsize", specH); localStorage.setItem("andysdr_wfsize", wfH); }
    setTimeout(() => { sizeCanvases(); window.dispatchEvent(new Event("resize")); }, 20);
  };
  sel.onchange = () => { wfH = +sel.value; apply(); };
  $("sizeReset").onclick = () => { specH = 0; wfH = 0; apply(); };
  bar.ondblclick = $("sizeReset").onclick;
  // each box has its own handle: the bar between them sizes the spectrum, the bar under the waterfall sizes the waterfall
  const specNow = () => Math.round(specC.clientHeight - (parseFloat(getComputedStyle(document.body).getPropertyValue("--bp-strip")) || 30));
  const drag = (handle, which) => handle.addEventListener("pointerdown", (e) => {
    e.preventDefault(); handle.setPointerCapture(e.pointerId); handle.classList.add("drag");
    const y0 = e.clientY, s0 = specNow(), w0 = wfC.clientHeight;
    if (!specH) specH = s0; if (!wfH) wfH = w0;                      // freeze the other box so only the one you drag changes
    const move = (ev) => {
      const dy = ev.clientY - y0;
      if (which === "spec") specH = Math.min(1400, Math.max(80, Math.round(s0 + dy)));
      else wfH = Math.min(1600, Math.max(80, Math.round(w0 + dy)));
      apply(false);
    };
    const up = () => { handle.classList.remove("drag"); handle.removeEventListener("pointermove", move); handle.removeEventListener("pointerup", up); handle.removeEventListener("pointercancel", up); apply(true); };
    handle.addEventListener("pointermove", move); handle.addEventListener("pointerup", up); handle.addEventListener("pointercancel", up);
  });
  drag(bar, "spec");
  const bar2 = $("splitter2");
  if (bar2) { drag(bar2, "wf"); bar2.ondblclick = $("sizeReset").onclick; }
  apply(false);
})();

/* ---- zoom / pan: the view is a window (viewC centre, fs/zoom wide) into the received span ---- */
let zoom = 1, viewC = null, follow = true;      // follow = view stays centred on the tuned frequency while zoomed
let smooth = null, frameEma = 60, lastFrameT = 0, drawQueued = false;
function viewOf(sp) {
  const span = sp.fs / zoom;
  let c = follow || viewC === null ? sp.freq : viewC;
  const lo = sp.center - sp.fs / 2 + span / 2, hi = sp.center + sp.fs / 2 - span / 2;
  c = Math.min(hi, Math.max(lo, c));            // never look outside what the receiver is actually capturing
  return { f0: c - span / 2, span, c };
}
function setZoom(z, anchorFrac) {
  if (!spec) { zoom = z; return; }
  const v = viewOf(spec), fa = v.f0 + v.span * (anchorFrac ?? 0.5);       // keep the frequency under the pointer still
  zoom = Math.min(32, Math.max(1, z));
  const span = spec.fs / zoom;
  viewC = fa - span * ((anchorFrac ?? 0.5) - 0.5); follow = zoom === 1 ? true : false;
  if (anchorFrac === undefined && S.freq) { viewC = S.freq; follow = true; }
  syncZoomUi(); queueDraw();
}
function panView(frac) {
  if (!spec || zoom === 1) return;
  const v = viewOf(spec); viewC = v.c + frac * v.span; follow = false; syncZoomUi(); queueDraw();
}
function syncZoomUi() {
  $("zoomTxt").textContent = zoom === 1 ? "Full" : zoom.toFixed(zoom < 10 ? 1 : 0) + "×";
  $("zoomFollow").checked = follow;
}
$("zoomIn").onclick = () => setZoom(zoom * 1.6);
$("zoomOut").onclick = () => setZoom(zoom / 1.6);
$("zoomFit").onclick = () => { zoom = 1; follow = true; viewC = null; syncZoomUi(); queueDraw(); };
$("centreBtn").onclick = () => {                      // the tuning goes onto the nearest signal, on the receiver you are looking at
  if (freqLocked) { toast("Frequency locked — tap 🔓 LOCK to unlock", "info"); return; }
  const id = window.RXID || "lband";
  send({ main: true, cmd: "centre", rx: id === "discone" ? "discone" : "main" });
};
$("zoomFollow").onchange = (e) => { follow = e.target.checked; if (!follow && spec) viewC = viewOf(spec).c; queueDraw(); };

const WF_NORMAL = { a: -130, b: 120 / 255 }, WF_FINE = { a: -170, b: 170 / 255 };     // byte v of a row = a + b*v dB
function wfFineBins() {                                 // SDR++ detail on this PC; less over the network, least on a phone
  if (document.body.classList.contains("phone")) return 4096;
  return /^(localhost|127\.|\[::1\])/.test(location.hostname) ? 65536 : 16384;
}
function wfAskFine() { send({ cmd: "wf_fine", bins: wfFineBins() }); }     // after every connect: the server forgets
window.wfAskFine = wfAskFine;
function onSpectrum(center, fs, freq, data, fine) {
  const n = data.length, now = performance.now();
  if (lastFrameT) frameEma = frameEma * 0.9 + Math.min(60, Math.max(2, 1000 / Math.max(1, now - lastFrameT))) * 0.1;
  lastFrameT = now;
  // light temporal smoothing so the trace and waterfall flow instead of flicker
  if (!smooth || smooth.length !== n) smooth = Float32Array.from(data);
  else for (let i = 0; i < n; i++) smooth[i] += (data[i] - smooth[i]) * 0.55;
  // data: the averaged row the meters and "centre on signal" measure. fine: the full-detail, unaveraged row that is drawn
  const draw = fine && fine.length ? { d: fine, ...WF_FINE } : { d: Uint8Array.from(smooth), ...WF_NORMAL };
  if (PEAK) peakAdd(center, fs, draw.d);
  spec = { center, fs, freq, data: smooth, draw };
  wfQueue.push({ center, fs, data: draw.d, a: draw.a, b: draw.b });
  if (wfQueue.length > WF_QMAX) wfQueue.splice(0, wfQueue.length - WF_QMAX);
  if (!scopeLoop) scopeLoop = requestAnimationFrame(scopeTick);   // drawing runs on the display clock, not when data happens to arrive
}
/* Peak-hold line (Andy, 23 Dec): the strongest level seen at each point since you came to this part of the band, so a
   burst you missed stays on screen. Taken from the raw spectrum, before the smoothing that softens short bursts. */
let PEAK = (() => { try { return localStorage.getItem("andysdr.peakhold") === "1"; } catch (e) { return false; } })();
let peakD = null, peakAt = null;
function peakClear() { peakD = null; queueDraw(); }
function peakAdd(center, fs, data) {
  const n = data.length, rx = window.RXID || "lband", was = peakAt;
  peakAt = { center, fs, n, rx };
  if (!peakD || !was || was.fs !== fs || was.n !== n || was.rx !== rx) { peakD = Float32Array.from(data); return; }
  if (was.center !== center) {                         // the radio moved along: keep the peaks that are still in view, in their place
    const sh = Math.round((center - was.center) / (fs / n)), old = peakD; peakD = new Float32Array(n);
    for (let i = Math.max(0, -sh); i < Math.min(n, n - sh); i++) peakD[i] = old[i + sh];
    const err = (center - was.center) - sh * fs / n; peakAt.center = center - err;     // carry what is left of a bin, so small steps add up
  }
  for (let i = 0; i < n; i++) if (data[i] > peakD[i]) peakD[i] = data[i];
}
if ($("peakOn")) {
  const show = () => { $("peakOn").checked = PEAK; $("peakClr").hidden = !PEAK; };
  $("peakOn").onchange = () => { PEAK = $("peakOn").checked; peakClear(); show(); try { localStorage.setItem("andysdr.peakhold", PEAK ? "1" : "0"); } catch (e) { /* private */ } };
  $("peakClr").onclick = peakClear; show();
}
let scopeLoop = 0, scopeLastDraw = 0;
function scopeTick(ts) {
  scopeLoop = requestAnimationFrame(scopeTick);
  // every display frame (60 fps on most screens): the waterfall scrolls a little each frame instead of jumping when
  // a batch of rows arrives. "Smooth waterfall" off in the scope settings goes back to ~30 fps.
  if (!WF_SMOOTH && ts - scopeLastDraw < 30) return;
  scopeLastDraw = ts; drawScope(ts);
}
function queueDraw() { if (!drawQueued && spec) { drawQueued = true; requestAnimationFrame(drawScope); } }
// spectrum columns: interpolate between bins when zoomed in, take the peak when several bins share a pixel
function scopeCols(data, center, fs, W, f0, span, sc = WF_NORMAL) {
  const n = data.length, binHz = fs / n, fLo = center - fs / 2;
  const col = new Float32Array(W);
  for (let x = 0; x < W; x++) {
    const fa = f0 + x / W * span, fb = f0 + (x + 1) / W * span;
    const ba = (fa - fLo) / binHz, bb = (fb - fLo) / binHz;
    let m;
    if (bb - ba > 1) { m = 0; for (let i = Math.max(0, Math.floor(ba)); i <= Math.min(n - 1, Math.floor(bb)); i++) if (data[i] > m) m = data[i]; }
    else { const bc = (ba + bb) / 2 - 0.5, i0 = Math.min(n - 1, Math.max(0, Math.floor(bc))), i1 = Math.min(n - 1, i0 + 1), t = Math.min(1, Math.max(0, bc - i0)); m = data[i0] * (1 - t) + data[i1] * t; }
    col[x] = sc.a + m * sc.b;
  }
  return col;
}
// waterfall: every spectrum that arrives becomes a row, kept in a queue until it is drawn - so the waterfall never
// has a gap when the window is moved, covered, minimised or another tab is open (the queue is drawn when it can be)
const wfQueue = [], WF_QMAX = 3000;
let wfDrainT = 0;
// Smooth waterfall: the rows that arrive (10-25 a second, often in bursts) are spread evenly over the display frames,
// with in-between rows blended from their neighbours, so the picture glides at the screen's own rate instead of
// stepping. If it falls behind (a busy moment, a hidden window) it catches up rather than lagging.
let WF_SMOOTH = (() => { try { return localStorage.getItem("andysdr.wfsmooth") === "1"; } catch (e) { return false; } })();
const WF_OUT = 60;                                   // display rows a second when smooth
let wfPrev = null, wfOut = [], wfBudget = 0, wfLastT = 0;
function wfPace(now) {
  // turn the arriving rows into an even stream of display rows: each arriving row becomes k rows blended from the
  // row before it, k = display rate / arrival rate
  const rate = Math.max(2, Math.min(60, frameEma || 10)), k = Math.max(1, Math.min(8, Math.round(WF_OUT / rate)));
  while (wfQueue.length) {
    const r = wfQueue.shift();
    if (wfPrev && wfPrev.data.length === r.data.length && wfPrev.center === r.center && wfPrev.fs === r.fs && wfPrev.a === r.a && k > 1) {
      for (let i = 1; i <= k; i++) wfOut.push({ a: wfPrev, b: r, t: i / k });
    } else wfOut.push({ a: r, b: r, t: 1 });
    wfPrev = r;
  }
  const dt = wfLastT ? Math.min(0.25, (now - wfLastT) / 1000) : 0; wfLastT = now;
  wfBudget += dt * k * rate;
  let n = Math.floor(wfBudget); wfBudget -= n;
  const behind = wfOut.length - k * rate * 0.35;       // more than ~a third of a second queued: catch up
  if (behind > 0) n += Math.ceil(behind / 6);
  n = Math.min(n, wfOut.length);
  const rows = wfOut.splice(0, n).map((o) => {
    if (o.t >= 1 || o.a === o.b) return o.b;
    const a = o.a.data, b = o.b.data, d = new Uint8Array(b.length), t = o.t;
    for (let i = 0; i < b.length; i++) d[i] = a[i] + (b[i] - a[i]) * t;
    return { center: o.b.center, fs: o.b.fs, data: d, a: o.b.a, b: o.b.b };
  });
  return rows;
}
/* Every row is kept as it arrived (like SDR++), so zooming, panning, tuning, new Max / Min levels or new colours repaint
   the whole waterfall instead of wiping it. A row stays at its own frequencies when the radio moves along the band. */
const WF_COARSE = 8192;
let wfRows = [], wfImg = null, wfKey = "", wfColKey = "";
function wfReset() { wfQueue.length = 0; wfOut.length = 0; wfPrev = null; wfRows = []; wfKey = ""; peakD = null; }
function wfRowCols(r, W, f0, span) {                    // one stored row -> a byte per screen column, the strongest bin in each
  let d = r.data;
  if (d.length > WF_COARSE && span / r.fs * WF_COARSE >= W * 1.5) {        // zoomed out: a smaller copy is enough, and 8x quicker
    if (!r.small) {
      const g = d.length / WF_COARSE, q = r.small = new Uint8Array(WF_COARSE);
      for (let i = 0, k = 0; i < WF_COARSE; i++) { let m = 0; for (let e = k + g; k < e; k++) if (d[k] > m) m = d[k]; q[i] = m; }
    }
    d = r.small;
  }
  const n = d.length, out = new Uint8Array(W), step = span / W / (r.fs / n);
  let p = (f0 - (r.center - r.fs / 2)) / (r.fs / n);
  for (let x = 0; x < W; x++, p += step) {
    if (p + step <= 0 || p >= n) continue;              // outside what the radio was receiving then
    let m = 0;
    if (step > 1) { for (let i = Math.max(0, Math.floor(p)), e = Math.min(n - 1, Math.floor(p + step)); i <= e; i++) if (d[i] > m) m = d[i]; }
    else { const c = p + step / 2 - 0.5, i0 = Math.min(n - 1, Math.max(0, Math.floor(c))), i1 = Math.min(n - 1, i0 + 1), t = Math.min(1, Math.max(0, c - i0)); m = d[i0] * (1 - t) + d[i1] * t; }
    out[x] = m;
  }
  return out;
}
const wfLuts = new Map();
function wfLut(r, lo, hi) {                              // byte -> screen colour, for this row's scale and the levels now
  const k = r.a + "|" + r.b; let t = wfLuts.get(k);
  if (!t) {
    t = new Uint32Array(256);
    for (let v = 0; v < 256; v++) {
      const c = palette[Math.max(0, Math.min(255, Math.round((r.a + v * r.b - lo) / (hi - lo) * 255)))];
      t[v] = 0xff000000 | (c[2] << 16) | (c[1] << 8) | c[0];
    }
    wfLuts.set(k, t);
  }
  return t;
}
function wfDrain(fromTimer) {
  const now = performance.now();
  wfDrainT = now;
  if (!spec) return;
  let rows;
  if (WF_SMOOTH && !fromTimer) rows = wfPace(now);
  else {
    if (wfOut.length) { wfQueue.unshift(...wfOut.splice(0).filter((o) => o.t >= 1).map((o) => o.b)); wfPrev = null; }   // window hidden: no blending
    rows = wfQueue.splice(0);
  }
  const W = wfC.width, WH = wfC.height; if (!W || !WH) { if (rows.length) wfRows = wfRows.concat(rows).slice(-300); return; }
  const dpr = window.devicePixelRatio || 1, per = WF_SMOOTH ? 1 : Math.max(1, Math.round(dpr)), fit = Math.ceil(WH / per);
  const lo = +$("scopeLo").value, hi = Math.max(lo + 10, +$("scopeHi").value), V = viewOf(spec), f0 = V.f0, span = V.span;
  for (const r of rows) wfRows.push(r);
  if (wfRows.length > fit) wfRows.splice(0, wfRows.length - fit);         // scrolled off the bottom
  const viewKey = [Math.round(f0), Math.round(span), W].join(), colKey = [lo, hi, palGen].join(), key = [viewKey, WH, per].join();
  const all = key !== wfKey || colKey !== wfColKey;
  if (!all && !rows.length) return;
  if (colKey !== wfColKey) wfLuts.clear();
  wfKey = key; wfColKey = colKey;
  const fresh = all ? wfRows : wfRows.slice(-Math.min(rows.length, wfRows.length)), n = fresh.length, h = all ? WH : Math.min(WH, n * per);
  if (!wfImg || wfImg.width !== W || wfImg.height !== WH) wfImg = wctx.createImageData(W, WH);
  const px = new Uint32Array(wfImg.data.buffer);
  if (all) px.fill(0xff000000);
  for (let j = 0; j < n; j++) {
    const r = fresh[n - 1 - j], y0 = j * per;            // newest row at the top
    if (y0 >= WH) break;
    if (r.vk !== viewKey) { r.cols = wfRowCols(r, W, f0, span); r.vk = viewKey; }
    const t = wfLut(r, lo, hi), c = r.cols, o = y0 * W;
    for (let x = 0; x < W; x++) px[o + x] = t[c[x]];
    for (let q = 1; q < per && y0 + q < WH; q++) px.copyWithin(o + q * W, o, o + W);
  }
  if (!all && h < WH) wctx.drawImage(wfC, 0, 0, W, WH - h, 0, h, W, WH - h);
  wctx.putImageData(wfImg, 0, 0, 0, 0, W, h);
}
setInterval(() => { if (performance.now() - wfDrainT > 120) wfDrain(true); }, 120);
// Phones suspend the page when you switch apps or the screen sleeps. The draw loop's pending frame can be dropped and
// the websocket can be left looking open but dead, so the waterfall and signal meter sat frozen until a reload.
// Coming back into view restarts the draw loop and checks the link; a watchdog catches a link that dies in view.
document.addEventListener("visibilitychange", () => {
  if (document.hidden) return;
  wfLastT = 0; wfBudget = 0;                                    // no catch-up burst after the pause
  if (scopeLoop) cancelAnimationFrame(scopeLoop);
  scopeLoop = requestAnimationFrame(scopeTick);                 // the old frame may have been dropped while hidden
  if (!ws || ws.readyState > 1) { reconnectNow(); return; }     // closed while away: reconnect now, not on a throttled timer
  const seen = wsLastMsg = performance.now();
  try { send({ cmd: "receivers" }); } catch (e) { /* not connected */ }   // a live link answers at once
  setTimeout(() => { if (!document.hidden && $("loginModal").hidden && wsLastMsg === seen) reconnectNow(); }, 3000);   // no answer: it was dead
});
setInterval(() => {
  if (document.hidden || !$("loginModal").hidden) return;       // a hidden page is expected to be quiet; so is one waiting for the password
  if (ws && ws.readyState === 1 && performance.now() - wsLastMsg > 8000) reconnectNow();   // open but silent 8 s (the 3 s receivers poll always gets an answer)
}, 2000);
if ($("wfSmooth")) {
  $("wfSmooth").checked = WF_SMOOTH;
  $("wfSmooth").onchange = () => { WF_SMOOTH = $("wfSmooth").checked; wfOut.length = 0; wfPrev = null; wfRows = []; try { localStorage.setItem("andysdr.wfsmooth", WF_SMOOTH ? "1" : "0"); } catch (e) { /* private */ } };
}   // keep the waterfall drawing whenever the rAF draw loop has stalled - not just when minimised (document.hidden) but also when the window is simply unfocused/occluded, which the embedded webview throttles rAF for. The >120ms guard means this only fires when the main loop has actually stalled, so there is no double-draw/tearing while the window is active (rAF keeps wfDrainT fresh).
function scopeIdle() {                               // nothing to draw yet for the receiver in view: say so instead of a stale trace
  if (spec) return;
  const r = rxView(), name = RX_NAMES[window.RXID || "lband"] || "This receiver";
  for (const c of [specC, wfC]) { const g = c.getContext("2d"); g.fillStyle = "#06080c"; g.fillRect(0, 0, c.width, c.height); }
  const g = specC.getContext("2d"), dpr = window.devicePixelRatio || 1;
  if (r && r.error && !r.running) {                  // a dead receiver says why. The discone said "ADS-B is working" while its dongle would not open (29 Dec)
    g.textAlign = "center"; g.fillStyle = "#ff9d9d"; g.font = `600 ${Math.round(14 * dpr)}px sans-serif`;
    const lh = 20 * dpr, wide = specC.width * 0.9, lines = [], mid = specC.width / 2;
    let ln = ""; g.fillText(`${name.split(" ")[0]} is not running`, mid, Math.max(lh, specC.height / 2 - 2 * lh));
    g.fillStyle = "#c3c9d6"; g.font = `${Math.round(13 * dpr)}px sans-serif`;
    for (const w of (r.error + ". AndySDR tries again every minute.").split(" ")) { if (g.measureText(ln + " " + w).width > wide && ln) { lines.push(ln); ln = w; } else ln = ln ? ln + " " + w : w; }
    lines.concat(ln).forEach((t, i) => g.fillText(t, mid, Math.max(lh, specC.height / 2 - 2 * lh) + (i + 1.4) * lh));
    g.textAlign = "start"; return;
  }
  g.fillStyle = "#8a93a6"; g.textAlign = "center"; g.font = `${Math.round(13 * dpr)}px sans-serif`;
  if (/ads-?b/i.test(`${name} ${r && r.doing ? r.doing : ""}`)) {   // ADS-B decodes the aircraft straight from the radio: it never draws a spectrum, and that is normal
    g.fillText("ADS-B is working – it has no spectrum or waterfall.", specC.width / 2, specC.height / 2 - 9 * dpr);
    g.fillText("Aircraft are on the Aircraft tab. Pick another receiver for a spectrum.", specC.width / 2, specC.height / 2 + 12 * dpr);
  } else g.fillText(`${name}: ${r && r.doing ? r.doing : "idle"} – no spectrum to show yet`, specC.width / 2, specC.height / 2);
  g.textAlign = "start";
}
let scopeWas = "";
function scopeDead() {                               // the receiver in view stopped, changed its reason, or came back: no stale picture, no stale reason
  const r = rxView(), k = r && r.error && !r.running ? r.id + r.error : "";
  if (k === scopeWas) return;
  scopeWas = k;
  if (k) spec = null;
  scopeIdle();
}
setTimeout(scopeIdle, 2500);                          // the page opened on a receiver that is idle
function drawScope(ts) {
  drawQueued = false;
  if (!spec) return;
  const { center, fs } = spec, data = spec.draw.d;
  const freq = vfoPend(spec.freq);
  const W = specC.width, H = specC.height, dpr = window.devicePixelRatio || 1;
  const n = data.length, V = viewOf(spec), f0 = V.f0, span = V.span;
  const col = scopeCols(data, center, fs, W, f0, span, spec.draw);
  if ($("scopeAuto").checked && W) {                     // from the noise as it is drawn: a fine row's floor depends on the zoom
    const floor = Float32Array.from(col).sort()[W >> 1];
    autoLo = autoLo === null ? floor - 12 : autoLo * 0.95 + (floor - 12) * 0.05;
    if (Math.abs(autoLo - +$("scopeLo").value) > 1 || +$("scopeHi").value !== +$("scopeLo").value + 70) {     // whole steps only, so the picture does not shimmer
      $("scopeLo").value = Math.round(autoLo); $("scopeHi").value = +$("scopeLo").value + 70;
    }
  }
  const lo = +$("scopeLo").value, hi = Math.max(lo + 10, +$("scopeHi").value);
  const css = getComputedStyle(document.body);
  sctx.fillStyle = "#07090b"; sctx.fillRect(0, 0, W, H);
  // axis labels: 14 px bold, bright, on a dark backing, drawn after the trace so it never covers them. They were 11 px
  // at 45 % white under the trace fill - too small and faint to read (12 Dec)
  sctx.strokeStyle = "rgba(255,255,255,0.08)"; sctx.lineWidth = 1;
  const axisLabels = [];
  for (let db = Math.ceil(lo / 10) * 10; db <= hi; db += 10) {
    const y = H - (db - lo) / (hi - lo) * H;
    sctx.beginPath(); sctx.moveTo(0, y); sctx.lineTo(W, y); sctx.stroke();
    if (y > 18 * dpr && y < H - 30 * dpr) axisLabels.push([db + "", 4 * dpr, y, 15]);
  }
  const nice = [1e3, 2.5e3, 5e3, 10e3, 25e3, 50e3, 100e3, 200e3, 250e3, 500e3, 1e6, 2e6].find((s) => span / s <= Math.max(3, Math.min(12, W / (170 * dpr)))) || 2e6;
  for (let f = Math.ceil(f0 / nice) * nice; f < f0 + span; f += nice) {
    const x = (f - f0) / span * W;
    sctx.beginPath(); sctx.moveTo(x, 0); sctx.lineTo(x, H); sctx.stroke();
    if (x > 40 * dpr) axisLabels.push([fmtMHz(f, nice < 1e5 ? 4 : 2), x + 3 * dpr, H - 5 * dpr, 22]);   // twice the old 11 px (Andy, 12 Dec)
  }
  if (PEAK && peakD && peakD.length === n) {           // the strongest level seen since you tuned here, behind the live trace
    const pk = scopeCols(peakD, center, fs, W, f0, span, spec.draw);
    sctx.beginPath();
    for (let x = 0; x < W; x++) { const yy = H - (pk[x] - lo) / (hi - lo) * H; x ? sctx.lineTo(x, yy) : sctx.moveTo(x, yy); }
    sctx.strokeStyle = "rgba(190,160,255,0.9)"; sctx.lineWidth = 1.2 * dpr; sctx.stroke();
  }
  // the filter of the receiver you view: it always drew the RSP2's, so changing the discone's BW changed nothing on screen (13 Dec)
  const flt = filterNow();
  const xf = (vfoGlide(freq, span) - f0) / span * W, xl = xf + flt.lo / span * W, xr = xf + flt.hi / span * W;
  sctx.fillStyle = "rgba(255,60,60,0.16)"; sctx.fillRect(xl, 0, xr - xl, H);
  if (fltHot && flt.can) {                              // an edge you are pointing at or pulling
    sctx.fillStyle = "rgba(255,150,150,0.95)";
    if (flt.lo < -200) sctx.fillRect(xl - dpr, 0, 2 * dpr, H);
    if (flt.hi > 200) sctx.fillRect(xr - dpr, 0, 2 * dpr, H);
  }
  const y = (v) => H - (v - lo) / (hi - lo) * H;
  sctx.beginPath(); sctx.moveTo(0, H);
  for (let x = 0; x < W; x++) sctx.lineTo(x, y(col[x]));
  sctx.lineTo(W, H); sctx.closePath();
  sctx.fillStyle = css.getPropertyValue("--scope-fill"); sctx.fill();
  sctx.beginPath();
  for (let x = 0; x < W; x++) x ? sctx.lineTo(x, y(col[x])) : sctx.moveTo(x, y(col[x]));
  sctx.strokeStyle = css.getPropertyValue("--scope-line"); sctx.lineWidth = 1.2 * dpr; sctx.stroke();
  sctx.textBaseline = "alphabetic";
  for (const [t, x, yb, px] of axisLabels) {
    sctx.font = `bold ${px * dpr}px Consolas, monospace`;
    const tw = sctx.measureText(t).width;
    sctx.fillStyle = "rgba(7,9,11,0.72)"; sctx.fillRect(x - 2 * dpr, yb - (px - 1) * dpr, tw + 4 * dpr, (px + 3) * dpr);
    sctx.fillStyle = "rgba(235,242,250,0.95)"; sctx.fillText(t, x, yb);
  }
  const stripH = drawBandStrip(sctx, f0, span, W, dpr);
  if (xf >= 0 && xf <= W) {
    sctx.strokeStyle = "#ff4040"; sctx.lineWidth = 1.5 * dpr; sctx.beginPath(); sctx.moveTo(xf, stripH); sctx.lineTo(xf, H); sctx.stroke();
    drawVfoFlag(sctx, xf, stripH, W, freq, dpr);
  }
  if (fltDrag) {
    const t = "Filter " + fmtBw(flt.w); sctx.font = `bold ${15 * dpr}px Consolas, monospace`;
    const tw = sctx.measureText(t).width, tx = Math.max(4 * dpr, Math.min(W - tw - 10 * dpr, xr + 8 * dpr)), ty = stripH + 52 * dpr;
    sctx.fillStyle = "rgba(7,9,11,0.85)"; sctx.fillRect(tx - 5 * dpr, ty - 16 * dpr, tw + 10 * dpr, 23 * dpr);
    sctx.fillStyle = "#fff"; sctx.fillText(t, tx, ty);
  }
  wfDrain();
  if (xf >= 0 && xf <= W) { wctx.fillStyle = "rgba(255,64,64,0.8)"; wctx.fillRect(xf - dpr / 2, 0, dpr, 3); }
  $("scopeInfo").textContent = `centre ${fmtMHz(V.c, 4)} MHz · view ${(span / 1e6).toFixed(span < 1e6 ? 3 : 2)} MHz of ${(fs / 1e6).toFixed(2)} · tuned ${fmtMHz(freq, 5)}`;
  drawBandMap();
}
/* Drag the filter edges (Andy, 23 Dec: like SDR++). lo / hi are the filter's edges either side of the tuned frequency,
   w its whole width. SSB listens on one side only (150 Hz up), so only its far edge can be pulled. */
let fltWant = null, fltHot = false, fltDrag = null;
function filterNow() {
  const vid = window.RXID || "lband", dis = vid === "discone" && window.RX3S && RX3S.manual, m = vfoMode();
  let w = vid === "lband" ? (+S.bw || 2 * (MODE_BW[S.mode] || 6000))
    : vid === "stdc" ? (window.RX4S && +RX4S.bw ? +RX4S.bw : 3000)       // the L-band receiver: the filter you chose, else about 3 kHz (STD-C)
    : (dis && +RX3S.m_bw ? +RX3S.m_bw : 2 * (MODE_BW[m] || 6000));
  if (fltWant && (fltWant.rx !== vid || fltWant.m !== m || (!fltDrag && performance.now() - fltWant.t > VFO_HOLD_MS))) fltWant = null;
  if (fltWant) w = fltWant.w;                           // your width at once, while the radio catches up
  const can = (vid === "lband" || dis) && m !== "WFM";
  if (m === "USB") return { lo: 150, hi: 150 + w, w, can };
  if (m === "LSB") return { lo: -150 - w, hi: -150, w, can };
  return { lo: -w / 2, hi: w / 2, w, can };
}
function filterEdge(e) {                                // is the pointer on an edge that can be pulled?
  if (!spec || explainOn) return false;
  const F = filterNow(); if (!F.can) return false;
  const r = specC.getBoundingClientRect(), V = viewOf(spec), px = r.width / V.span, x0 = r.left + (vfoPend(spec.freq) - V.f0) * px;
  const touch = e.pointerType === "touch", far = Math.max(-F.lo, F.hi) * px, out = touch ? 18 : 6, inn = Math.min(out, far / 2);
  if (far < (touch ? 14 : 9)) return false;            // too thin to aim at: zoom in first; dragging still tunes
  const near = (h, sign) => { const d = (e.clientX - x0) * sign - Math.abs(h) * px; return d <= out && d >= -inn; };
  return (F.hi > 200 && near(F.hi, 1)) || (F.lo < -200 && near(F.lo, -1));
}
function filterPull(e) {
  if (!fltDrag.moved && Math.abs(e.clientX - fltDrag.x) < 4) return;     // a plain click there still tunes
  fltDrag.moved = true;
  const r = specC.getBoundingClientRect(), V = viewOf(spec), m = vfoMode();
  const off = Math.abs(V.f0 + (e.clientX - r.left) / r.width * V.span - vfoPend(spec.freq));
  let w = m === "USB" || m === "LSB" ? off - 150 : off * 2;
  const g = w >= 5000 ? 500 : w >= 1000 ? 100 : 50, least = m === "CW" ? 50 : m === "USB" || m === "LSB" ? 500 : 2000;
  w = Math.max(least, Math.min(44000, Math.round(w / g) * g));           // 44 kHz is the most the channel filter can do
  fltWant = { w, rx: window.RXID || "lband", m, t: performance.now() };
  if (w !== fltDrag.last && fltWant.t - fltDrag.sent > 100) { fltDrag.sent = fltWant.t; fltDrag.last = w; send({ cmd: "bandwidth", bw: w, auto: false }); }
  queueDraw();
}
function filterDrop() {
  if (fltWant && fltWant.w !== fltDrag.last) send({ cmd: "bandwidth", bw: fltWant.w, auto: false });
  if (fltWant) fltWant.t = performance.now();
  fltDrag = null; fltHot = false; queueDraw();
}
function scopeFreq(e, c) {
  if (!spec) return null;
  const r = c.getBoundingClientRect(), V = viewOf(spec);
  const f = V.f0 + ((e.clientX - r.left) / r.width) * V.span;
  // the step of the receiver you are looking at: clicking the discone's waterfall used the RSP2's step (100 Hz on HF),
  // so it tuned 165.0931 instead of the 165.0875 channel next to it (12 Dec)
  const st = exactStep((typeof viewStep === "function" && viewStep()) || S.step || 12500);
  return Math.round(Math.round(f / st) * st);
}
["scopeLo", "scopeHi"].forEach((id) => $(id).addEventListener("input", () => ($("scopeAuto").checked = false)));
/* ----- side strip: Zoom / Max / Min sliders beside the spectrum and waterfall, like SDR++ (13 Dec) ----- */
(function sideStrip() {
  const side = $("scopeSide"); if (!side) return;
  const sec = specC.parentElement; if (getComputedStyle(sec).position === "static") sec.style.position = "relative";
  document.body.classList.add("has-side");
  const place = () => {                                   // span the spectrum and waterfall, whatever their sizes
    const top = specC.offsetTop, bot = wfC.offsetTop + wfC.offsetHeight;
    if (!wfC.offsetHeight) { side.style.display = "none"; return; }
    side.style.display = ""; side.style.top = (top + 4) + "px"; side.style.height = Math.max(120, bot - top - 8) + "px";
    side.style.left = (wfC.offsetLeft + wfC.offsetWidth + 8) + "px";       // in the gutter beside the waterfall, not over it
  };
  window.addEventListener("resize", place);
  if (window.ResizeObserver) { const ro = new ResizeObserver(place); ro.observe(wfC); ro.observe(specC); }
  setTimeout(place, 300);
  const save = () => { try { localStorage.setItem("andysdr_scope_lv", JSON.stringify({ auto: $("scopeAuto").checked, lo: +$("scopeLo").value, hi: +$("scopeHi").value })); } catch (e) { /* */ } };
  try {                                                     // your levels come back after a restart
    const v = JSON.parse(localStorage.getItem("andysdr_scope_lv") || "null");
    if (v && !v.auto) { $("scopeAuto").checked = false; $("scopeLo").value = v.lo; $("scopeHi").value = v.hi; }
  } catch (e) { /* */ }
  const sync = () => {
    if (document.activeElement !== $("sideMax")) $("sideMax").value = $("scopeHi").value;
    if (document.activeElement !== $("sideMin")) $("sideMin").value = $("scopeLo").value;
    if (document.activeElement !== $("sideZoom")) $("sideZoom").value = Math.round(Math.log(Math.max(1, zoom)) / Math.log(32) * 100);
    $("sideAuto").classList.toggle("on", $("scopeAuto").checked);
  };
  setInterval(sync, 400); sync();
  $("sideMax").addEventListener("input", () => {
    $("scopeAuto").checked = false;
    $("scopeHi").value = Math.max(+$("sideMax").value, +$("scopeLo").value + 10); save(); queueDraw(); sync();
  });
  $("sideMin").addEventListener("input", () => {
    $("scopeAuto").checked = false;
    $("scopeLo").value = Math.min(+$("sideMin").value, +$("scopeHi").value - 10); save(); queueDraw(); sync();
  });
  $("sideZoom").addEventListener("input", () => setZoom(Math.pow(32, +$("sideZoom").value / 100)));
  $("sideAuto").onclick = () => { $("scopeAuto").checked = !$("scopeAuto").checked; save(); queueDraw(); sync(); };
  $("scopeAuto").addEventListener("change", save);
  ["scopeLo", "scopeHi"].forEach((id) => $(id).addEventListener("change", save));
})();
/* mouse / touchpad / touch:  wheel or two-finger scroll = move the view left/right,  pinch / stretch (or Ctrl+wheel) = zoom,
   drag = pan,  click = tune,  Shift+wheel = step the tuning frequency as before */
const pointers = new Map();
let pinch0 = null, dragged = false, dragStart = null;
for (const c of [specC, wfC]) {
  c.style.touchAction = "none";
  c.addEventListener("wheel", (e) => {
    e.preventDefault();
    const r = c.getBoundingClientRect();
    if (e.shiftKey) { wheelTune(e.deltaY < 0 ? 1 : -1); return; }
    if (e.ctrlKey) {                                   // touchpad pinch arrives as Ctrl+wheel; Ctrl+wheel with a mouse zooms too
      setZoom(zoom * Math.exp(-e.deltaY * 0.01), (e.clientX - r.left) / r.width);
      return;
    }
    const d = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY;
    if (zoom === 1) { wheelTune(d < 0 ? 1 : -1); return; }     // nothing to pan when the whole span is showing
    panView(Math.max(-0.5, Math.min(0.5, d * (e.deltaMode ? 0.06 : 0.0016))));
  }, { passive: false });
  c.addEventListener("pointerdown", (e) => {
    pointers.set(e.pointerId, { x: e.clientX, y: e.clientY }); c.setPointerCapture(e.pointerId);
    if (c === specC && pointers.size === 1 && !(e.button > 0) && filterEdge(e)) { fltDrag = { id: e.pointerId, x: e.clientX, last: 0, sent: 0 }; fltHot = true; dragged = true; dragStart = null; queueDraw(); return; }
    if (fltDrag) filterDrop();                         // a second finger: that is a pinch
    dragged = false; dragStart = { x: e.clientX, c: spec ? viewOf(spec).c : 0, f: vfoFreq(), sent: 0, last: 0 };
    if (pointers.size === 2) { const [a, b] = [...pointers.values()]; pinch0 = { d: Math.hypot(a.x - b.x, a.y - b.y), z: zoom }; dragged = true; }
  });
  c.addEventListener("pointermove", (e) => {
    if (pointers.has(e.pointerId)) pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (fltDrag) { if (e.pointerId === fltDrag.id) filterPull(e); return; }
    if (c === specC && !pointers.size) {
      const hot = filterEdge(e); c.style.cursor = hot ? "ew-resize" : "";
      if (hot !== fltHot) { fltHot = hot; queueDraw(); }
      if (hot) { c.title = "Drag to make the filter wider or narrower"; return; }
    }
    const r = c.getBoundingClientRect();
    if (pointers.size === 2 && pinch0) {               // two fingers: stretch = zoom in, pinch = zoom out
      const [a, b] = [...pointers.values()];
      setZoom(pinch0.z * Math.hypot(a.x - b.x, a.y - b.y) / pinch0.d, ((a.x + b.x) / 2 - r.left) / r.width);
      return;
    }
    if (pointers.size === 1 && dragStart && spec && zoom === 1 && dragStart.f > 0 && Math.abs(e.clientX - dragStart.x) > 5) {
      // the whole span is showing, so there is no view to drag: drag the tuning with your hand instead. It used to do
      // nothing while you pulled and then jump to wherever you let go (12 Dec). Sent at most ~15 times a second.
      dragged = true;
      const st = exactStep(viewStep() || 12500);
      const f = Math.round(Math.round((dragStart.f + (e.clientX - dragStart.x) / r.width * viewOf(spec).span) / st) * st);
      const now = performance.now();
      if (f !== dragStart.last && now - dragStart.sent > 66) { dragStart.sent = now; dragStart.last = f; send({ cmd: "tune", freq: f }); }
      dragStart.want = f;
      vfoAsk(f);
      return;
    }
    if (pointers.size === 1 && dragStart && spec && zoom > 1 && Math.abs(e.clientX - dragStart.x) > 5) {   // one finger / button held: drag the view
      dragged = true;
      const V = viewOf(spec); viewC = dragStart.c - (e.clientX - dragStart.x) / r.width * V.span; follow = false; syncZoomUi(); queueDraw();
      return;
    }
    if (!pointers.size) {
      const f = scopeFreq(e, c); if (!f) return;
      const b = bandsAt(f).filter((x) => !x.point)[0], rp = c === specC ? repNear(c, e) : null;
      const ch = !rp && c === specC ? chanNear(c, e) : null;
      c.title = ch ? `${ch[3]} · ${fmtMHz(ch[0], 4)} MHz · ${ch[2]} – click to tune`
        : rp ? `${rp.call}${rp.where ? " · " + rp.where : ""} · ${rp.out.toFixed(4)} MHz · ${rp.modes.join(" / ") || "FM"}${rp.tone ? " · tone " + rp.tone + " Hz" : ""} – click to tune`
        : fmtMHz(f, 4) + " MHz" + (b ? " · " + b.name : "") + " – click to tune · double-click a signal to centre on it · scroll to move · pinch or Ctrl+scroll to zoom";
    }
  });
  const up = (e) => {
    if (fltDrag && e.pointerId === fltDrag.id) { const moved = fltDrag.moved; filterDrop(); if (moved || e.type === "pointercancel") { pointers.delete(e.pointerId); return; } dragged = false; }
    const wasPinch = pointers.size === 2;
    pointers.delete(e.pointerId); if (pointers.size < 2) pinch0 = null;
    if (dragged && dragStart && dragStart.want && dragStart.want !== dragStart.last && !wasPinch) send({ cmd: "tune", freq: dragStart.want });   // where the drag ended
    if (explainOn || dragged || wasPinch || e.type === "pointercancel") { if (!pointers.size) dragStart = null; return; }
    dragStart = null;
    const f = scopeFreq(e, c); if (!f) return;
    if (c === specC && bpSize) {     // a click on the band-plan strip also selects that section
      const r = c.getBoundingClientRect();
      if (e.clientY - r.top < BP_STRIP[bpSize]) {
        const b = bandsAt(f).filter((x) => !x.point && !bpHidden.has(x.cat))[0];
        if (b) { setPick(b); toast(`${b.name} · ${fmtRange(b)} – see UK BAND PLAN tab`); }
      }
    }
    const rp = c === specC ? repNear(c, e) : null;
    if (rp) { repTune(rp, repModeOf(rp)); toast(`${rp.call}${rp.where ? " · " + rp.where : ""} – ${rp.out.toFixed(4)} MHz`); return; }
    send({ cmd: "tune", freq: f });
  };
  c.addEventListener("pointerup", up);
  c.addEventListener("pointercancel", up);
  // double-click a signal: tune to its exact centre. Clicks snap to the channel step (12.5 kHz on the discone), so a
  // carrier sitting between steps could not be centred (13 Dec). Averages ~0.6 s of the spectrum, then takes the
  // power-weighted middle of what is within 8 dB of the peak, to the nearest 100 Hz.
  c.addEventListener("dblclick", (e) => {
    if (!spec || freqLocked) return;
    const r = c.getBoundingClientRect(), V = viewOf(spec);
    const fc = V.f0 + ((e.clientX - r.left) / r.width) * V.span;
    centreOn(fc, Math.max(6250, (viewStep() || 12500) * 0.75));
  });
}
async function centreOn(fc, half) {
  const acc = [], t0 = Date.now(); let last = null, meta = null;
  while (Date.now() - t0 < 650) {
    if (spec && spec.data && spec !== last && spec.data.length) {   // a new frame is a new spec (its data array is reused)
      last = spec; meta = { c: spec.center, fs: spec.fs, n: spec.data.length };
      if (!acc.length || acc[0].length === spec.data.length) acc.push(Array.from(spec.data));
    }
    await new Promise((res) => setTimeout(res, 40));
  }
  if (!acc.length || !meta) return;
  const bin = meta.fs / meta.n, k0 = Math.max(0, Math.floor((fc - half - (meta.c - meta.fs / 2)) / bin)),
    k1 = Math.min(meta.n - 1, Math.ceil((fc + half - (meta.c - meta.fs / 2)) / bin));
  const avg = []; for (let k = k0; k <= k1; k++) { let v = 0; for (const a of acc) v += a[k]; avg.push(v / acc.length); }
  const sorted = [...avg].sort((a, b) => a - b), floor = sorted[Math.floor(sorted.length * 0.2)] || 0, pk = Math.max(...avg);
  const unit = 255 / 100;                      // the frame bytes span about 100 dB
  if (pk - floor < 6 * unit) { toast("No clear signal there to centre on", "info"); return; }
  let w = 0, sw = 0; avg.forEach((v, i) => { if (v >= pk - 8 * unit) { const p = Math.pow(10, (v - floor) / unit / 10); w += p; sw += p * i; } });
  const f = Math.round((meta.c - meta.fs / 2 + (k0 + sw / w) * bin) / 100) * 100;
  send({ cmd: "tune", freq: f });
  toast(`Centred on ${fmtMHz(f, 5)} MHz`, "info");
}
window.centreOn = centreOn;

/* ======================================================= UK band plan + VFO */
const BP_STRIP = [0, 14, 38, 66, 100];     // band strip height on the spectrum (CSS px) for Off/Small/Medium/Large/Extra large
const BP_FONT = [0, 10, 13, 17, 23];       // band names on the strip (CSS px)
const BP_LABEL = [0, 0, 0, 12, 16];        // key-frequency labels under the strip (0 = none)
const BP_MAP = [0, 22, 34, 56, 76];        // overview band map height
const BP_MAPFONT = [0, 9.5, 10.5, 13, 16]; // overview band map text
let MAP_LO = 9e3, MAP_HI = 6.5e9;        // the overview covers 9 kHz – 6.5 GHz, in named zones (see MAP_ZONES)
let bpSize = +(localStorage.getItem("andysdr_bpsize") ?? 2);
let bpHidden = new Set();
try { bpHidden = new Set(JSON.parse(localStorage.getItem("andysdr_bphide") || "[]")); } catch (e) { /* first run */ }
const bandmapC = $("bandmap"), bmctx = bandmapC.getContext("2d");
let lastVfoKey = "";

function bpColor(b, a = 1) {
  const hex = (BANDPLAN_CATS[b.cat] || BANDPLAN_CATS.science).color;
  const n = parseInt(hex.slice(1), 16);
  return `rgba(${n >> 16},${(n >> 8) & 255},${n & 255},${a})`;
}
function fitText(ctx, t, w) {
  if (ctx.measureText(t).width <= w) return t;
  while (t.length > 3 && ctx.measureText(t + "…").width > w) t = t.slice(0, -1);
  return t.length > 3 ? t + "…" : "";
}
function drawBandStrip(ctx, f0, span, W, dpr) {
  if (!bpSize) return 0;
  const H = BP_STRIP[bpSize] * dpr, rows = bpSize === 1 ? 1 : 2, rh = H / rows, f1 = f0 + span;
  const X = (f) => (f - f0) / span * W;
  ctx.fillStyle = "rgba(7,9,11,0.82)"; ctx.fillRect(0, 0, W, H);
  ctx.font = `600 ${BP_FONT[bpSize] * dpr}px Segoe UI, Arial, sans-serif`; ctx.textBaseline = "middle";
  for (const b of BANDPLAN) {
    if (b.point || b.stop < f0 || b.start > f1 || bpHidden.has(b.cat)) continue;
    const r = Math.min(b.level, rows - 1); if (b.level >= rows) { if (rows === 1) continue; }
    const x0 = Math.max(0, X(b.start)), x1 = Math.min(W, X(b.stop)), y0 = r * rh;
    ctx.fillStyle = bpColor(b, b.level ? 0.42 : 0.30); ctx.fillRect(x0, y0 + dpr, Math.max(dpr, x1 - x0), rh - 2 * dpr);
    ctx.fillStyle = bpColor(b, 1);
    if (X(b.start) >= 0) ctx.fillRect(X(b.start), y0 + dpr, dpr, rh - 2 * dpr);
    if (X(b.stop) <= W) ctx.fillRect(X(b.stop) - dpr, y0 + dpr, dpr, rh - 2 * dpr);
    const txt = fitText(ctx, b.name, x1 - x0 - 8 * dpr);
    if (txt) { ctx.fillStyle = "#f2f5f8"; ctx.fillText(txt, x0 + 4 * dpr, y0 + rh / 2); }
  }
  if (bpSize >= 2) {   // key single frequencies as small markers
    for (const b of BANDPLAN) {
      if (!b.point || b.start < f0 || b.start > f1 || bpHidden.has(b.cat)) continue;
      const x = X(b.start);
      ctx.fillStyle = bpColor(b, 1);
      const mk = Math.max(4, BP_FONT[bpSize] * 0.4) * dpr;
      ctx.beginPath(); ctx.moveTo(x, H - 1); ctx.lineTo(x - mk, H - 1 - mk * 1.5); ctx.lineTo(x + mk, H - 1 - mk * 1.5); ctx.fill();
      if (BP_LABEL[bpSize]) {
        ctx.save(); ctx.font = `600 ${BP_LABEL[bpSize] * dpr}px Segoe UI, Arial, sans-serif`; ctx.fillStyle = "rgba(255,255,255,.75)";
        ctx.textBaseline = "top"; ctx.shadowColor = "#000"; ctx.shadowBlur = 4 * dpr; ctx.fillText(b.name.split(" – ")[0].slice(0, 36), x + 5 * dpr, H + 2 * dpr); ctx.restore();
      }
    }
  }
  drawRepeaterMarks(ctx, f0, span, W, H, dpr);
  drawChanMarks(ctx, f0, span, W, H, dpr);
  ctx.textBaseline = "alphabetic";
  return H;
}
/* repeater outputs on the band plan: a tick for each, a callsign when there is room, click to tune */
const REPM = { on: localStorage.getItem("andysdr_repmarks") !== "0", km: localStorage.getItem("andysdr_repmarks_km") ?? "100", list: [], seen: "", labels: false };
function repMarksAsk() {
  if (!REPM.on) return;
  send({ cmd: "rep_marks", max_km: +REPM.km || 0 });
}
function repMarksGot(d) {
  REPM.list = (d.marks || []).map((m) => ({ out: m[0], call: m[1], where: m[2], modes: m[3] ? m[3].split(",") : [], tone: m[4] || 0 }));
  REPM.seen = d.status ? d.status.count + ":" + d.status.updated : "";
  queueDraw();
}
function repMarksStatus(st) {
  if (REPM.on && st && st.state === "ready" && st.count + ":" + st.updated !== REPM.seen) repMarksAsk();
}
function repMarksIn(f0, f1) {
  const a = REPM.list; let lo = 0, hi = a.length;
  while (lo < hi) { const mid = (lo + hi) >> 1; if (a[mid].out * 1e6 < f0) lo = mid + 1; else hi = mid; }
  const out = [];
  for (let i = lo; i < a.length && a[i].out * 1e6 <= f1; i++) out.push(a[i]);
  return out;
}
function drawRepeaterMarks(ctx, f0, span, W, H, dpr) {
  REPM.labels = false;
  if (!REPM.on || !REPM.list.length) return;
  const list = repMarksIn(f0, f0 + span); if (!list.length) return;
  const X = (f) => (f - f0) / span * W;
  const tick = Math.max(5, (BP_FONT[bpSize] || 10) * 0.55) * dpr;
  ctx.fillStyle = "#4de1ff";
  for (const r of list) { const x = X(r.out * 1e6); ctx.fillRect(x - dpr * 0.75, H - tick, dpr * 1.5, tick); }
  const fs = 10.5 * dpr, y = H + (BP_LABEL[bpSize] ? BP_LABEL[bpSize] + 4 : 2) * dpr;
  ctx.save(); ctx.font = `600 ${fs}px Segoe UI, Arial, sans-serif`; ctx.textBaseline = "top"; ctx.shadowColor = "#000"; ctx.shadowBlur = 4 * dpr;
  let lastEnd = -1e9, drawn = 0;
  for (const r of list) {
    const x = X(r.out * 1e6), w = ctx.measureText(r.call).width;
    if (x < lastEnd + 6 * dpr) continue;
    ctx.fillStyle = "rgba(77,225,255,.95)"; ctx.fillText(r.call, x + 3 * dpr, y); lastEnd = x + 3 * dpr + w; drawn++;
  }
  ctx.restore(); REPM.labels = drawn > 0;
}
// Known L-band channels named on the spectrum, just under the band strip: a tick and a short label over each one
// ("AERO 600 ★", "STD-C Norway" ...). Only on 1525-1560 MHz, where there are few enough channels to read.
function chanList(f0, f1) {
  if (f1 < 1525e6 || f0 > 1560e6) return [];
  try { return AERO_CH.filter((c) => c[1] !== "scan" && c[3] && c[0] >= f0 && c[0] <= f1); } catch (e) { return []; }
}
let CHM_ON = false;
function drawChanMarks(ctx, f0, span, W, H, dpr) {
  const list = chanList(f0, f0 + span); CHM_ON = list.length > 0; if (!list.length) return;
  const X = (f) => (f - f0) / span * W;
  const fs = 10 * dpr, y0 = H + (BP_LABEL[bpSize] ? BP_LABEL[bpSize] + 4 : 2) * dpr + (REPM.labels ? 14 * dpr : 0);
  ctx.save(); ctx.font = `600 ${fs}px Segoe UI, Arial, sans-serif`; ctx.textBaseline = "top"; ctx.shadowColor = "#000"; ctx.shadowBlur = 4 * dpr;
  const rowEnd = [-1e9, -1e9];
  for (const c of list) {
    const x = X(c[0]), t = c[3], w = ctx.measureText(t).width, lx = Math.min(W - w - 2 * dpr, Math.max(0, x - w / 2));
    const row = lx > rowEnd[0] + 4 * dpr ? 0 : lx > rowEnd[1] + 4 * dpr ? 1 : -1;
    ctx.fillStyle = c[1] === "stdc" ? "rgba(120,220,160,.95)" : "rgba(160,200,255,.95)";
    ctx.fillRect(x - dpr * 0.75, y0, dpr * 1.5, 6 * dpr);
    if (row < 0) continue;
    ctx.fillText(t, lx, y0 + 7 * dpr + row * (fs + 2 * dpr)); rowEnd[row] = lx + w;
  }
  ctx.restore();
}
function chanNear(c, e) {
  if (!spec) return null;
  const r = c.getBoundingClientRect(), V = viewOf(spec), hz = V.span / r.width * 8;
  const x = V.f0 + ((e.clientX - r.left) / r.width) * V.span;
  let best = null;
  for (const m of chanList(x - hz, x + hz)) if (!best || Math.abs(m[0] - x) < Math.abs(best[0] - x)) best = m;
  return best;
}
function repNear(c, e) {
  if (!REPM.on || !REPM.list.length || !spec) return null;
  const r = c.getBoundingClientRect(), V = viewOf(spec), hz = V.span / r.width * 7;       // within 7 px
  const x = V.f0 + ((e.clientX - r.left) / r.width) * V.span;
  let best = null;
  for (const m of repMarksIn(x - hz, x + hz)) if (!best || Math.abs(m.out * 1e6 - x) < Math.abs(best.out * 1e6 - x)) best = m;
  return best;
}
function repModeOf(r) { return r.modes.includes("FM") || !r.modes.length ? "FM" : r.modes[0]; }
$("repMarks").checked = REPM.on; $("repMarksKm").value = REPM.km;
$("repMarks").onchange = () => { REPM.on = $("repMarks").checked; localStorage.setItem("andysdr_repmarks", REPM.on ? "1" : "0"); if (REPM.on) repMarksAsk(); queueDraw(); };
$("repMarksKm").onchange = () => { REPM.km = $("repMarksKm").value; localStorage.setItem("andysdr_repmarks_km", REPM.km); repMarksAsk(); };
function drawVfoFlag(ctx, xf, top, W, freq, dpr) {
  const t = "VFO " + fmtMHz(freq, 5);
  ctx.font = `bold ${13 * dpr}px Consolas, monospace`;
  const w = ctx.measureText(t).width + 10 * dpr, h = 16 * dpr;
  const x = Math.min(W - w, Math.max(0, xf - w / 2)), y = top + 3 * dpr + (BP_LABEL[bpSize] ? (BP_LABEL[bpSize] + 5) * dpr : 0) + (REPM.labels ? 14 * dpr : 0) + (CHM_ON ? 32 * dpr : 0);
  ctx.fillStyle = "#ff4040"; ctx.fillRect(x, y, w, h);
  ctx.fillStyle = "#fff"; ctx.textBaseline = "middle"; ctx.fillText(t, x + 5 * dpr, y + h / 2); ctx.textBaseline = "alphabetic";
}
/* The overview is not one straight log scale any more: nearly everything a scanner listens to sits between 30 MHz and 2 GHz, which a
   log scale squashes into a few pixels. Each zone below gets a share of the width (w) so its name and range can be read; inside a
   zone the scale is linear, or log where the zone covers a huge range. Zones outside what the receiver can tune are left out. */
const MAP_ZONES = [   // name, short name, from Hz, to Hz, share of the width, log inside?
  ["Long & medium wave", "LF · MW", 9e3, 1.7e6, 1.0, true], ["HF shortwave", "HF shortwave", 1.7e6, 30e6, 2.0, true],
  ["VHF low · 6 m · 4 m", "VHF low", 30e6, 88e6, 1.1, false], ["FM broadcast", "FM", 88e6, 108e6, 0.9, false],
  ["Airband", "Air", 108e6, 137e6, 1.0, false], ["Satellites · 2 m · marine · PMR", "2 m · marine", 137e6, 174e6, 1.4, false],
  ["DAB & TV", "DAB", 174e6, 230e6, 0.9, false], ["Military air & satellites", "Mil air", 230e6, 400e6, 1.1, false],
  ["70 cm · PMR446 · sondes · UHF business", "70 cm · PMR", 400e6, 470e6, 1.6, false], ["UHF TV", "UHF TV", 470e6, 790e6, 0.9, false],
  ["Mobile & 868 MHz ISM", "868 · GSM", 790e6, 960e6, 0.9, false], ["ADS-B 1090 · L-band", "ADS-B", 960e6, 1.3e9, 1.0, false],
  ["L-band · GPS · weather satellites", "L-band", 1.3e9, 2e9, 1.0, false], ["S, C-band and above", "2 GHz +", 2e9, 6.5e9, 0.9, false],
];
let _mz = { key: "", z: [] };
function mapZones() {
  const key = MAP_LO + ":" + MAP_HI;
  if (_mz.key === key) return _mz.z;
  const z = [];
  for (const [name, short, lo0, hi0, w, lg] of MAP_ZONES) {
    const lo = Math.max(lo0, MAP_LO), hi = Math.min(hi0, MAP_HI);
    if (hi - lo < (hi0 - lo0) * 0.04) continue;                     // (almost) nothing of this zone is in the receiver's range
    z.push({ name, short, lo, hi, w: w * Math.min(1, (lg ? Math.log(hi / lo) / Math.log(hi0 / lo0) : (hi - lo) / (hi0 - lo0)) * 1.15 + 0.15), lg });
  }
  if (!z.length) z.push({ name: "All", short: "All", lo: MAP_LO, hi: MAP_HI, w: 1, lg: true });
  const tot = z.reduce((a, c) => a + c.w, 0); let at = 0;
  for (const c of z) { c.a = at / tot; at += c.w; c.b = at / tot; }
  _mz = { key, z };
  return z;
}
function mapX(f, W) {
  const z = mapZones();
  if (f <= z[0].lo) return 0;
  for (const c of z) {
    if (f <= c.hi) { const t = c.lg ? Math.log(f / c.lo) / Math.log(c.hi / c.lo) : (f - c.lo) / (c.hi - c.lo); return (c.a + t * (c.b - c.a)) * W; }
  }
  return W;
}
function mapF(x, W) {
  const z = mapZones(), u = Math.min(1, Math.max(0, x / W));
  const c = z.find((q) => u <= q.b) || z[z.length - 1], t = (u - c.a) / (c.b - c.a);
  return c.lg ? c.lo * Math.pow(c.hi / c.lo, t) : c.lo + t * (c.hi - c.lo);
}
const mapZoneAt = (f) => mapZones().find((c) => f <= c.hi) || mapZones().slice(-1)[0];
const fmtMapF = (f) => f >= 1e9 ? +(f / 1e9).toFixed(2) + " GHz" : f >= 1e6 ? +(f / 1e6).toFixed(3) + " MHz" : +(f / 1e3).toFixed(1) + " kHz";
const fmtMapEdge = (f) => f >= 1e9 ? +(f / 1e9).toFixed(1) + "G" : f >= 1e6 ? +(f / 1e6).toFixed(f < 1e7 ? 1 : 0) + "M" : +(f / 1e3).toFixed(0) + "k";
function drawBandMap() {
  if (!bpSize) return;
  const dpr = window.devicePixelRatio || 1, W = bandmapC.width, H = bandmapC.height;
  if (!W || !H) return;
  const ctx = bmctx, mf = BP_MAPFONT[bpSize], barTop = 2 * dpr, barH = H - (mf + 5) * dpr;
  ctx.fillStyle = "#07090b"; ctx.fillRect(0, 0, W, H);
  for (const b of BANDPLAN) {
    if (b.point || b.level || bpHidden.has(b.cat)) continue;
    const x0 = mapX(b.start, W), x1 = mapX(b.stop, W);
    ctx.fillStyle = bpColor(b, 0.85); ctx.fillRect(x0, barTop, Math.max(1, x1 - x0), barH);
  }
  for (const b of BANDPLAN) {   // sub-bands as a thin top line
    if (b.point || !b.level || bpHidden.has(b.cat)) continue;
    ctx.fillStyle = bpColor(b, 1); ctx.fillRect(mapX(b.start, W), barTop, Math.max(1, mapX(b.stop, W) - mapX(b.start, W)), 3 * dpr);
  }
  ctx.font = `600 ${mf * dpr}px Segoe UI, Arial, sans-serif`; ctx.textBaseline = "alphabetic";
  for (const c of mapZones()) {      // zone borders and names, so the strip can be read
    const x0 = c.a * W, x1 = c.b * W;
    if (c.a > 0) { ctx.fillStyle = "#07090b"; ctx.fillRect(x0 - dpr, 0, 2 * dpr, barTop + barH); ctx.fillStyle = "rgba(255,255,255,.45)"; ctx.fillRect(x0, barTop + barH, dpr, 4 * dpr); }
    const room = x1 - x0 - 6 * dpr;
    const names = [`${c.short} ${fmtMapEdge(c.lo)}–${fmtMapEdge(c.hi)}`, c.short, c.short.split(" ")[0]];
    const t = names.find((n) => ctx.measureText(n).width <= room) || "";
    if (t) { ctx.fillStyle = "rgba(255,255,255,.85)"; ctx.fillText(t, x0 + 3 * dpr, H - 2 * dpr); }
  }
  if (spec) {   // what the spectrum is showing
    const a = mapX(spec.center - spec.fs / 2, W), b = mapX(spec.center + spec.fs / 2, W);
    ctx.fillStyle = "rgba(255,255,255,.22)"; ctx.fillRect(a, 0, Math.max(3 * dpr, b - a), barTop + barH);
    ctx.strokeStyle = "rgba(255,255,255,.85)"; ctx.lineWidth = dpr; ctx.strokeRect(a, 0.5, Math.max(3 * dpr, b - a), barTop + barH);
  }
  const f = vfoFreq() || 0;                             // of the receiver you view (it showed the RSP2's while you looked at the discone)
  if (f) {   // the VFO needle
    const x = mapX(f, W);
    ctx.fillStyle = "#ff4040"; ctx.fillRect(x - dpr, 0, 2 * dpr, barTop + barH);
    ctx.beginPath(); ctx.moveTo(x, barTop + barH - 2 * dpr); ctx.lineTo(x - 5 * dpr, H - 2 * dpr); ctx.lineTo(x + 5 * dpr, H - 2 * dpr); ctx.fill();
    const t = fmtMHz(f, 4) + " MHz";
    ctx.font = `bold ${(mf + 0.5) * dpr}px Consolas, monospace`;
    const tw = ctx.measureText(t).width + 8 * dpr, th = (mf + 3) * dpr, tx = Math.min(W - tw, Math.max(0, x + 8 * dpr));
    ctx.fillStyle = "rgba(255,64,64,.92)"; ctx.fillRect(tx, dpr, tw, th);          // at the top, so it never hides a zone name
    ctx.fillStyle = "#fff"; ctx.textBaseline = "middle"; ctx.fillText(t, tx + 4 * dpr, th / 2 + dpr); ctx.textBaseline = "alphabetic";
  }
}
function mapBandAt(e) {
  const r = bandmapC.getBoundingClientRect();
  const f = mapF((e.clientX - r.left) / r.width * bandmapC.width, bandmapC.width);
  return { f, b: bandsAt(f).filter((x) => !x.point)[0] };
}
bandmapC.addEventListener("mousemove", (e) => {
  const { f, b } = mapBandAt(e);
  if (b && bpHidden.has(b.cat)) { bandmapC.title = ""; return; }
  bandmapC.title = fmtMapF(f) + " · " + mapZoneAt(f).name + (b ? ` · ${b.name} (${fmtMHz(b.start, 3)}–${fmtMHz(b.stop, 3)} MHz) – click to go there` : " – click to tune here");
});
bandmapC.addEventListener("click", (e) => {
  if (explainOn) return;
  const { f, b } = mapBandAt(e);
  if (b) tuneBand(b, Math.min(b.stop, Math.max(b.start, f)));
  else send({ cmd: "tune", freq: Math.round(f / 1000) * 1000 });
});
function tuneBand(b, f) {
  const st = exactStep(b.step || 12500);
  f = f ?? (b.point ? b.start : b.start + (b.stop - b.start) / 2);
  f = b.point ? b.start : Math.min(b.stop, Math.max(b.start, Math.round(Math.round(f / st) * st)));
  send({ cmd: "tune", freq: f, mode: b.mode });
  if (STEPS.includes(b.step) && b.step !== S.step) send({ cmd: "stepsize", hz: b.step });
}
function searchBand(b) {
  $("sStart").value = (b.start / 1e6).toFixed(5).replace(/0+$/, "").replace(/\.$/, "");
  $("sStop").value = (b.stop / 1e6).toFixed(5).replace(/0+$/, "").replace(/\.$/, "");
  const st = String(b.step);
  if (![...$("sStep").options].some((o) => o.value === st)) $("sStep").insertAdjacentHTML("beforeend", `<option value="${st}">${b.step >= 1000 ? b.step / 1000 + " kHz" : b.step + " Hz"}</option>`);
  $("sStep").value = st; $("sMode").value = b.mode;
  showTab("act"); toast(`${b.name} loaded into Search – press ▶ Search`);
}
function setBpSize(n, save = true) {
  bpSize = Math.max(0, Math.min(4, n | 0));
  $("bpSize").value = String(bpSize);
  bandmapC.style.display = bpSize ? "" : "none";
  bandmapC.style.height = BP_MAP[bpSize] + "px";
  document.documentElement.style.setProperty("--bp-strip", BP_STRIP[bpSize] + "px");
  if (save) localStorage.setItem("andysdr_bpsize", bpSize);
  sizeCanvases(); drawBandMap();
}
$("bpSize").onchange = () => setBpSize(+$("bpSize").value);

function renderVfo() {
  const viewing = (window.RXID || "lband") !== "lband";
  const f = vfoPend(viewing ? ((rxView() || {}).freq || 0) : (S.freq || 0));
  $("vfoFreq").textContent = (freqLocked ? "🔒 " : "") + fmtMHz(f, 5) + " MHz";
  const here = f ? bandsAt(f) : [];
  const key = f + "|" + (viewing ? "v" : S.mode) + "|" + S.step + "|" + (window.RXID || "lband");
  if (key === lastVfoKey) return;
  lastVfoKey = key;
  const main = here.filter((b) => !b.point).reverse();   // allocation › sub-band
  const pt = here.find((b) => b.point);
  $("vfoBand").innerHTML = main.length || pt
    ? main.map((b) => `<span class="bp-dot" style="background:${bpColor(b)}"></span>${esc(b.name)}`).join(' <span class="muted">›</span> ') +
      (pt ? ` <span class="muted">›</span> <b>${esc(pt.name)}</b>` : "")
    : '<span class="muted">Outside the UK band plan</span>';
  const best = pt || here.find((b) => !b.point);
  const hint = $("vfoHint");
  if (viewing) { hint.textContent = best && best.note ? best.note : ""; }
  else if (best && (best.mode !== S.mode || (STEPS.includes(best.step) && best.step !== S.step))) {
    hint.innerHTML = `usually ${best.mode} · ${best.step >= 1000 ? best.step / 1000 + " kHz" : best.step + " Hz"} <button class="btn sm" id="vfoUse">Use</button>`;
    $("vfoUse").onclick = () => { send({ cmd: "mode", mode: best.mode }); if (STEPS.includes(best.step)) send({ cmd: "stepsize", hz: best.step }); };
  } else hint.textContent = best && best.note ? best.note : "";
  drawBandMap();
  if ($("tab-bp").classList.contains("active")) markBpRows();
}

/* ----- band plan tab ----- */
$("bpCat").insertAdjacentHTML("beforeend", Object.entries(BANDPLAN_CATS).map(([k, c]) => `<option value="${k}">${esc(c.label)}</option>`).join(""));
$("bpStat").insertAdjacentHTML("beforeend", Object.entries(BP_STATUS).map(([k, c]) => `<option value="${k}">${esc(c.label)}</option>`).join(""));
$("bpLegend").innerHTML = Object.entries(BANDPLAN_CATS).map(([k, c]) =>
  `<button class="bp-leg" data-cat="${k}"><span class="bp-dot" style="background:${c.color}"></span>${esc(c.label)}</button>`).join("");
$("bpLegend").querySelectorAll("[data-cat]").forEach((b) => b.onclick = () => {
  const c = b.dataset.cat;
  if (bpHidden.has(c)) bpHidden.delete(c); else bpHidden.add(c);
  try { localStorage.setItem("andysdr_bphide", JSON.stringify([...bpHidden])); } catch (e) { /* private window */ }
  renderLegend(); drawBandMap();
});
function renderLegend() {
  $("bpLegend").querySelectorAll("[data-cat]").forEach((b) => {
    b.classList.toggle("off", bpHidden.has(b.dataset.cat));
    b.title = bpHidden.has(b.dataset.cat) ? "Hidden – tap to show on the spectrum" : "Shown – tap to hide from the spectrum";
  });
}
renderLegend();
function renderBandPlan() {
  const q = $("bpFind").value.trim().toLowerCase(), cat = $("bpCat").value, stat = $("bpStat").value, sub = $("bpSub").checked;
  BP_OBSERVER = adsRef();
  const qf = parseFloat(q.replace(/\s*mhz$/, ""));
  const list = BANDPLAN.filter((b) => {
    if (cat && b.cat !== cat) return false;
    if (stat && bpStatus(b).key !== stat) return false;
    if (!sub && (b.level || b.point)) return false;
    if (!q) return true;
    if (/^[\d.]+(\s*mhz)?$/.test(q) && qf > 0) { const f = qf * 1e6; return b.point ? Math.abs(b.start - f) < 5000 : f >= b.start && f <= b.stop; }
    return (b.name + " " + b.note + " " + BANDPLAN_CATS[b.cat].label).toLowerCase().includes(q);
  });
  $("bpCount").textContent = `${list.length} of ${BANDPLAN.length} entries`;
  $("bpTable").querySelector("tbody").innerHTML = list.map((b) => {
    const i = BANDPLAN.indexOf(b);
    return `<tr data-i="${i}" class="${b.level || b.point ? "bp-sub" : ""}"><td><span class="bp-dot" style="background:${bpColor(b)}"></span></td>
      <td class="f" data-act="tune">${fmtMHz(b.start, b.start < 3e7 ? 4 : 3)}</td><td class="muted">${b.point ? "" : fmtMHz(b.stop, b.stop < 3e7 ? 4 : 3)}</td>
      <td>${esc(b.name)}</td><td><span class="bp-stat" title="${esc(bpStatus(b).why)}" style="color:${bpStatus(b).color};border:1px solid ${bpStatus(b).color}">${esc(bpStatus(b).short)}</span></td><td>${b.mode}</td><td class="muted">${b.step >= 1e6 ? b.step / 1e6 + " MHz" : b.step >= 1000 ? b.step / 1000 + " kHz" : b.step + " Hz"}</td>
      <td class="muted small">${esc(b.note)}</td>
      <td><button class="btn sm" data-act="tune">Tune</button>${b.point ? "" : ' <button class="btn sm" data-act="search">Search</button>'}</td></tr>`;
  }).join("") || '<tr><td colspan="9" class="muted">Nothing matches.</td></tr>';
  $("bpTable").querySelectorAll("tr[data-i]").forEach((tr) => {
    const b = BANDPLAN[+tr.dataset.i];
    tr.querySelectorAll("[data-act=tune]").forEach((el) => el.onclick = () => tuneBand(b));
    tr.querySelectorAll("[data-act=search]").forEach((el) => el.onclick = () => searchBand(b));
    tr.children[3].onclick = () => setPick(b);
    tr.children[3].style.cursor = "pointer";
  });
  markBpRows();
}
function markBpRows() {
  const f = S.freq || 0;
  $("bpTable").querySelectorAll("tr[data-i]").forEach((tr) => {
    const b = BANDPLAN[+tr.dataset.i];
    tr.classList.toggle("playing", b.point ? Math.abs(f - b.start) <= 2500 : f >= b.start && f <= b.stop);
  });
}
$("bpFind").oninput = renderBandPlan; $("bpCat").onchange = renderBandPlan; $("bpStat").onchange = renderBandPlan; $("bpSub").onchange = renderBandPlan;
$("bpHere").onclick = () => {
  $("bpFind").value = fmtMHz(S.freq || 0, 4); $("bpCat").value = ""; $("bpSub").checked = true; renderBandPlan();
  const here = S.freq ? bandsAt(S.freq) : [];
  if (here.length) setPick(here[0]);
};

/* ----- plan › band › section picker ----- */
let pick = null;     // the band or section currently selected
const mainBands = (cat) => BANDPLAN.filter((b) => b.cat === cat && !b.level && !b.point);
const sectionsIn = (band) => BANDPLAN.filter((x) => x !== band && (x.level || x.point) && x.start >= band.start && (x.point ? x.start : x.stop) <= band.stop);
const parentOf = (b) => (b.level || b.point) ? BANDPLAN.filter((x) => !x.level && !x.point && x.start <= b.start && x.stop >= (b.point ? b.start : b.stop))
  .sort((p, q) => (p.cat === b.cat ? -1 : 0) - (q.cat === b.cat ? -1 : 0) || (p.stop - p.start) - (q.stop - q.start))[0] : b;
const fmtRange = (b) => b.point ? fmtMHz(b.start, b.start < 3e7 ? 4 : 4) + " MHz" : `${fmtMHz(b.start, b.start < 3e7 ? 4 : 3)}–${fmtMHz(b.stop, b.stop < 3e7 ? 4 : 3)} MHz`;
$("pkPlan").innerHTML = Object.entries(BANDPLAN_CATS).map(([k, c]) => `<option value="${k}">${esc(c.label)} (${mainBands(k).length})</option>`).join("");
function fillBands(cat, selBand) {
  const list = mainBands(cat);
  $("pkBand").innerHTML = list.map((b) => `<option value="${BANDPLAN.indexOf(b)}">${esc(b.name)} · ${fmtRange(b)}</option>`).join("");
  if (selBand) $("pkBand").value = String(BANDPLAN.indexOf(selBand));
  fillSections();
}
function fillSections(selSec) {
  const band = BANDPLAN[+$("pkBand").value];
  if (!band) { $("pkSec").innerHTML = ""; return; }
  const secs = sectionsIn(band);
  $("pkSec").innerHTML = `<option value="${BANDPLAN.indexOf(band)}">Whole band</option>` +
    secs.map((x) => `<option value="${BANDPLAN.indexOf(x)}">${x.point ? "• " : ""}${esc(x.name)} · ${fmtRange(x)}</option>`).join("");
  $("pkSec").value = String(BANDPLAN.indexOf(selSec || band));
  pickChanged();
}
function pickChanged() {
  pick = BANDPLAN[+$("pkSec").value] || BANDPLAN[+$("pkBand").value];
  if (!pick) return;
  const band = BANDPLAN[+$("pkBand").value];
  const keys = sectionsIn(band).filter((x) => x.point);
  $("pkSearch").disabled = !!pick.point;
  $("pkMem").disabled = !keys.length;
  $("pkMem").textContent = keys.length ? `Add ${keys.length} key frequenc${keys.length > 1 ? "ies" : "y"} to bank` : "No key frequencies here";
  $("pkInfo").innerHTML = `<span class="bp-dot" style="background:${bpColor(pick)}"></span><b>${esc(pick.name)}</b> · ${fmtRange(pick)} · ${pick.mode} · step ${pick.step >= 1000 ? pick.step / 1000 + " kHz" : pick.step + " Hz"}${pick.note ? " · " + esc(pick.note) : ""}`;
}
function setPick(b) {
  const band = parentOf(b) || b;
  $("pkPlan").value = band.cat;
  fillBands(band.cat, band);
  fillSections(b);
}
$("pkPlan").onchange = () => fillBands($("pkPlan").value);
$("pkBand").onchange = () => fillSections();
$("pkSec").onchange = pickChanged;
$("pkTune").onclick = () => pick && tuneBand(pick);
$("pkSearch").onclick = () => pick && !pick.point && searchBand(pick);
// HF weather (Andy, 18 Dec 2026: "anything weather related in hf for me?"). Dial frequencies are for USB:
// DWD fax and RTTY are listed by their centre frequency, so the dial sits 1.9 kHz lower (same as the Scheduler presets);
// VOLMET is aeronautical SSB, where the listed frequency is the dial frequency.
const HF_WEATHER = [
  { freq: 3853100, mode: "USB", name: "DWD fax 3855 (night)", tag: "HF weather fax", decoder: "wefax" },
  { freq: 7878100, mode: "USB", name: "DWD fax 7880", tag: "HF weather fax", decoder: "wefax" },
  { freq: 13880600, mode: "USB", name: "DWD fax 13882.5 (day)", tag: "HF weather fax", decoder: "wefax" },
  { freq: 4581100, mode: "USB", name: "DWD RTTY 4583", tag: "HF weather text", decoder: "rtty" },
  { freq: 7644100, mode: "USB", name: "DWD RTTY 7646", tag: "HF weather text", decoder: "rtty" },
  { freq: 10098900, mode: "USB", name: "DWD RTTY 10100.8", tag: "HF weather text", decoder: "rtty" },
  { freq: 3413000, mode: "USB", name: "Shannon VOLMET 3413 (night)", tag: "VOLMET", decoder: "" },
  { freq: 5505000, mode: "USB", name: "Shannon VOLMET 5505", tag: "VOLMET", decoder: "" },
  { freq: 8957000, mode: "USB", name: "Shannon VOLMET 8957", tag: "VOLMET", decoder: "" },
  { freq: 13264000, mode: "USB", name: "Shannon VOLMET 13264 (day)", tag: "VOLMET", decoder: "" },
  { freq: 5450000, mode: "USB", name: "RAF VOLMET 5450", tag: "VOLMET", decoder: "" },
  { freq: 11253000, mode: "USB", name: "RAF VOLMET 11253", tag: "VOLMET", decoder: "" },
];
$("hfwBank").onchange = () => { $("hfwBank").dataset.touched = "1"; };
$("hfwAdd").onclick = () => {
  const bank = +$("hfwBank").value, b = MEM && MEM.banks[bank];
  // only name the bank when it is empty or already the HF WEATHER bank - a bank you filled keeps its name
  const nameIt = b && (!Object.keys(b.channels).length || b.name === "HF WEATHER");
  send({ cmd: "mem_add_many", bank, bank_name: nameIt ? "HF WEATHER" : undefined, channels: HF_WEATHER });
};
$("pkMem").onclick = () => {
  const band = BANDPLAN[+$("pkBand").value];
  const keys = sectionsIn(band).filter((x) => x.point);
  if (!keys.length) return;
  send({ cmd: "mem_add_many", bank: +$("pkBank").value, bank_name: band.name.slice(0, 16),
    channels: keys.map((x) => ({ freq: x.start, mode: x.mode, name: x.name.slice(0, 32), tag: BANDPLAN_CATS[x.cat].label,
      decoder: /SSTV/.test(x.name) ? "sstv" : /WEFAX/.test(x.name) ? "wefax" : /APRS/.test(x.name) ? "data" : /LRPT/.test(x.name) ? "lrpt" : "" })) });
};
fillBands("amateur");

/* ======================================================= tabs */
function tabEffects(name) {
  if (name === "rx3r") { try { send({ cmd: "rx3_status" }); } catch (e) {} }
  if (name === "morse") { const b = $("morseBox"), h = $("morseHome"); if (b && h && b.parentNode !== h) h.appendChild(b); if (b) { b.classList.add("intab"); b.hidden = false; } if (typeof renderMorse === "function") renderMorse(); }
  if (name === "img") send({ cmd: "images" });
  if (name === "rec") { send({ cmd: "recordings" }); send({ cmd: "tm_list" }); }
  if (name === "hist") histGo();
  if (name === "dec") send({ cmd: "decoders" });
  if (name === "bp") renderBandPlan();
  if (name === "rep") { repFillBanks(); repAsk(); }
  if (name === "sch") send({ cmd: "schedule" });
  if (name === "sonde") { setTimeout(() => { sondeHubAsk(); renderSondeSide(); sondeMapDraw(); }, 50); }
  if (name === "ft8") { FT8.unseen = 0; $("ft8Badge").hidden = true; renderFt8(); propAsk(); }
  if (name === "mesh") { meshRead(meshConv); renderMesh(); setTimeout(() => $("meshMsgs").scrollTop = 1e9, 0); }
  if (name === "pag") { PAG.unseen = 0; pagBadge(); }
  if (name === "acars") { DL.unA = 0; dlBadges(); renderAcars(); }
  if (name === "hfdl") { HFDL.unseen = 0; $("hfdlBadge").hidden = true; hfdlList(); }
  if (name === "zomb") { send({ cmd: "zombie_status" }); zombRender(); }
  if (name === "space") { send({ cmd: "space_status" }); spaceRender(); pkRender(); }
  if (name === "aprs" && window.aprsShown) setTimeout(aprsShown, 0);
  if (name === "ais") setTimeout(() => { $("aisBadge").hidden = true; aisStat(); aisRenderTable(); aisDraw(); }, 0);
  if (name === "rtty") { RTTY.unseen = 0; $("rttyBadge").hidden = true; rttyList(); rttyRender(); }
  if (name === "navtex") { NVX.unseen = 0; $("nvxBadge").hidden = true; nvxFetch(); nvxRender(); }
  if (name === "sonde") { DL.unS = 0; dlBadges(); renderSondes(); }
  if (name === "ism") { ISM.unseen = 0; ismBadge(); renderIsm(); ismStat(); }
  if (name === "adsb") setTimeout(() => { adsbBadge(); renderAdsbTable(); adsbStat(); adsDraw(); }, 0);
  if (name === "unk") { UNK.unseen = 0; $("unkBadge").hidden = true; send({ cmd: "unknown_list" }); }
  sizeCanvases();
}
function showTab(name) {
  if (CR.on) { crShow(name); return; }
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === name));
  document.querySelectorAll(".tabpage").forEach((p) => p.classList.toggle("active", p.id === "tab-" + name));
  tabEffects(name);
  if (typeof syncGroups === "function") syncGroups(name);
}
/* ----- control-room layout: the tab pages can sit in docks around the spectrum, several visible at once ----- */
const CR = { on: false, docks: {}, home: [], names: {}, focus: "B2",
  def: { L1: "mem", B1: "dec", B2: "img", B3: "sch", R1: "rec", R2: "act", R3: "pag" } };
(function crInit() {
  const tabs = document.querySelector("section.tabs");
  CR.home = [...document.querySelectorAll(".tabpage")];
  document.querySelectorAll(".tab").forEach((t) => (CR.names[t.dataset.tab] = t.textContent.replace(/\s+\d*\s*$/, "").trim()));
  let saved = {}; try { saved = JSON.parse(localStorage.getItem("andysdr_docks") || "{}"); } catch (e) {}
  const main = document.querySelector("main.wrap"), radio = $("radio");
  const mk = (id, parent) => {
    const d = document.createElement("div"); d.className = "dock"; d.id = "dock" + id;
    d.innerHTML = `<div class="dock-head"><select title="Choose what this panel shows"></select><button class="btn small" title="Make this panel big / small">⤢</button></div><div class="dock-body"></div>`;
    d.querySelector("select").innerHTML = Object.entries(CR.names).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join("");
    d.querySelector("select").onchange = (e) => { CR.focus = id; crPut(id, e.target.value); };
    d.querySelector("button").onclick = () => { d.classList.toggle("max"); setTimeout(() => { sizeCanvases(); window.dispatchEvent(new Event("resize")); }, 30); };
    parent.appendChild(d); CR.docks[id] = { el: d, page: null };
  };
  const bottom = document.createElement("div"); bottom.id = "crBottom";
  const right = document.createElement("div"); right.id = "crRight";
  main.appendChild(bottom); main.appendChild(right);
  mk("L1", radio); ["B1", "B2", "B3"].forEach((i) => mk(i, bottom)); ["R1", "R2", "R3"].forEach((i) => mk(i, right));
  CR.saved = Object.assign({}, CR.def, saved);
  CR.tabs = tabs;
})();
function crPut(id, name) {
  const page = $("tab-" + name), dock = CR.docks[id];
  if (!page || !dock) return;
  const other = Object.entries(CR.docks).find(([k, v]) => k !== id && v.page === name);
  const prev = dock.page && dock.page !== name ? dock.page : null;
  dock.page = name;
  dock.el.querySelector(".dock-body").appendChild(page);
  if (other) {                                              // that page was in another dock: swap, so no panel is left empty
    const [oid, o] = other; o.page = null;
    if (prev) crPut(oid, prev);
  } else if (prev) {                                        // the page it replaces goes back to the (hidden) store
    const old = $("tab-" + prev); if (old) { CR.tabs.appendChild(old); old.classList.remove("active"); }
  }
  page.classList.add("active");
  dock.el.querySelector("select").value = name;
  const st = {}; Object.entries(CR.docks).forEach(([k, v]) => (st[k] = v.page)); try { localStorage.setItem("andysdr_docks", JSON.stringify(st)); } catch (e) {}
  tabEffects(name);
}
function crShow(name) {                                      // quick keys / jobs ask for a page: show it in a dock (swap if it is not shown yet)
  const have = Object.entries(CR.docks).find(([, v]) => v.page === name);
  if (have) { have[1].el.animate([{ outline: "3px solid var(--accent)" }, { outline: "0 solid transparent" }], { duration: 900 }); tabEffects(name); return; }
  crPut(CR.focus, name);
}
function crEnable(on) {
  if (on === CR.on) return;
  CR.on = on; document.body.classList.toggle("cr", on);
  if (on) {
    const pick = Object.assign({}, CR.def, CR.saved);
    const used = new Set();
    Object.entries(CR.docks).forEach(([id]) => { let n = pick[id]; if (!n || used.has(n) || !$("tab-" + n)) n = null; if (n) used.add(n); pick[id] = n; });
    Object.entries(pick).forEach(([id, n]) => { if (n) crPut(id, n); });
  } else {
    CR.home.forEach((p) => { CR.tabs.appendChild(p); p.classList.remove("active"); });
    Object.values(CR.docks).forEach((d) => { d.page = null; d.el.classList.remove("max"); });
    showTab(document.querySelector(".tab.active") ? document.querySelector(".tab.active").dataset.tab : "mem");
  }
  document.documentElement.style.setProperty("--topbar-h", (document.querySelector(".topbar").offsetHeight + 2) + "px");
  setTimeout(() => { sizeCanvases(); window.dispatchEvent(new Event("resize")); }, 50);
}
function crAuto() {
  const mode = $("layoutSel").value;
  crEnable(false);          // the Control room layout was withdrawn - the classic layout is the only one
}
$("layoutSel").onchange = crAuto;
window.addEventListener("resize", () => { clearTimeout(CR.t); CR.t = setTimeout(crAuto, 200); });
document.querySelectorAll(".tab").forEach((t) => t.addEventListener("click", () => showTab(t.dataset.tab)));

/* ----- grouped tab bar (PC): four headings, each shows only its own tabs, so the bar is never a wall of 15 buttons ----- */
var TG = { ready: false, last: {} };
const TAB_GROUPS = [
  ["LISTEN", "Memory channels, live search, band plan and repeaters", ["mem", "act", "bp", "rep"]],
  ["DECODERS", "Every decoder, its log and what it is reading now", ["dec"]],
  ["SCHEDULER", "Timed jobs: satellite passes, WEFAX charts, NAVTEX, recordings", ["sch"]],
  ["DATA & MESSAGES", "Pagers, aircraft, ships, APRS, balloons, sensors, FT8 and MeshCore", ["pag", "adsb", "ais", "aprs", "acars", "hfdl", "sonde", "ism", "ft8", "morse", "rtty", "navtex", "rx3r", "mesh"]],
  ["SATELLITES", "Satellite passes on the second receiver (Nooelec), readings from AO-73 and CANVAS in orbit, and the zombie satellites", ["space", "rx2", "zomb"]],
  ["PICTURES & AUDIO", "Weather pictures, sound recordings and unknown signals you saved", ["img", "rec", "unk"]],
];
(function groupBar() {
  const nav = document.querySelector(".tabbar"); if (!nav) return;
  const bar = document.createElement("nav"); bar.className = "grpbar"; bar.id = "grpBar";
  bar.innerHTML = TAB_GROUPS.map((g, i) => `<button class="grp" data-g="${i}" title="${g[1]}">${g[0]}<span class="grp-dot" hidden></span></button>`).join("");
  nav.parentNode.insertBefore(bar, nav);
  bar.querySelectorAll(".grp").forEach((b) => b.addEventListener("click", () => {
    const g = TAB_GROUPS[+b.dataset.g]; showTab(TG.last[b.dataset.g] || g[2][0]);
  }));
  TG.ready = true;
  const cur = document.querySelector(".tab.active"); syncGroups(cur ? cur.dataset.tab : "mem");
  setInterval(() => syncGroups(), 1500);
})();
function syncGroups(name) {
  if (!TG.ready) return;
  if (!name) { const c = document.querySelector(".tab.active"); name = c ? c.dataset.tab : "mem"; }
  const gi = TAB_GROUPS.findIndex((g) => g[2].includes(name));
  if (gi < 0) return;
  TG.last[gi] = name;
  document.querySelectorAll("#grpBar .grp").forEach((b, i) => {
    b.classList.toggle("active", i === gi);
    // a dot on a heading that is not open when something inside it has news (a badge number)
    const news = TAB_GROUPS[i][2].some((n) => { const bd = document.querySelector(`.tab[data-tab="${n}"] .tab-badge`); return bd && !bd.hidden; });
    b.querySelector(".grp-dot").hidden = !(news && i !== gi);
  });
  document.querySelectorAll(".tabbar .tab").forEach((t) => { if (!t.classList.contains("tab-set")) t.hidden = !TAB_GROUPS[gi][2].includes(t.dataset.tab); });
}

/* ----- scheduler: three panels (satellite passes / pass report / timed captures) ----- */
(function schPanels() {
  const nav = $("schNav"); if (!nav) return;
  const show = (sp) => {
    nav.querySelectorAll("button").forEach((b) => b.classList.toggle("on", b.dataset.sp === sp));
    document.querySelectorAll("#tab-sch .schpanel").forEach((p) => (p.hidden = p.dataset.sp !== sp));
    try { localStorage.setItem("andysdr_schpanel", sp); } catch (e) {}
  };
  nav.querySelectorAll("button").forEach((b) => b.addEventListener("click", () => show(b.dataset.sp)));
  let last = "sat"; try { last = localStorage.getItem("andysdr_schpanel") || "sat"; } catch (e) {}
  show(["sat", "rep", "tim"].includes(last) ? last : "sat");
})();

/* ----- memory ----- */
function esc(s) { return String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])); }
function renderMemory() {
  if (!MEM) return;
  $("bankBtns").innerHTML = Array.from({ length: 10 }, (_, b) => {
    const bk = MEM.banks[b], n = Object.keys(bk.channels).length;
    return `<button class="btn bankbtn ${b === curBank ? "cur" : ""} ${bk.enabled === false ? "off" : ""}" data-b="${b}" title="${esc(bk.name)} – ${n} channels. Right-click: include/exclude from scan">${b}<small> ${n || ""}</small></button>`;
  }).join("");
  $("bankBtns").querySelectorAll("button").forEach((b) => {
    b.onclick = () => { curBank = +b.dataset.b; renderMemory(); };
    b.oncontextmenu = (e) => { e.preventDefault(); toggleBank(+b.dataset.b); };
  });
  $("bankName").value = MEM.banks[curBank].name;
  const src = MEM.banks[curBank].source;
  $("bankSource").textContent = src && src.file ? `Database: ${src.file}` + (src.file_date ? ` · file dated ${src.file_date}` : "") + (src.imported ? ` · imported ${src.imported}` : "") : "";
  const pb = $("pkBank").value;
  $("pkBank").innerHTML = Array.from({ length: 10 }, (_, b) => `<option value="${b}">Bank ${b} – ${esc(MEM.banks[b].name)} (${Object.keys(MEM.banks[b].channels).length})</option>`).join("");
  $("pkBank").value = pb || "9";
  $("csvBank").innerHTML = Array.from({ length: 10 }, (_, b) => `<option value="${b}" ${b === Math.max(1, curBank) ? "selected" : ""}>${b} – ${esc(MEM.banks[b].name)}</option>`).join("");
  {   // HF weather picker: the bank already called HF WEATHER, else the first empty bank (never one you have filled)
    const hb = $("hfwBank"), keep = hb.value;
    const bks = Array.from({ length: 10 }, (_, i) => MEM.banks[i]);          // MEM.banks is an object keyed 0-9, not an array
    const have = bks.findIndex((b) => b.name === "HF WEATHER");
    const empty = bks.findIndex((b, i) => i > 0 && !Object.keys(b.channels).length);
    hb.innerHTML = Array.from({ length: 10 }, (_, b) => `<option value="${b}">${b} \u2013 ${esc(MEM.banks[b].name)} (${Object.keys(MEM.banks[b].channels).length})</option>`).join("");
    hb.value = keep !== "" && hb.dataset.touched ? keep : String(have >= 0 ? have : empty >= 0 ? empty : 9);
  }
  {   // NAVTEX picker: the bank already called NAVTEX, else the first empty bank (never one you have filled)
    const nb = $("nvxBank"), keep = nb.value;
    const bks = Array.from({ length: 10 }, (_, i) => MEM.banks[i]);
    const have = bks.findIndex((b) => b.name === "NAVTEX");
    const empty = bks.findIndex((b, i) => i > 0 && !Object.keys(b.channels).length);
    nb.innerHTML = Array.from({ length: 10 }, (_, b) => `<option value="${b}">${b} \u2013 ${esc(MEM.banks[b].name)} (${Object.keys(MEM.banks[b].channels).length})</option>`).join("");
    nb.value = keep !== "" && nb.dataset.touched ? keep : String(have >= 0 ? have : empty >= 0 ? empty : 9);
  }
  const chs = MEM.banks[curBank].channels;
  const keys = Object.keys(chs).sort((a, b) => a - b);
  // pages: the list follows the station that is playing, otherwise it stays where you left it
  if (curBank !== memLastBank) { memPage = 0; memLastBank = curBank; }
  const pk = S && S.channel && S.channel.bank === curBank ? S.channel.ch : null;
  const pkey = pk == null ? "" : curBank + ":" + pk;
  if (pkey !== memLastPlay) { memLastPlay = pkey; const i = pk == null ? -1 : keys.indexOf(String(pk)); if (i >= 0 && memPer) memPage = Math.floor(i / memPer); }
  const pages = memPer ? Math.max(1, Math.ceil(keys.length / memPer)) : 1;
  memPage = Math.min(Math.max(0, memPage), pages - 1);
  const shown = memPer ? keys.slice(memPage * memPer, (memPage + 1) * memPer) : keys;
  renderMemPager(keys.length, pages);
  $("memTable").querySelector("tbody").innerHTML = shown.length ? shown.map((k) => {
    const c = chs[k];
    return `<tr data-ch="${k}"><td>${curBank}${String(k).padStart(2, "0")}</td>
      <td class="f" data-act="go">${fmtMHz(c.freq, 5)}</td>
      <td><select data-act="mode">${MODES.map((m) => `<option ${m === c.mode ? "selected" : ""}>${m}</option>`).join("")}</select></td>
      <td data-act="name" title="Click to rename">${esc(c.name) || "<span class=muted>(name)</span>"}</td>
      <td class="muted" title="Miles and compass bearing from the postcode you searched">${c.dist == null ? "" : c.dist.toFixed(1) + " mi" + (c.bearing == null ? "" : " " + String(c.bearing).padStart(3, "0") + "°")}</td>
      <td class="muted">${esc(c.tag)}</td>
      <td><select data-act="decoder"><option value="">—</option>${decoders.map((d) => `<option value="${d.id}" ${d.id === c.decoder ? "selected" : ""}>${d.id}</option>`).join("")}</select></td>
      <td><input type="checkbox" data-act="lockout" ${c.lockout ? "checked" : ""}></td>
      <td><input type="checkbox" data-act="delay" ${c.delay !== false ? "checked" : ""}></td>
      <td><button class="btn sm" data-act="go">▶</button> <button class="btn sm" data-act="pri">PRI</button> <button class="btn sm danger" data-act="del">✕</button></td></tr>`;
  }).join("") : `<tr><td colspan="10" class="muted">Bank ${curBank} is empty. Tune a frequency and press PGM, or import a RadioReference CSV above.</td></tr>`;
  $("memTable").querySelectorAll("tr[data-ch]").forEach((tr) => {
    const ch = +tr.dataset.ch;
    tr.querySelectorAll("[data-act]").forEach((el) => {
      const act = el.dataset.act;
      const upd = (fields) => send({ cmd: "mem_update", bank: curBank, ch, fields });
      if (act === "go") el.onclick = () => send({ cmd: "recall", bank: curBank, ch });
      if (act === "del") el.onclick = () => { if (confirm("Delete this channel?")) send({ cmd: "mem_delete", bank: curBank, ch }); };
      if (act === "pri") el.onclick = () => send({ cmd: "priority", bank: curBank, ch });
      if (act === "name") el.onclick = () => { const n = prompt("Channel name (alpha tag):", chs[ch].name || ""); if (n !== null) upd({ name: n.slice(0, 32) }); };
      if (act === "mode") el.onchange = () => upd({ mode: el.value });
      if (act === "decoder") el.onchange = () => upd({ decoder: el.value });
      if (act === "lockout") el.onchange = () => upd({ lockout: el.checked });
      if (act === "delay") el.onchange = () => upd({ delay: el.checked });
    });
  });
  highlightMemRow();
  renderMemDrop();
  renderLCD();
}
function renderMemPager(total, pages) {
  const html = total <= 0 ? "" : (() => {
    const from = memPer ? memPage * memPer + 1 : 1, to = memPer ? Math.min(total, (memPage + 1) * memPer) : total;
    const nums = [];
    for (let p = 0; p < pages; p++) if (pages <= 9 || p === 0 || p === pages - 1 || Math.abs(p - memPage) <= 2) nums.push(p); else if (nums[nums.length - 1] !== -1) nums.push(-1);
    return `<button class="btn sm" data-pg="first" ${memPage <= 0 ? "disabled" : ""} title="First page">⏮</button>
      <button class="btn sm" data-pg="prev" ${memPage <= 0 ? "disabled" : ""}>‹ Prev</button>
      ${memPer ? nums.map((p) => (p < 0 ? '<span class="muted">…</span>' : `<button class="btn sm pgnum ${p === memPage ? "cur" : ""}" data-pg="${p}">${p + 1}</button>`)).join("") : ""}
      <button class="btn sm" data-pg="next" ${memPage >= pages - 1 ? "disabled" : ""}>Next ›</button>
      <button class="btn sm" data-pg="last" ${memPage >= pages - 1 ? "disabled" : ""} title="Last page">⏭</button>
      <span class="muted small">Stations ${from}–${to} of ${total}</span><span class="grow"></span>
      <label class="small">Show <select data-pp>${[[10, "10"], [15, "15"], [20, "20"], [30, "30"], [50, "50"], [0, "all"]].map(([v, l]) => `<option value="${v}" ${v === memPer ? "selected" : ""}>${l}</option>`).join("")}</select> per page</label>`;
  })();
  ["memPagerTop", "memPagerBot"].forEach((id) => {
    const el = $(id); el.innerHTML = html; el.hidden = !html;
    el.querySelectorAll("[data-pg]").forEach((b) => (b.onclick = () => {
      const v = b.dataset.pg;
      memPage = v === "first" ? 0 : v === "last" ? pages - 1 : v === "prev" ? memPage - 1 : v === "next" ? memPage + 1 : +v;
      renderMemory();
      if (id === "memPagerBot") $("memTable").scrollIntoView({ block: "start" });
    }));
    const sel = el.querySelector("[data-pp]");
    if (sel) sel.onchange = () => { memPer = +sel.value; memPage = 0; try { localStorage.setItem("andysdr_mempp", String(memPer)); } catch (e) {} memLastPlay = ""; renderMemory(); };
  });
}
function highlightMemRow() {
  if (S && S.channel !== undefined) {
    const pk = S.channel && S.channel.bank === curBank ? S.channel.ch : null, pkey = pk == null ? "" : curBank + ":" + pk;
    if (pkey !== memLastPlay && MEM) { renderMemory(); return; }       // the playing station changed: show its page
  }
  document.querySelectorAll("#memTable tr[data-ch]").forEach((tr) =>
    tr.classList.toggle("playing", !!(S.channel && S.channel.bank === curBank && S.channel.ch === +tr.dataset.ch)));
}
$("bankRename").onclick = () => send({ cmd: "mem_bank", bank: curBank, fields: { name: $("bankName").value } });
$("bankClear").onclick = () => { if (confirm(`Delete every channel in bank ${curBank}?`)) send({ cmd: "mem_clear", bank: curBank }); };
$("csvImport").onclick = () => {
  const f = $("csvFile").files[0];
  if (!f) { toast("Choose a RadioReference CSV file first", "warn"); return; }
  const rd = new FileReader();
  rd.onload = () => send({ cmd: "import_csv", text: rd.result, bank: +$("csvBank").value, banks: +$("csvBanks").value || 1, filename: f.name, file_date: f.lastModified ? new Date(f.lastModified).toISOString().slice(0, 10) : "", replace: $("csvReplace").checked, bank_name: $("csvName").value || f.name.replace(/\.\w+$/, "").slice(0, 16) });
  rd.readAsText(f);
};

/* ----- activity / search ----- */
$("sMode").innerHTML = MODES.map((m) => `<option>${m}</option>`).join("");
$("sThr").oninput = () => ($("sThrO").textContent = $("sThr").value + " dB");
$("sPresets").innerHTML = '<span class="muted small">UK quick ranges:</span>' + UK_PRESETS.map((p, i) => `<button class="btn sm" data-i="${i}">${p[0]}</button>`).join("");
$("sPresets").querySelectorAll("button").forEach((b) => b.onclick = () => {
  const p = UK_PRESETS[+b.dataset.i];
  $("sStart").value = p[1]; $("sStop").value = p[2]; $("sStep").value = String(p[3]); $("sMode").value = p[4];
});
function startSearch() {
  const a = parseFloat($("sStart").value), b = parseFloat($("sStop").value);
  if (!(a > 0 && b > 0)) { toast("Set the search range in the Live Activity tab", "warn"); showTab("act"); return; }
  const smode = document.querySelector("input[name=smode]:checked").value;
  send({ cmd: "search", start: Math.round(a * 1e6), stop: Math.round(b * 1e6), step: +$("sStep").value, mode: $("sMode").value,
    search_mode: smode, duration: smode === "log" && +$("sDur").value ? +$("sDur").value : null });
  send({ cmd: "settings", values: { search_threshold_db: +$("sThr").value }, quiet: true });
}
$("sThr").onchange = () => send({ cmd: "settings", values: { search_threshold_db: +$("sThr").value }, quiet: true });
/* Band survey timer: run for a set time, or start by itself at a set time (once or every day) */
function svTimeUi() {
  const at = $("sWhen").value === "at";
  $("sAt").hidden = $("sDailyL").hidden = $("sPlan").hidden = !at;
}
$("sWhen").onchange = svTimeUi;
$("sPlan").onclick = () => {
  const a = parseFloat($("sStart").value), b = parseFloat($("sStop").value);
  if (!(a > 0 && b > 0)) { toast("Set the range first (From / To)", "warn"); return; }
  if (!+$("sDur").value) { toast("Pick how long it should run for", "warn"); return; }
  send({ cmd: "survey_plan", plan: { at: $("sAt").value || "02:00", dur: +$("sDur").value, lo: Math.round(a * 1e6), hi: Math.round(b * 1e6),
    step: +$("sStep").value, mode: $("sMode").value, thr: +$("sThr").value, daily: $("sDaily").checked } });
  toast(`Band survey planned for ${$("sAt").value}${$("sDaily").checked ? " every day" : ""}`, "info");
};
function renderSvPlan() {
  const p = S.search && S.search.plan, u = S.search && S.search.until, el = $("sPlanInfo"); if (!el) return;
  const hm = (t) => new Date(t * 1000).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
  let h = "";
  if (u) h += `Running until <b>${hm(u)}</b>. `;
  if (p) h += `⏰ Planned: <b>${p.daily ? "every day" : new Date(p.next * 1000).toLocaleDateString("en-GB", { weekday: "short" })} ${p.at}</b>, ` +
    `${(p.lo / 1e6).toFixed(3)}–${(p.hi / 1e6).toFixed(3)} MHz for ${Math.round(p.dur / 60)} min <button class="btn sm" id="sPlanX">Cancel</button>`;
  if (el.innerHTML !== h) {
    el.innerHTML = h;
    if ($("sPlanX")) $("sPlanX").onclick = () => send({ cmd: "survey_plan", plan: null });
  }
}
/* Daily HF survey: one report a day, one line per station */
function hfSend() {
  send({ cmd: "hf_daily", cfg: { on: $("hfOn").checked, at: $("hfAt").value || "08:00", push: $("hfPush").checked,
                                 stop_at: $("hfStop").value || "" } });
}
$("hfOn").onchange = hfSend; $("hfAt").onchange = hfSend; $("hfPush").onchange = hfSend; $("hfStop").onchange = hfSend;
$("hfNow").onclick = () => { send({ cmd: "hf_report" }); toast("Making the HF report from what has been heard so far…", "info"); };
const hfUrl = (type) => S.hf_daily && S.hf_daily.last && S.hf_daily.last.file &&
  `/api/hfreport?name=${encodeURIComponent(S.hf_daily.last.file)}&type=${type}&token=${encodeURIComponent(token)}`;
$("hfOpen").onclick = () => hfUrl("html") && window.open(hfUrl("html"), "_blank");
$("hfCsv").onclick = () => hfUrl("csv") && window.open(hfUrl("csv"), "_blank");
function renderHfDaily() {
  const h = S.hf_daily, el = $("hfInfo"); if (!h || !el) return;
  const ae = document.activeElement;
  if (ae !== $("hfOn")) $("hfOn").checked = !!h.on;
  if (ae !== $("hfAt")) $("hfAt").value = h.at;
  if (ae !== $("hfPush")) $("hfPush").checked = h.push !== false;
  if (ae !== $("hfStop")) $("hfStop").value = h.on ? (h.stop_at || "") : "";
  const hm = (t) => new Date(t * 1000).toLocaleString("en-GB", { weekday: "short", hour: "2-digit", minute: "2-digit", hour12: false });
  let t = "";
  if (h.on) t += h.running ? `Sweeping now (${h.sweeps} sweeps so far). ` : h.waiting ? `Paused while the radio is in use (${h.sweeps} sweeps kept) – carries on when idle. ` : "Waiting for the radio to be idle. ";
  if (h.on && h.next) t += `Next report ${hm(h.next)}. `;
  if (h.on && h.stop_at) t += `Switches itself off at ${h.stop_at}. `;
  if (h.last) t += `Last report ${hm(h.last.t)}: ${h.last.stations} stations.`;
  if (el.textContent !== t) el.textContent = t;
  $("hfOpen").hidden = $("hfCsv").hidden = !(h.last && h.last.file);
}
$("sGo").onclick = startSearch;
$("sStopBtn").onclick = () => send({ cmd: "manual" });
$("sClear").onclick = () => send({ cmd: "clear_activity" });
function renderActivity(list) {
  $("actTable").querySelector("tbody").innerHTML = (list || []).map((a) =>
    `<tr><td class="f" data-f="${a.freq}">${fmtMHz(a.freq, 5)}</td><td>${esc(a.name)}</td><td>${a.count}</td><td>${a.level}</td><td>${a.first}</td><td>${a.last}</td>
     <td><button class="btn sm" data-f="${a.freq}" data-store="1">Store</button></td></tr>`).join("") ||
    `<tr><td colspan="7" class="muted">No signals logged yet. Pick a range (or a UK quick range) and press Search, or press SRCH on the radio.</td></tr>`;
  $("actTable").querySelectorAll("[data-f]").forEach((el) => el.onclick = () => {
    if (el.dataset.store) { send({ cmd: "tune", freq: +el.dataset.f, mode: $("sMode").value }); setTimeout(() => send({ cmd: "store", bank: curBank }), 300); }
    else send({ cmd: "tune", freq: +el.dataset.f });
  });
}

/* ----- decoders ----- */
const DECTAB_GROUPS = [["VOICE", ["dsd", "tetra", "tetrapol"]],
  ["DATA &amp; MESSAGES", ["pager", "data", "acars", "vdl2", "hfdl", "aero", "adsb", "sonde", "ft8", "wspr", "rtty", "morse", "meshsdr", "ism", "funcube", "satpkt"]],
  ["PICTURES", ["wefax", "sstv", "lrpt", "metop", "goes"]]];
const DECTAB_SHORT = { dsd: "DIGITAL VOICE", tetra: "TETRA", tetrapol: "TETRAPOL", pager: "PAGER", data: "APRS / DTMF", acars: "ACARS",
  vdl2: "VDL2", hfdl: "HFDL", aero: "AERO", adsb: "ADS-B", sonde: "SONDE", ft8: "FT8 / FT4", wspr: "WSPR", rtty: "RTTY", morse: "MORSE",
  meshsdr: "MESHCORE", ism: "SENSORS", wefax: "WEFAX", sstv: "SSTV", lrpt: "METEOR LRPT", metop: "METOP", goes: "GOES" };
function renderDecoders() {
  // laid out like the DECODE panel (12 Dec): sections, short names on equal buttons, the full name in the tooltip
  const groups = DECTAB_GROUPS.map(([h, ids]) => [h, ids.map((id) => decoders.find((d) => d.id === id)).filter(Boolean)]);
  const seen = DECTAB_GROUPS.flatMap((g) => g[1]), other = decoders.filter((d) => !seen.includes(d.id));
  if (other.length) groups.push(["OTHER", other]);
  $("decBtns").innerHTML = groups.filter((g) => g[1].length).map(([h, ds]) => `<span class="q-sub">${h}</span>` +
    ds.map((d) => `<button class="key q" data-id="${d.id}" title="${esc(d.name)} – ${esc(d.help)}">${esc(DECTAB_SHORT[d.id] || d.name)}</button>`).join("")).join("");
  $("decBtns").querySelectorAll("button").forEach((b) => b.onclick = () => send({ cmd: "decoder", id: b.dataset.id, sub: $("dsdSub").value }));
  requestAnimationFrame(() => window.fitQuickKeys && window.fitQuickKeys());
  const nOk = decoders.filter((d) => d.ready).length, nMiss = decoders.length - nOk;
  $("decSummary").textContent = nMiss ? `⚠ ${nMiss} decoder program${nMiss > 1 ? "s" : ""} missing – open for details` : `Decoder programs: all ${nOk} ready`;
  $("decDetails").classList.toggle("warn", nMiss > 0);
  $("decStatus").innerHTML = decoders.map((d) => `<div class="decitem"><b>${esc(d.name)}</b>${esc(d.help)}<br>
    ${d.ready ? `<span class="ok">✔ ready</span> <span class="muted">${esc(d.path)}</span>` : `<span class="no">✖ program not found – press ⬇ Download missing decoders</span>`}</div>`).join("");
  renderState && S.freq && renderState();
}
$("decOff").onclick = () => send({ cmd: "decoder", id: "" });
$("decClear").onclick = () => { $("decLog").textContent = ""; Object.keys(DECSRC).forEach((k) => (DECSRC[k] = 0)); decHiddenText(); };
$("trunkWhich").onchange = () => send({ cmd: "trunk_list", which: $("trunkWhich").value });
$("trunkSave").onclick = () => send({ cmd: "trunk_save", which: $("trunkWhich").value, text: $("trunkText").value });
$("trunkBox").addEventListener("toggle", () => { if ($("trunkBox").open) trunkAsk(); });
setInterval(() => { if ($("trunkBox") && $("trunkBox").open) send({ cmd: "trunk_status" }); }, 2000);
$("decFetch").onclick = () => { decLine("Downloading missing decoder programs from GitHub …"); send({ cmd: "fetch_decoders" }); };
$("dsdSub").onchange = () => { if (S.decoder === "dsd") send({ cmd: "decoder", id: "dsd", sub: $("dsdSub").value }); };
/* The one DECODERS log gets lines from every receiver. Each line is tagged with its receiver and the "Show" box picks which to display. */
const DECSRC = { lband: 0, stdc: 0, discone: 0, meteor: 0 };
function decSrcOf(text, rxTag) {
  if (rxTag === "rx3") return "discone";
  if (rxTag === "rx2") return "meteor";
  if (/^Receiver 4:/.test(text || "")) return "stdc";              // the L-band dongle's own lines
  if (/^STD-C/.test(text || "")) return window.RXS && !rxListed("stdc") ? "lband" : "stdc";   // STD-C bulletins: from that dongle, or from the RSP2 when it is off
  if (/^Receiver 3:/.test(text || "")) return "discone";           // the discone's own status lines ("Receiver 3: manual radio on ...")
  if (/^(Receiver 2:|Second receiver)/.test(text || "")) return "meteor";
  return "lband";                                                  // everything else is the main radio (RSP2)
}
function decShown() { const v = $("decSrc").value; return v === "follow" ? (window.RXID || "lband") : v; }
function decHiddenText() {
  const sh = decShown(), el = $("decHidden");
  const hid = sh === "all" ? 0 : Object.keys(DECSRC).reduce((a, k) => a + (k === sh ? 0 : DECSRC[k]), 0);
  el.textContent = hid ? `· ${hid} line${hid === 1 ? "" : "s"} from the other receivers hidden` : "";
}
function decApplyFilter() {
  const log = $("decLog");
  log.dataset.show = decShown();
  decHiddenText();
  log.scrollTop = log.scrollHeight;
}
try { const v = localStorage.getItem("andysdr.decsrc"); if (v && [...$("decSrc").options].some((o) => o.value === v)) $("decSrc").value = v; } catch (e) { /* private mode */ }
$("decSrc").onchange = () => { try { localStorage.setItem("andysdr.decsrc", $("decSrc").value); } catch (e) {} decApplyFilter(); };
decApplyFilter();
/* DSD-FME prints a line for every frame. The display shows what they add up to: "DMR · CC1 · idle", "DMR · CC1 · voice TS2",
   "DMR · CC1 · data" - so a locked but quiet channel no longer looks like a dead decoder (12 Dec). */
let dsdSt = { t: 0, txt: "" };
const dsdEnc = {};   // slot -> when DSD-FME last said that slot's call is encrypted
function dsdPretty(text) {
  // an encrypted call: the display said "voice TS1" and you heard nothing - no way to tell it apart from a broken
  // voice path (13 Dec, 453.025 MHz). DSD-FME says it on its own line: "SLOT 1 TGT=… Group Encrypted Call", "ALG ID"
  const em = /SLOT\s*(\d)\b.*Encrypted|(?:^|\s)(?:ALG ID|ALGID|Key ID)\b.*?(?:SLOT|TS)\s*(\d)?/i.exec(text);
  if (em) { dsdEnc[em[1] || em[2] || "*"] = Date.now(); return null; }
  if (/no sync/i.test(text)) return Date.now() - dsdSt.t < 4000 ? null : "Digital · waiting for a signal";   // "Sync: no sync" read as system "NO"
  const m = /Sync:\s*\+?([A-Za-z0-9]+)(.*)$/.exec(text);
  if (!m) return null;
  const sys = m[1].replace(/^P25p/i, "P25 P").toUpperCase(), rest = m[2];
  // one stray sync of another system (DSD-FME trying frame types on a quiet channel showed "P25 P2 · locked") is not a lock:
  // a new system has to be seen twice within 3 s before it is shown
  if (sys !== dsdSt.sys) {
    if (dsdSt.cand !== sys || Date.now() - (dsdSt.candT || 0) > 3000) { dsdSt.cand = sys; dsdSt.candT = Date.now(); return null; }
  }
  const cc = /Color Code=(\d+)/i.exec(rest), nac = /NAC[:=]?\s*([0-9A-F]+)/i.exec(rest), ran = /RAN[:=]?\s*(\d+)/i.exec(rest);
  const slot = /\[slot(\d)\]/i.exec(rest), last = (rest.split("|").pop() || "").trim().toUpperCase();
  let st = "";
  if (/IDLE/.test(last)) st = "idle";
  else if (/^(VC|VLC|TLC|VOICE|LDU|HDU)/.test(last) || /VOICE/.test(rest.toUpperCase())) {
    st = "voice" + (slot ? " TS" + slot[1] : "");
    const et = Math.max(dsdEnc[slot ? slot[1] : "*"] || 0, dsdEnc["*"] || 0);
    if (Date.now() - et < 4000) st += " · ENCRYPTED – no audio";
  }
  else if (/CSBK|DATA|R34|R12|RATE|MBC|USBD|PI\b|CACH/.test(last)) st = "data";
  if (!st && Date.now() - dsdSt.t < 2500) return null;         // keep the last state through frames that say nothing new
  const bits = [sys, cc ? "CC" + (+cc[1]) : nac ? "NAC " + nac[1] : ran ? "RAN " + ran[1] : "", st || "locked"].filter(Boolean);
  const txt = bits.join(" · ");
  if (st === "idle" && /voice/.test(dsdSt.txt) && Date.now() - dsdSt.t < 1500) return null;   // idle frames interleave with a call's other slot
  dsdSt = { t: Date.now(), txt, sys };
  return txt;
}
function decLine(text, t, dec, rxTag) {
  const log = $("decLog");
  const atBottom = log.scrollTop + log.clientHeight >= log.scrollHeight - 20;
  const line = `[${t || new Date().toLocaleTimeString()}] ${text}\n`;
  // every line is tagged with the receiver it came from, so the "Show" box above the log can hide the others (18 Dec:
  // STD-C bulletins, SatDump progress and RTTY text all ran together in one list)
  const src = (t === undefined && dec === undefined) ? "sys" : decSrcOf(text, rxTag);
  const sp = document.createElement("span");
  sp.dataset.src = src; sp.textContent = line;
  log.appendChild(sp);                                       // add the line - not the whole log rebuilt each time (that made the box shake while decoding)
  if (src in DECSRC) DECSRC[src]++;
  if (log.childNodes.length > 1500) {
    while (log.childNodes.length > 1100) { const n = log.firstChild; if (n.dataset && n.dataset.src in DECSRC && DECSRC[n.dataset.src] > 0) DECSRC[n.dataset.src]--; log.removeChild(n); }
  }
  decHiddenText();
  if (atBottom) log.scrollTop = log.scrollHeight;
  // the display's bottom line belongs to the receiver you are looking at: the RSP2's STD-C / AERO lines showed on
  // the discone's display (8 Dec)
  // ... and the discone's "ADS-B: 7 aircraft" line showed on the RSP2's display while it was on WEFAX (9 Dec): a line
  // from the job the discone is doing (ADS-B, VDL2) belongs to the discone, everything else to the main receiver
  const dj = (typeof RXS !== "undefined" ? RXS : []).find((r) => r.id === "discone");
  const owner = rxTag === "rx3" ? "discone" : (dec && dj && dj.mode === dec ? "discone" : "lband");   // the discone's own decoder lines
  if ((window.RXID || "lband") !== owner) return;                                                       // (they showed on the RSP2's display)
  if (dec === "dsd") { const p = dsdPretty(text); if (p) lcdText($("lcdDecode"), p); return; }   // a steady status, not every raw frame
  lcdText($("lcdDecode"), text);
}

/* ----- pager messages ----- */
const PAG = { msgs: [], cfg: { aliases: {}, highlight: [] }, unseen: 0 };
const PAG_MAX_ROWS = 1000;
const pagAlias = (cap) => (PAG.cfg.aliases || {})[cap] || "";
const pagIsHl = (cap) => (PAG.cfg.highlight || []).includes(cap);
function pagMatch(m) {
  const proto = $("pagProto").value, type = $("pagType").value, q = $("pagSearch").value.trim().toLowerCase();
  if (proto && !m.proto.startsWith(proto)) return false;
  if (type && m.type !== type) return false;
  if ($("pagHideTone").checked && m.type === "Tone") return false;
  if ($("pagStarOnly").checked && !pagIsHl(m.capcode)) return false;
  if (q) {
    const hay = `${m.capcode} ${pagAlias(m.capcode)} ${m.text} ${m.channel || ""} ${m.freq ? fmtMHz(m.freq, 4) : ""}`.toLowerCase();
    if (!hay.includes(q)) return false;
  }
  return true;
}
function pagRow(m, isNew) {
  const al = pagAlias(m.capcode), hl = pagIsHl(m.capcode);
  const text = m.type === "Tone" ? '<span class="muted">(tone only – no message)</span>' : esc(m.text);
  const d0 = new Date(), today = `${d0.getFullYear()}-${String(d0.getMonth() + 1).padStart(2, "0")}-${String(d0.getDate()).padStart(2, "0")}`;
  return `<tr data-id="${m.id}" class="${hl ? "hl" : ""}${isNew ? " new" : ""}">
    <td><button class="star" data-cap="${esc(m.capcode)}" title="${hl ? "Stop highlighting" : "Highlight"} capcode ${esc(m.capcode)}">${hl ? "★" : "☆"}</button></td>
    <td class="t" title="${esc(m.date)}">${m.date && m.date !== today ? esc(m.date.slice(5)) + " " : ""}${esc(m.t)}</td>
    <td class="f" ${m.freq ? `data-f="${m.freq}"` : ""} title="${esc(m.channel || "")}">${m.freq ? fmtMHz(m.freq, 4) : "—"}</td>
    <td>${esc(m.proto)}</td>
    <td class="cap" data-q="${esc(m.capcode)}" title="Show only this capcode">${esc(m.capcode)}${m.func !== "" && m.func != null ? `<span class="muted">/${esc(m.func)}</span>` : ""}</td>
    <td class="alias" data-cap="${esc(m.capcode)}" title="Click to name this capcode">${al ? esc(al) : '<span class="muted">+ name</span>'}</td>
    <td><span class="ptype ${esc(m.type)}">${esc(m.type)}</span></td>
    <td class="msg">${text}${m.group ? `<div class="muted small">also to: ${esc(m.group)}</div>` : ""}</td></tr>`;
}
function renderPager() {
  const shown = PAG.msgs.filter(pagMatch).slice(-PAG_MAX_ROWS).reverse();
  $("pagTable").querySelector("tbody").innerHTML = shown.map((m) => pagRow(m, false)).join("") ||
    `<tr><td colspan="8" class="muted">${PAG.msgs.length ? "No messages match the filter." :
      "No pager messages yet. Tune a pager frequency (UK: try the 153.0–153.5 MHz range – the \"Pagers\" quick range in Live Activity / Search finds them) and press ▶ Start pager decoder, or leave Auto-identify on."}</td></tr>`;
  pagCount(shown.length);
  $("pagLogDir").textContent = PAG.cfg.log_dir && isLocal && PAG.cfg.logging !== false ? `Every message is also saved to ${PAG.cfg.log_dir} (one CSV file per day).` : "";
}
function pagCount(n) {
  const total = PAG.msgs.length;
  $("pagCount").textContent = n === total ? `${total} message${total === 1 ? "" : "s"}` : `${n} of ${total} shown`;
}
function pagBadge() {
  $("pagBadge").hidden = !PAG.unseen;
  $("pagBadge").textContent = PAG.unseen > 99 ? "99+" : PAG.unseen;
}
function addPager(m) {
  PAG.msgs.push(m);
  if (PAG.msgs.length > 2000) PAG.msgs.splice(0, PAG.msgs.length - 2000);
  if (!$("tab-pag").classList.contains("active")) { PAG.unseen++; pagBadge(); }
  if (pagIsHl(m.capcode)) toast(`★ ${pagAlias(m.capcode) || m.capcode}: ${m.type === "Tone" ? "(tone)" : m.text}`.slice(0, 160));
  if (!pagMatch(m)) { pagCount($("pagTable").querySelectorAll("tr[data-id]").length); return; }
  const tb = $("pagTable").querySelector("tbody");
  if (!tb.querySelector("tr[data-id]")) tb.innerHTML = "";
  tb.insertAdjacentHTML("afterbegin", pagRow(m, true));
  const rows = tb.querySelectorAll("tr[data-id]");
  for (let i = PAG_MAX_ROWS; i < rows.length; i++) rows[i].remove();
  pagCount(Math.min(rows.length, PAG_MAX_ROWS));
}
$("pagTable").addEventListener("click", (e) => {
  const star = e.target.closest(".star");
  if (star) { send({ cmd: "pager_highlight", capcode: star.dataset.cap, on: !pagIsHl(star.dataset.cap) }); return; }
  const al = e.target.closest("td.alias");
  if (al) {
    const cap = al.dataset.cap;
    const n = prompt(`Name for capcode ${cap} (leave empty to remove):`, pagAlias(cap));
    if (n !== null) send({ cmd: "pager_alias", capcode: cap, name: n.slice(0, 40) });
    return;
  }
  const cap = e.target.closest("td.cap");
  if (cap) { $("pagSearch").value = $("pagSearch").value === cap.dataset.q ? "" : cap.dataset.q; renderPager(); return; }
  const f = e.target.closest("td.f[data-f]");
  if (f) send({ cmd: "tune", freq: +f.dataset.f });
});
["pagProto", "pagType", "pagHideTone", "pagStarOnly"].forEach((id) => ($(id).onchange = renderPager));
$("pagSearch").oninput = renderPager;
$("pagClear").onclick = () => { if (confirm("Clear the pager message list? (Daily log files are kept.)")) send({ cmd: "pager_clear" }); };
$("pagStart").onclick = () => send({ cmd: "decoder", id: "pager" });


/* ----- aircraft text (ACARS) and radiosondes ----- */
const DL = { acars: [], sondes: {}, unA: 0, unS: 0, status: {}, dirA: "", dirS: "" };
const ACARS_FREQS = [131525000, 131725000, 131825000, 131550000, 130025000];
const VDL2_FREQS = [136975000, 136725000, 136775000, 136825000, 136875000, 136925000];
// short labels shown on each channel button (under the frequency), so you can tell them apart on a phone too
const ACARS_LBL = { 131525000: "Europe 2nd", 131725000: "Europe main", 131825000: "Europe 3rd", 131550000: "worldwide main", 130025000: "N. America" };
const VDL2_LBL = { 136975000: "common ch.", 136725000: "Europe", 136775000: "Europe", 136825000: "Europe", 136875000: "Europe", 136925000: "Europe" };
function chBtn(f, lbl, attrs, tip) {
  return `<button class="btn sm chbtn" ${attrs} title="${esc(tip)}">${fmtMHz(f, 3)}${lbl ? `<span class="chl">${esc(lbl)}</span>` : ""}</button>`;
}
// Inmarsat AERO channels listeners have reported on Alphasat (25 deg E). Inmarsat moves channels: check the waterfall for a narrow carrier.
const AERO_CH = [[1545126600, "p1200", "1200 bit/s - received here on 1 Jan 2027: locked in under a minute, aircraft messages decoded", "AERO 1200 ★"], [1546100000, "p1200", "1200 bit/s", "AERO 1200"], [1546115000, "p600", "600 bit/s", "AERO 600"], [1546130000, "p10500", "10500 bit/s", "AERO 10.5k"],
  [1545218200, "p600", "600 bit/s AERO data, as listed elsewhere (never locked here)", "AERO 600"], [1545223200, "p600", "600 bit/s AERO data", "AERO 600"],
  [1545900000, "p10500", "AERO-H/H+ 10500 bit/s (wider, ~10 kHz)", "AERO-H 10.5k"], [1546000000, "auto", "AERO, 600/1200 bit/s", "AERO auto"],
  [1537100000, "stdc", "STD-C ships' safety (EGC), reported - look for a ~2 kHz wide hump", "STD-C ships"], 
  // STD-C land earth station (LES) channels on Alphasat 25E, as listed by UK / Dutch listeners: each carries that station's
  // ship traffic and its own safety broadcasts. (1537.700 and 1541.450 were removed: they are the NCS of other satellites, not 25E.)
  [1539415000, "stdc", "STD-C land earth station: Burum, Netherlands (312)", "STD-C Burum NL"],
  [1539435000, "stdc", "STD-C land earth station: Puna, India (306)", "STD-C India"],
  [1539445000, "stdc", "STD-C land earth station: Aussaguel, France (321)", "STD-C France"],
  [1539455000, "stdc", "STD-C land earth station: Eik, Norway (304)", "STD-C Norway"],
  [1539465000, "stdc", "STD-C land earth station: KDDI Yamaguchi, Japan (303)", "STD-C Japan"],
  [1539485000, "stdc", "STD-C land earth station: Burum, Netherlands (302)", "STD-C Burum 2"],
  [1539705000, "stdc", "STD-C land earth station: Eik, Norway (301)", "STD-C Norway 2"],
  [0, "scan", "Scan the whole L-band (1537-1546 MHz) for live carriers"]];
const ACARS_MAX_ROWS = 300;
// ---- HFDL (HF aircraft data link): one Start button, a band picker and a list of what was heard
const HFDL_BANDS = [[2980, "3 MHz"], [3477, "3.5 MHz"], [3901, "3.9 MHz"], [4672, "4.7 MHz"], [5521, "5.5 MHz"], [5672, "5.7 MHz"], [6596, "6.6 MHz"],
  [6713, "6.7 MHz"], [8902, "8.9 MHz"], [10061, "10.1 MHz"], [11267, "11.3 MHz"], [11372, "11.4 MHz"], [13309, "13.3 MHz"], [15026, "15 MHz"],
  [17944, "17.9 MHz"], [21964, "22 MHz"]];
const HFDL = { rows: [], band: "" };
$("hfdlBand").innerHTML = '<option value="auto">AUTO (follows the time of day)</option>' + HFDL_BANDS.map(([k, l]) => `<option value="${k}">${l}</option>`).join("");
function hfdlRender() {
  const on = S.decoder === "hfdl", st = DL.status.hfdl || {};
  $("hfdlLed").className = "led" + (on ? (st.good ? " on" : " amber on") : "");
  hfdlChannels(on, st);
  $("hfdlStart").textContent = on ? "■ Stop HFDL" : "▶ Start HFDL";
  if (!on) { $("hfdlStat").textContent = "HFDL is off"; }
  else {
    const mhz = st.center_hz ? (st.center_hz / 1e6).toFixed(2) + " MHz" : "…";
    $("hfdlStat").textContent = `Listening on ${mhz} · ${st.channels || 0} channels · ${st.good || 0} good frame${st.good === 1 ? "" : "s"}` +
      (st.bad ? `, ${st.bad} damaged` : "") + (st.sync ? ` · ${st.sync} signals seen` : "") + (HFDL.band ? ` · ${HFDL.band}` : "");
  }
  const lv = $("hfdlLevels");
  if (!on || !st.per) lv.textContent = "";
  else {
    const top = st.per.slice().sort((a, b) => b.burst_db - a.burst_db).slice(0, 3).map((p) => `${p.khz} kHz +${Math.max(0, p.burst_db).toFixed(0)} dB`).join(" · ");
    const bs = st.per.reduce((a, p) => (p.rho > a.rho ? p : a), { rho: 0, khz: 0 });
    lv.textContent = `Input ${st.in_db} dB · noise ${st.floor_db} dB · loudest bursts: ${top} · best sync score ${bs.rho.toFixed(2)} (${bs.khz} kHz, a frame needs ${st.need_rho})`;
  }
  $("hfdlCount").textContent = HFDL.rows.length ? `${HFDL.rows.length} message${HFDL.rows.length === 1 ? "" : "s"}` : "";
}
function hfdlChannels(on, st) {
  const tb = $("hfdlChan").querySelector("tbody");
  $("hfdlBandName").textContent = on && st.center_hz ? `– around ${(st.center_hz / 1e6).toFixed(2)} MHz${HFDL.band ? " (" + HFDL.band + ")" : ""}` : "";
  if (!on || !st.per || !st.per.length) { tb.innerHTML = '<tr><td colspan="7" class="muted">' + (on ? "Waiting for the first readings…" : "Start HFDL to see the channels.") + "</td></tr>"; return; }
  tb.innerHTML = st.per.map((p) => {
    const w = Math.max(0, Math.min(100, p.burst_db * 5));          // 20 dB over the noise fills the bar
    const col = p.burst_db >= 6 ? "#2bb673" : p.burst_db >= 3 ? "#d9a21b" : "#5a7a8a";
    const frames = p.frames ? `${p.good} good / ${p.frames - p.good} bad` : "–";
    const ago = p.ago == null ? "–" : p.ago < 90 ? p.ago + " s ago" : Math.round(p.ago / 60) + " min ago";
    return `<tr><td>${p.khz}</td><td>${esc(p.gs || "")}</td><td>${p.level_db.toFixed(0)} dB</td>` +
      `<td><span style="display:inline-block;width:110px;height:8px;background:#1b2a33;border-radius:4px;vertical-align:middle"><span style="display:block;height:8px;width:${w}%;background:${col};border-radius:4px"></span></span> ` +
      `+${Math.max(0, p.burst_db).toFixed(0)} dB</td><td>${p.rho.toFixed(2)}</td><td>${frames}</td><td>${ago}</td></tr>`;
  }).join("");
}
function hfdlRow(m) {
  const f = (m.freq / 1000).toFixed(0);
  return `<tr><td class="t">${esc(m.t)}</td><td class="f" data-f="${m.freq}">${f}</td><td>${m.bps || ""}</td><td>${m.snr != null ? m.snr + " dB" : ""}</td>` +
    `<td>${esc(m.src)}</td><td>${esc(m.dst)}</td><td class="msg"><b>${esc(m.type)}</b>${m.text ? " – " + esc(m.text) : ""}</td></tr>`;
}
function hfdlList() { $("hfdlTable").querySelector("tbody").innerHTML = HFDL.rows.slice(-150).reverse().map(hfdlRow).join(""); hfdlRender(); }
function hfdlAdd(m) {
  HFDL.rows.push(m); if (HFDL.rows.length > 400) HFDL.rows.splice(0, HFDL.rows.length - 400);
  if ($("tab-hfdl").classList.contains("active")) hfdlList();
  else { HFDL.unseen = (HFDL.unseen || 0) + 1; const b = $("hfdlBadge"); b.textContent = HFDL.unseen; b.hidden = false; hfdlRender(); }
}
$("hfdlStart").onclick = () => send(S.decoder === "hfdl" ? { cmd: "decoder", id: "" } : { cmd: "decoder", id: "hfdl", sub: $("hfdlBand").value });
$("hfdlBand").onchange = () => { if (S.decoder === "hfdl") send({ cmd: "decoder", id: "hfdl", sub: $("hfdlBand").value }); };
setInterval(() => { if ($("tab-hfdl").classList.contains("active")) hfdlRender(); }, 2000);
/* ----- RTTY tab: the DWD weather text, kept apart from the shared decoder log ----- */
const RTTY = { rows: [], st: {}, unseen: 0 };
function rttyRender() {
  const on = S.decoder === "rtty", st = RTTY.st || {};
  $("rttyLed").className = "led" + (on ? (st.mark ? " on" : " amber on") : "");
  $("rttyStart").textContent = on ? "■ Stop RTTY" : "▶ Start RTTY";
  const el = $("rttyStat");
  if (!on) el.textContent = "RTTY is off";
  else if (!st.mark) el.textContent = "Listening – looking for the two RTTY tones…";
  else el.textContent = `Tones found at ${st.mark} and ${st.space} Hz (${st.baud} baud, ${st.shift} Hz shift)` +
    (st.snr != null ? ` · ${st.snr} dB above the noise` : "") + (st.quality != null ? ` · ${Math.round(st.quality * 100)}% clean characters` : "");
}
function rttyList() {
  const log = $("rttyLog"), atBottom = log.scrollTop + log.clientHeight >= log.scrollHeight - 20;
  log.textContent = RTTY.rows.map((r) => `${r.t}  ${r.freq ? (r.freq / 1000).toFixed(1) + " kHz  " : ""}${r.line}`).join("\n") + (RTTY.rows.length ? "\n" : "");
  if (!RTTY.rows.length) log.textContent = S.decoder === "rtty" ? "Waiting for text …" : "Nothing yet. Tune a DWD RTTY channel and press Start RTTY.";
  else if (atBottom || log.scrollTop === 0) log.scrollTop = log.scrollHeight;
  const txt = RTTY.rows.map((r) => `${r.t}  ${r.freq ? (r.freq / 1000).toFixed(1) + " kHz  " : ""}${r.line}`).join("\r\n");
  const a = $("rttySave"); if (a.dataset.url) URL.revokeObjectURL(a.dataset.url);
  a.dataset.url = a.href = URL.createObjectURL(new Blob([txt + "\r\n"], { type: "text/plain" }));
}
function rttyOn(d) {
  if (d.status) { RTTY.st = d.status; if ($("tab-rtty").classList.contains("active")) rttyRender(); return; }
  if (!d.line) return;
  RTTY.rows.push(d); if (RTTY.rows.length > 300) RTTY.rows.splice(0, RTTY.rows.length - 300);
  if ($("tab-rtty").classList.contains("active")) rttyList();
  else { RTTY.unseen++; const b = $("rttyBadge"); b.textContent = RTTY.unseen > 99 ? "99+" : RTTY.unseen; b.hidden = false; }
}
$("rttyStart").onclick = () => send({ cmd: "decoder", id: S.decoder === "rtty" ? "" : "rtty" });
$("rttyClear").onclick = () => { RTTY.rows = []; send({ cmd: "rtty_clear" }); rttyList(); };
setInterval(() => { if ($("tab-rtty").classList.contains("active")) rttyRender(); }, 2000);

/* ----- NAVTEX tab (2.3.7): ships' weather and warnings as text on 518 / 490 / 4209.5 kHz ----- */
const NVX = { rows: [], unseen: 0, timer: 0 };
// dial settings are USB, so the 1 kHz audio tone sits on the channel frequency
const NAVTEX_CH = [
  { freq: 517000, mode: "USB", name: "NAVTEX 518 kHz", tag: "NAVTEX", decoder: "" },
  { freq: 489000, mode: "USB", name: "NAVTEX 490 kHz", tag: "NAVTEX", decoder: "" },
  { freq: 4208500, mode: "USB", name: "NAVTEX 4209.5 kHz", tag: "NAVTEX", decoder: "" },
];
function nvxChan(f) { return f >= 4000000 ? "4209.5 kHz" : f >= 500000 ? "518 kHz" : "490 kHz"; }
function nvxRender() {
  const lis = S.navtex_listen, st = S.navtex;
  const led = $("nvxLed"), el = $("nvxStat");
  if (lis) {
    led.className = "led amber on";
    el.textContent = `Listening on ${lis.name}, started by the HF survey · ${lis.msgs} message${lis.msgs === 1 ? "" : "s"} so far. The survey carries on afterwards.`;
  } else if (st) {
    const rec = /^receiving/.test(st.state);
    led.className = "led" + (rec ? " on" : /^last/.test(st.state) ? " on" : st.state === "listening" ? " amber on" : "");
    el.textContent = `NAVTEX at ${(S.freq / 1000).toFixed(1)} kHz: ` + (st.state === "no NAVTEX tones" ? "no NAVTEX tones heard (yet)" : st.state) + (st.chars ? ` · ${st.chars} characters read` : "");
  } else {
    led.className = "led";
    el.textContent = "Not tuned to a NAVTEX channel. Press one of the buttons, or leave automatic listening on.";
  }
  const a = $("nvxAuto");
  if (a && document.activeElement !== a) a.checked = S.navtex_auto !== false;
  $("nvxAutoInfo").textContent = S.navtex_auto === false ? "Off: only what you tune yourself is read." :
    (S.hf_daily && S.hf_daily.on ? "On: the daily HF survey is running, so this works by itself." : "On, but it only works while the daily HF survey is switched on (SETTINGS).");
}
function nvxFetch() { send({ cmd: "msg_search", kind: "navtex", days: 30, limit: 300, tag: "navtex" }); }
function nvxRows(d) {
  // the same warning is sent again at the next slot: show it once, with how many times it was heard
  const seen = new Map(), out = [];
  for (const r of d.rows || []) {            // newest first
    const k = r.who + "|" + r.text;
    const hit = seen.get(k);
    if (hit) { hit.n++; hit.first = r.ts; continue; }
    const o = Object.assign({ n: 1, first: r.ts }, r);
    seen.set(k, o); out.push(o);
  }
  NVX.rows = out;
  nvxList();
}
function nvxTime(ts) {
  const t = new Date(ts * 1000);
  return t.toLocaleDateString([], { day: "numeric", month: "short" }) + " " + t.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}
function nvxList() {
  const box = $("nvxList");
  if (!NVX.rows.length) {
    box.innerHTML = '<div class="nvx-empty">No NAVTEX messages yet. Press one of the Tune buttons above (the HF antenna works best, at night), or leave automatic listening on and the HF survey will find them.</div>';
  } else {
    box.innerHTML = NVX.rows.map((r) => {
      const w = String(r.who || ""), stn = w.slice(0, 1), subj = w.slice(1, 2), num = w.slice(2);
      return `<div class="nvx-msg"><div class="nvx-head"><b>${esc(stn)}${esc(subj)}${esc(num)}</b><span>station ${esc(stn)}</span><span>${esc(r.to)}</span>` +
        `<span>${r.freq ? nvxChan(r.freq) : ""}</span><span>${nvxTime(r.ts)}</span>` +
        (r.n > 1 ? `<span>heard ${r.n} times since ${nvxTime(r.first)}</span>` : "") + `</div><pre class="nvx-body">${esc(r.text)}</pre></div>`;
    }).join("");
  }
  const txt = NVX.rows.map((r) => `${r.who}  ${r.to}  ${r.freq ? nvxChan(r.freq) : ""}  ${nvxTime(r.ts)}\r\n${String(r.text).replace(/\n/g, "\r\n")}\r\n`).join("\r\n");
  const a = $("nvxSave"); if (a.dataset.url) URL.revokeObjectURL(a.dataset.url);
  a.dataset.url = a.href = URL.createObjectURL(new Blob([txt], { type: "text/plain" }));
}
function nvxOn(d) {
  if ($("tab-navtex").classList.contains("active")) { clearTimeout(NVX.timer); NVX.timer = setTimeout(nvxFetch, 500); }
  else { NVX.unseen++; const b = $("nvxBadge"); b.textContent = NVX.unseen > 99 ? "99+" : NVX.unseen; b.hidden = false; }
}
document.querySelectorAll(".nvxTune").forEach((b) => { b.onclick = () => send({ cmd: "tune", freq: +b.dataset.freq, mode: "USB" }); });
$("nvxAuto").onchange = () => send({ cmd: "navtex_auto", on: $("nvxAuto").checked });
$("nvxRefresh").onclick = nvxFetch;
$("nvxBank").onchange = () => { $("nvxBank").dataset.touched = "1"; };
$("nvxAdd").onclick = () => {
  const bank = +$("nvxBank").value, b = MEM && MEM.banks[bank];
  // only name the bank when it is empty or already the NAVTEX bank - a bank you filled keeps its name
  const nameIt = b && (!Object.keys(b.channels).length || b.name === "NAVTEX");
  send({ cmd: "mem_add_many", bank, bank_name: nameIt ? "NAVTEX" : undefined, channels: NAVTEX_CH });
};
setInterval(() => { if ($("tab-navtex").classList.contains("active")) nvxRender(); }, 2000);
function dlHello(d) {
  DL.acars = d.acars || []; DL.sondes = {}; (d.sondes || []).forEach((r) => (DL.sondes[r.id] = r));
  DL.dirA = d.acars_dir || ""; DL.dirS = d.sonde_dir || "";
  DL.unA = DL.unS = 0; dlBadges(); renderAcars(); renderSondes();
}
function dlBadges() {
  const a = $("acarsBadge"), s = $("sondeBadge");
  a.hidden = !DL.unA; a.textContent = DL.unA > 99 ? "99+" : DL.unA;
  s.hidden = !DL.unS; s.textContent = DL.unS > 99 ? "99+" : DL.unS;
}
function dlStatus(d) {
  if (d.acars) DL.status.acars = d.acars;
  if (d.vdl2) DL.status.vdl2 = d.vdl2;
  if (d.hfdl) { DL.status.hfdl = d.hfdl; hfdlRender(); }
  if (d.aero) { DL.status.aero = d.aero; renderAero(); }
  if (d.sonde) DL.status.sonde = d.sonde;
  if ($("tab-acars").classList.contains("active")) acarsCount();
  if ($("tab-sonde").classList.contains("active")) sondeCount();
}
function acarsMatch(m) {
  if ($("acarsHideEmpty").checked && !m.text) return false;
  const q = $("acarsSearch").value.trim().toLowerCase();
  const d = m.dec || {};
  const extra = [d.from, d.to, d.what, ...(d.waypoints || []).map((w) => w[0])].filter(Boolean).join(" ");
  return !q || [m.reg, m.flight, m.label, m.label_name, m.text, extra].join(" ").toLowerCase().includes(q);
}
function acarsRow(m, isNew) {
  const f = m.freq ? `<td class="f" data-f="${m.freq}" title="Tune here">${fmtMHz(m.freq, 3)}</td>` : "<td>—</td>";
  return `<tr class="${isNew ? "new" : ""}" data-id="${m.id}" title="Click for details about this aircraft and message"><td class="t">${esc(m.t)}</td>${f}<td><b>${esc(m.reg || "—")}</b>${m.via ? `<span class='muted via' title='Heard on the ${m.via === "AERO" ? "Inmarsat AERO satellite link" : "VDL2 digital link"}${m.icao ? ", aircraft address " + m.icao : ""}'>${esc(m.via)}</span>` : ""}</td><td>${esc(m.flight || "")}</td>` +
    `<td class="lbl" title="${esc(m.label_name || "")}">${esc(m.label)}${m.down ? "" : " <span class='muted' title='Sent from a ground station to the aircraft'>→a/c</span>"}</td>` +
    `<td class="msg">${m.text ? esc(m.text) : '<span class="muted">(no text)</span>'}${m.more ? ' <span class="muted">…more</span>' : ""}${acarsChips(m)}</td></tr>`;
}
// What AndySDR could read out of the body: shown as small chips under the raw text.
function acarsChips(m) {
  const d = m.dec || {};
  const out = [];
  if (d.lat != null) out.push(`<span class="ac-chip pos" title="Position reported in this message: ${fmtLatLon(d.lat, d.lon)}">📍 ${esc(d.where || fmtLatLon(d.lat, d.lon))}</span>`);
  if (d.from) out.push(`<span class="ac-chip" title="Where the flight is going">${esc(d.from)} → ${esc(d.to)}</span>`);
  (d.waypoints || []).slice(0, 3).forEach(([n, t]) =>
    out.push(`<span class="ac-chip wpt" title="Navigation point named in this message">${esc(n)}${t ? " " + esc(t) : ""}</span>`));
  return out.length ? `<div class="ac-chips">${out.join("")}</div>` : "";
}
function fmtLatLon(lat, lon) {
  return `${Math.abs(lat).toFixed(3)}°${lat < 0 ? "S" : "N"} ${Math.abs(lon).toFixed(3)}°${lon < 0 ? "W" : "E"}`;
}
function acarsCount(n) {
  const st = (S.decoder === "vdl2" ? DL.status.vdl2 : DL.status.acars) || {};
  if (n == null) n = DL.acars.filter(acarsMatch).length;
  $("acarsCount").textContent = `${n} of ${DL.acars.length} message${DL.acars.length === 1 ? "" : "s"}` +
    (S.decoder === "acars" && st.level != null ? ` · signal ${st.level > 0.003 ? "present" : "none"}` : "") +
    (S.decoder === "vdl2" && st.bursts != null ? ` · VDL2: ${st.bursts} burst${st.bursts === 1 ? "" : "s"}, ${st.frames} frame${st.frames === 1 ? "" : "s"}` : "");
}
function renderAcars() {
  const shown = DL.acars.filter(acarsMatch).slice(-ACARS_MAX_ROWS).reverse();
  $("acarsTable").querySelector("tbody").innerHTML = shown.map((m) => acarsRow(m, false)).join("") ||
    `<tr><td colspan="6" class="muted">${DL.acars.length ? ($("acarsHideEmpty").checked && !$("acarsSearch").value.trim() ? `${DL.acars.length} message${DL.acars.length === 1 ? "" : "s"} received, all link tests without text. Untick <b>Hide link tests</b> above to see them.` : "No messages match the filter.") :
      "No ACARS messages yet. Click one of the frequency buttons above (UK: 131.525, 131.725 or 131.825 MHz) and press ▶ Start ACARS, or a 136 MHz button for the digital VDL2 link. A good airband antenna and a clear view help – messages arrive every few seconds near an airport or airway."}</td></tr>`;
  acarsCount(shown.length);
  $("acarsLogDir").textContent = DL.dirA && isLocal ? `Every message is also saved to ${DL.dirA} (one CSV file per day).` : "";
  $("acarsFreqs").innerHTML = ACARS_FREQS.map((f) => chBtn(f, ACARS_LBL[f] || "", `data-f="${f}"`, `ACARS (AM): ${ACARS_LBL[f] || ""}`)).join("");
  $("vdl2Freqs").innerHTML = VDL2_FREQS.map((f) => chBtn(f, VDL2_LBL[f] || "", `data-f="${f}"`, `VDL mode 2: ${VDL2_LBL[f] || ""}`)).join("");
}
function addAcars(m) {
  DL.acars.push(m);
  if (DL.acars.length > 1500) DL.acars.splice(0, DL.acars.length - 1500);
  if (!$("tab-acars").classList.contains("active")) { DL.unA++; dlBadges(); }
  if (!acarsMatch(m)) return;
  const tb = $("acarsTable").querySelector("tbody");
  if (!tb.querySelector("tr td.t")) tb.innerHTML = "";
  tb.insertAdjacentHTML("afterbegin", acarsRow(m, true));
  const rows = tb.querySelectorAll("tr");
  for (let i = ACARS_MAX_ROWS; i < rows.length; i++) rows[i].remove();
  acarsCount();
}
function sondeRow(r) {
  const age = Date.now() / 1000 - r.ts, old = age > 120;
  const pos = `<a href="https://www.openstreetmap.org/?mlat=${r.lat}&mlon=${r.lon}#map=11/${r.lat}/${r.lon}" target="_blank" rel="noopener" title="Open on a map (internet)">${r.lat.toFixed(4)}, ${r.lon.toFixed(4)}</a>`;
  const phase = r.vu < -3 && r.alt > 0 ? "▼" : r.vu > 1 ? "▲" : "";
  const from = r.dist_km != null ? `${r.dist_km} km @ ${r.bearing}°` : "—";
  const heard = age < 90 ? "now" : age < 3600 ? Math.round(age / 60) + " min ago" : new Date(r.ts * 1000).toLocaleTimeString();
  return `<tr class="${old ? "old" : ""}"><td><b><a href="https://sondehub.org/${esc(r.id)}" target="_blank" rel="noopener" title="Open on SondeHub (internet)">${esc(r.id)}</a></b> <span class="muted">${esc(r.type)}</span></td>` +
    `<td title="GPS time ${esc(r.time || "")}">${heard}</td><td>${pos}</td><td>${r.alt.toLocaleString()} m ${phase}</td><td>${r.vh} m/s</td><td>${r.vu} m/s</td><td>${r.heading}°</td><td>${r.sats}</td><td>${from}</td>` +
    `<td class="f" ${r.freq ? `data-f="${r.freq}"` : ""}>${r.freq ? fmtMHz(r.freq, 3) : "—"}</td><td>${r.n}</td></tr>`;
}
function sondeCount() {
  const n = Object.keys(DL.sondes).length, st = DL.status.sonde || {};
  $("sondeCount").textContent = `${n} balloon${n === 1 ? "" : "s"}` + (S.decoder === "sonde" && st.frames != null ? ` · ${st.frames} frames read` : "");
}
function renderSondes() {
  if (typeof renderSondeSide === "function" && $("tab-sonde").classList.contains("active")) { renderSondeSide(); sondeMapDraw(); }
  const rows = Object.values(DL.sondes).sort((a, b) => b.ts - a.ts);
  $("sondeTable").querySelector("tbody").innerHTML = rows.map(sondeRow).join("") ||
    `<tr><td colspan="11" class="muted">No balloons decoded yet. Tune to a sonde frequency (typically 400–406 MHz) and press ▶ Decode this frequency, or click one of the balloons in the air near you (right of the map). Only Vaisala RS41 sondes are read.</td></tr>`;
  sondeCount();
  $("sondeLogDir").textContent = DL.dirS && isLocal ? `Every position is also saved to ${DL.dirS} (one CSV file per day).` : "";
}
function addSonde(r) {
  DL.sondes[r.id] = r;
  if (!$("tab-sonde").classList.contains("active")) { DL.unS++; dlBadges(); }
  else renderSondes();
}
try { $("acarsHideEmpty").checked = localStorage.getItem("acarsHideEmpty") !== "0"; } catch (e) { $("acarsHideEmpty").checked = true; }
$("acarsHideEmpty").onchange = () => { try { localStorage.setItem("acarsHideEmpty", $("acarsHideEmpty").checked ? "1" : "0"); } catch (e) { /* private window */ } renderAcars(); };
$("acarsSearch").oninput = renderAcars;
$("acarsTable").addEventListener("click", (e) => {
  const f = e.target.closest("td.f[data-f]");
  if (f) { send({ cmd: "tune", freq: +f.dataset.f }); return; }
  const tr = e.target.closest("tr[data-id]");
  if (tr) acarsInfoOpen(+tr.dataset.id);
});

/* clicking a message: aircraft, route, airports and what the message is, looked up online */
let ACARS_INFO_ID = 0;
function acarsInfoOpen(id) {
  const m = DL.acars.find((x) => x.id === id); if (!m) return;
  ACARS_INFO_ID = id;
  $("acarsInfoTitle").textContent = [m.reg, m.flight].filter(Boolean).join(" · ") || "Message details";
  $("acarsInfoBody").innerHTML = acarsInfoHtml(m, null);
  $("acarsModal").hidden = false;
  send({ cmd: "acars_info", id });
}
// The parts of the body AndySDR can read, laid out, above the raw text.
function acarsReadHtml(m) {
  const d = m.dec || {}, bits = [];
  if (d.lat != null) {
    const map = `https://www.openstreetmap.org/?mlat=${d.lat}&mlon=${d.lon}#map=8/${d.lat}/${d.lon}`;
    bits.push(`<span>Position</span><span><b>${esc(d.where || fmtLatLon(d.lat, d.lon))}</b>${d.where ? ` <span class="muted">(${fmtLatLon(d.lat, d.lon)})</span>` : ""} <a href="${map}" target="_blank" rel="noopener">show on a map</a></span>`);
  }
  if (d.from) bits.push(`<span>Flying</span><span><b>${esc(d.from)}</b> to <b>${esc(d.to)}</b></span>`);
  if (d.waypoints && d.waypoints.length)
    bits.push(`<span>Navigation points</span><span>${d.waypoints.map(([n, t]) => esc(n) + (t ? ` <span class="muted">${esc(t)}</span>` : "")).join(", ")}</span>`);
  const body = (m.text || "").split(/\s*\|\s*|\n/).map((x) => x.trim()).filter(Boolean);
  const laid = body.length > 1 ? `<pre class="ai-raw">${body.map(esc).join("\n")}</pre>` : "";
  if (!bits.length && !laid) return "";
  return `<div class="ai-read"><h4>What AndySDR could read in it</h4>${bits.length ? `<div class="ai-grid">${bits.join("")}</div>` : ""}${laid}</div>`;
}

function acarsInfoShow(d) {
  if (!d || d.id !== ACARS_INFO_ID || $("acarsModal").hidden) return;
  const m = DL.acars.find((x) => x.id === d.id); if (!m) return;
  $("acarsInfoBody").innerHTML = acarsInfoHtml(m, d);
}
function acarsInfoHtml(m, d) {
  const row = (k, v) => (v ? `<span>${esc(k)}</span><span>${v}</span>` : "");
  const looking = '<span class="muted">Looking up…</span>';
  const a = (d && d.aircraft) || {}, fl = (d && d.flight) || {};
  const place = (p) => p ? esc([p.name, p.city, p.country].filter(Boolean).filter((x, i, arr) => arr.indexOf(x) === i).join(", ")) +
    ` <span class="muted">${esc([p.icao, p.iata].filter(Boolean).join(" / "))}</span>` : "";
  let h = "";
  // the message itself
  const lbl = (d && d.label) || { code: m.label, name: m.label_name, what: "" };
  h += `<div class="ai-sec"><h3>The message</h3><div class="ai-grid">
    ${row("Heard", esc(`${m.date || ""} ${m.t}`) + (m.freq ? ` on ${fmtMHz(m.freq, 3)} MHz` : "") + (m.via === "AERO" ? " (Inmarsat AERO satellite link)" : m.via ? " (VDL2 digital link)" : " (ACARS)"))}
    ${row("Sent", d ? esc(d.direction) : (m.down ? "from the aircraft" : "from the ground to the aircraft"))}
    ${row("Type", `<b>${esc(lbl.code || "–")}</b> ${esc(lbl.name || "")}`)}
    ${row("What it is", esc(lbl.what || ""))}
    ${row("Sent by", esc(((m.dec || {}).what) || ""))}
    </div>${acarsReadHtml(m)}${m.text ? `<pre class="ai-raw">${esc(m.text)}</pre>` : '<p class="muted">This message has no text.</p>'}</div>`;
  // the aircraft
  const typ = [a.maker && a.type && !a.type.toLowerCase().includes(a.maker.toLowerCase()) ? a.maker : "", a.type].filter(Boolean).join(" ");
  h += `<div class="ai-sec"><h3>The aircraft</h3><div class="ai-plane">
    ${a.photo ? `<a href="${esc(a.photo_link || a.photo)}" target="_blank" rel="noopener"><img src="${esc(a.photo)}" alt="Photo of ${esc(m.reg || "the aircraft")}"></a>` : ""}
    <div class="ai-grid">
      ${row("Registration", `<b>${esc(m.reg || a.reg || "–")}</b>`)}
      ${row("Aircraft", typ ? esc(typ) + (a.tcode ? ` <span class="muted">(${esc(a.tcode)})</span>` : "") : (d ? "" : looking))}
      ${row("Owner / operator", esc(a.owner || ""))}
      ${row("Country", esc(a.owner_country || ""))}
      ${row("Radio address", esc(a.hex || m.icao || ""))}
      ${a.photographer ? row("Photo", "© " + esc(a.photographer) + " (planespotters.net)") : ""}
    </div></div>
    ${d && !typ && d.online ? '<p class="muted small">No details found online for this aircraft.</p>' : ""}</div>`;
  // the flight
  if (m.flight) {
    const fromTo = fl.origin || fl.dest ? `<div class="ai-route">${place(fl.origin) || "?"} &nbsp;→&nbsp; ${place(fl.dest) || "?"}</div>` : "";
    h += `<div class="ai-sec"><h3>The flight</h3><div class="ai-grid">
      ${row("Flight", `<b>${esc(m.flight)}</b>` + (fl.callsign && fl.callsign !== m.flight ? ` <span class="muted">radio callsign ${esc(fl.callsign)}</span>` : ""))}
      ${row("Airline", esc(fl.airline || ""))}
      ${!fromTo && fl.route ? row("Route", esc(fl.route)) : ""}
      </div>${fromTo}${!d ? looking : !fl.route && !fl.origin && d.online ? '<p class="muted small">This flight\'s route isn\'t in the online database (charter, cargo or positioning flights often aren\'t).</p>' : ""}
      <p class="muted small">The route is the flight's usual timetable route, so on a rare day it can differ.</p></div>`;
  }
  // airports named in the text
  if (d && d.airports && d.airports.length) {
    h += `<div class="ai-sec"><h3>Airports in this message</h3><div class="ai-grid">
      ${d.airports.map((p) => row(p.icao, esc(p.name) + (p.country ? ` <span class="muted">${esc(p.country)}</span>` : ""))).join("")}</div></div>`;
  }
  if (d && d.error) h += `<p class="muted">${esc(d.error)}</p>`;
  if (d && !d.online) h += '<p class="muted small">Online lookups are switched off (ADS-B tab settings), so only what was received is shown.</p>';
  return h;
}
$("acarsInfoClose").onclick = () => ($("acarsModal").hidden = true);
$("acarsModal").addEventListener("click", (e) => { if (e.target === $("acarsModal")) $("acarsModal").hidden = true; });
$("sondeTable").addEventListener("click", (e) => { const f = e.target.closest("td.f[data-f]"); if (f) send({ cmd: "tune", freq: +f.dataset.f }); });
$("acarsFreqs").addEventListener("click", (e) => { const b = e.target.closest("button[data-f]"); if (b) { send({ cmd: "tune", freq: +b.dataset.f, mode: "AM" }); setTimeout(() => send({ cmd: "decoder", id: "acars" }), 150); } });
$("acarsStart").onclick = () => {                      // ACARS is only on 129-137 MHz: from anywhere else, go to the main European channel first
  const f = vfoFreq(), there = f >= 129e6 && f <= 137e6;
  if (!there) send({ cmd: "tune", freq: 131725000, mode: "AM" });
  setTimeout(() => send({ cmd: "decoder", id: "acars" }), there ? 0 : 150);
};
$("vdl2Freqs").addEventListener("click", (e) => { const b = e.target.closest("button[data-f]"); if (b) { send({ cmd: "tune", freq: +b.dataset.f, mode: "DIG25" }); setTimeout(() => send({ cmd: "decoder", id: "vdl2" }), 150); } });
$("vdl2Start").onclick = () => send({ cmd: "decoder", id: "vdl2" });
$("aeroFreqs").innerHTML = AERO_CH.map((c) => c[1] === "scan" ? `<button class="btn sm" data-m="scan" title="${c[2]}">🔍 Scan L-band</button>` : chBtn(c[0], c[3] || "", `data-f="${c[0]}" data-m="${c[1]}"`, `Reported on Alphasat (25°E): ${c[2]}. Channels move – check the waterfall for a narrow carrier.`)).join("");
// The L-band panel drives Receiver 4 (the dongle on the L-band patch) whenever it is set up: the RSP2 is HF only.
// (14 Dec: a channel button started AERO on the RSP2 at 1545.218 while the screen showed Receiver 4 on 1537.100, so the
// frequency, the status and the lit button all disagreed.)
const lbRx4 = () => !!(window.RX4S && (RX4S.enabled || S.hf_only));   // on, or the RSP2 is HF only so it is the L-band receiver
const RX4_MODES = ["stdc", "auto", "p600", "p1200", "p10500"];
function lbStopRsp2Aero() { if (S.decoder === "aero" && S.hf_only) send({ main: true, cmd: "decoder", id: "" }); }
// the channel button you are tuned to is lit (within 3 kHz: AERO / STD-C carriers sit a little off their nominal)
setInterval(() => {
  const f = S && S.freq, fl = lbRx4() ? +RX4S.freq : f;
  document.querySelectorAll("#aeroFreqs button[data-f], #acarsFreqs button[data-f], #vdl2Freqs button[data-f]").forEach((b) => {
    const ff = b.closest("#aeroFreqs") ? fl : f;
    const on = !!ff && Math.abs(+b.dataset.f - ff) < 3000;
    if (b.classList.contains("on") !== on) b.classList.toggle("on", on);
  });
}, 1000);
$("aeroFreqs").addEventListener("click", (e) => {
  const sb = e.target.closest('button[data-m="scan"]'); if (sb) { if (window.lbandScan) lbandScan(); return; }
  const b = e.target.closest("button[data-f]"); if (!b) return;
  $("aeroMode").value = b.dataset.m;
  b.blur();                                   // the lit button is the channel tuned, not the one last clicked
  if (lbRx4()) {
    lbStopRsp2Aero();
    send({ cmd: "rx4_cfg", enabled: true, freq: +b.dataset.f, mode: RX4_MODES.includes(b.dataset.m) ? b.dataset.m : "auto" });
    if (window.RXID !== "stdc") setRxView("stdc");
    return;
  }
  send({ cmd: "tune", freq: +b.dataset.f, mode: "DIG25" });
  setTimeout(() => send({ cmd: "decoder", id: "aero", sub: b.dataset.m }), 150);
});
$("aeroStart").onclick = () => {
  if (lbRx4()) {                                           // Receiver 4: start / stop the dongle; never the RSP2
    lbStopRsp2Aero();
    const on = !!(window.RX4S && RX4S.enabled && RX4S.running);
    send(on ? { cmd: "rx4_cfg", enabled: false } : { cmd: "rx4_cfg", enabled: true, mode: $("aeroMode").value });
    return;
  }
  S.decoder === "aero" ? send({ main: true, cmd: "decoder", id: "" }) : send({ cmd: "decoder", id: "aero", sub: $("aeroMode").value });
};
$("aeroMode").onchange = () => {
  if (lbRx4()) { send({ cmd: "rx4_cfg", mode: $("aeroMode").value }); return; }
  if (S.decoder === "aero") send({ cmd: "decoder", id: "aero", sub: $("aeroMode").value });
};
$("rx4CentreBtn").onclick = () => send({ cmd: "rx4_centre" });
$("rx4Hold").onchange = () => { send({ cmd: "rx4_cfg", hold: $("rx4Hold").checked }); toast($("rx4Hold").checked ? "Hold on – a locked STD-C signal can no longer be moved by the spectrum" : "Hold off – you can move the STD-C tuning by hand", "info"); };
$("aeroCentre").onclick = () => send({ cmd: lbRx4() && (S.hf_only || S.decoder !== "aero") ? "rx4_centre" : "aero_centre" });   // the L-band receiver (Receiver 4) has its own

// ===== Signal meter: a live SNR graph for aiming the L-band aerial. Reads the AERO/STD-C SNR (locked) or the carrier's
// dB-above-noise (searching), keeps 3 minutes, and marks the best since reset so you can peak the aerial by eye. =====
const SNR_PEAK = { buf: [], max: null, maxT: 0, span: 180000 };
let SIG_METER = (() => { try { return localStorage.getItem("andysdr.sigmeter") === "1"; } catch (e) { return false; } })();
// SNR of the tuned signal straight from the spectrum: the peak in a narrow window at the VFO, minus the noise floor
// (the median of the whole span). Works on any band / receiver. Bytes map SPEC_MIN..SPEC_MAX dB, so one byte = ~0.47 dB.
function snrFromSpectrum() {
  if (!spec || !spec.data || !spec.data.length) return null;
  const d = spec.data, n = d.length;
  const f0 = spec.center - spec.fs / 2, binHz = spec.fs / n;
  const vf = spec.freq || S.freq || spec.center;        // the receiver you view: S.freq is the RSP2's, so this was blank on the discone (24 Dec)
  const c = Math.round((vf - f0) / binHz);
  if (c < 0 || c >= n) return null;
  const w = Math.max(2, Math.round(6000 / binHz));      // look ±6 kHz around the VFO for the signal peak
  let peak = -1e9;
  for (let i = Math.max(0, c - w); i <= Math.min(n - 1, c + w); i++) if (d[i] > peak) peak = d[i];
  const sorted = Float32Array.from(d).sort();
  const floor = sorted[Math.floor(n * 0.4)];            // 40th percentile ≈ the noise floor, ignoring signals
  return Math.max(0, (peak - floor) * (120 / 255));     // dB above the noise
}
function snrPeakSample() {
  const box = $("snrPeakBox"); if (!box) return;
  const st = (DL.status && DL.status.aero) || {}, aero = S.decoder === "aero" && st.running;
  box.hidden = !SIG_METER;
  if (!SIG_METER) return;
  let v = null;
  if (aero && st.state === "locked" && st.snr != null) v = st.snr;        // the decoder's own figure is best when locked
  else if (aero && st.off_snr != null) v = st.off_snr;
  else if (window.RXID === "meteor" && typeof RX2 !== "undefined" && RX2.live && RX2.live.on && RX2.live.snr != null) v = RX2.live.snr;
  //   ^ the dipole on a satellite pass: its own figure measures the whole wide signal (Meteor is 120 kHz across), which
  //     the narrow peak search below cannot - so the graph can be used to turn the aerial during a pass
  else v = snrFromSpectrum();                            // any other band/receiver: measure it off the spectrum
  const now = performance.now();
  if (v != null && isFinite(v)) {
    SNR_PEAK.buf.push({ t: now, v });
    while (SNR_PEAK.buf.length && now - SNR_PEAK.buf[0].t > SNR_PEAK.span) SNR_PEAK.buf.shift();
    if (SNR_PEAK.max == null || v > SNR_PEAK.max) { SNR_PEAK.max = v; SNR_PEAK.maxT = now; }
    const nn = $("snrPeakNow"), mx = $("snrPeakMax");
    if (nn) nn.textContent = v.toFixed(1);
    if (mx) mx.textContent = SNR_PEAK.max.toFixed(1);
  }
  snrPeakDraw();
}
function snrPeakDraw() {
  const c = $("snrPeakGraph"); if (!c || c.offsetParent === null) return;
  const dpr = window.devicePixelRatio || 1, W = c.clientWidth, H = c.clientHeight;
  if (c.width !== Math.round(W * dpr)) c.width = Math.round(W * dpr);
  if (c.height !== Math.round(H * dpr)) c.height = Math.round(H * dpr);
  const g = c.getContext("2d"); g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, W, H);
  const b = SNR_PEAK.buf, now = performance.now();
  const peak = SNR_PEAK.max == null ? 20 : SNR_PEAK.max;
  const hi = Math.max(20, Math.ceil((peak + 3) / 5) * 5), lo = 0;
  const x = (t) => W - ((now - t) / SNR_PEAK.span) * W;
  const y = (v) => H - ((Math.max(lo, Math.min(hi, v)) - lo) / (hi - lo)) * H;
  const css = getComputedStyle(document.body);
  const accent = (css.getPropertyValue("--neon") || css.getPropertyValue("--accent") || "#5aa9ff").trim();
  g.strokeStyle = "rgba(255,255,255,.08)"; g.lineWidth = 1; g.font = "10px Consolas, monospace"; g.fillStyle = "rgba(255,255,255,.35)";
  for (let db = lo; db <= hi; db += 5) { const yy = y(db); g.beginPath(); g.moveTo(0, yy); g.lineTo(W, yy); g.stroke(); g.fillText(db + "", 2, yy - 2); }
  if (SNR_PEAK.max != null) {                           // dashed "best so far" line
    g.strokeStyle = "rgba(120,220,160,.7)"; g.setLineDash([5, 4]); g.beginPath(); g.moveTo(0, y(SNR_PEAK.max)); g.lineTo(W, y(SNR_PEAK.max)); g.stroke(); g.setLineDash([]);
  }
  if (b.length > 1) {
    g.strokeStyle = accent; g.lineWidth = 2; g.beginPath();
    for (let i = 0; i < b.length; i++) { const px = x(b[i].t), py = y(b[i].v); i ? g.lineTo(px, py) : g.moveTo(px, py); }
    g.stroke();
    const last = b[b.length - 1]; g.fillStyle = accent; g.beginPath(); g.arc(x(last.t), y(last.v), 3, 0, 7); g.fill();
  }
}
if ($("snrPeakReset")) $("snrPeakReset").onclick = () => { SNR_PEAK.buf = []; SNR_PEAK.max = null; const mx = $("snrPeakMax"); if (mx) mx.textContent = "–"; snrPeakDraw(); };
if ($("sigMeterOn")) {
  $("sigMeterOn").checked = SIG_METER;
  $("sigMeterOn").onchange = () => { SIG_METER = $("sigMeterOn").checked; try { localStorage.setItem("andysdr.sigmeter", SIG_METER ? "1" : "0"); } catch (e) { /* private */ }
    if (!SIG_METER) { SNR_PEAK.buf = []; SNR_PEAK.max = null; } const b = $("snrPeakBox"); if (b) b.hidden = !SIG_METER; };
}
setInterval(snrPeakSample, 250);

function renderAero() {
  const st = DL.status.aero || {}, on = S.decoder === "aero" && st.running, led = $("aeroLed"), el = $("aeroStat");
  // Receiver 4 (spare dongle on the L-band patch) runs the L-band: the button, light, status and mode follow it, so the
  // panel shows one receiver, not the RSP2's state over Receiver 4's frequency (14 Dec)
  const r4 = window.RX4S, use4 = lbRx4() && (S.hf_only || S.decoder !== "aero");
  $("aeroStart").textContent = use4 ? (r4.running ? "■ Stop L-band" : "▶ Start L-band") : (S.decoder === "aero" ? "■ Stop AERO" : "▶ Start AERO");
  $("aeroCentre").disabled = use4 ? !(r4.running && r4.off_hz != null) : (!on || st.off_hz == null);   // Receiver 4: moves the frequency onto the carrier once one is measured (it also follows a small drift by itself)
  if (use4 && r4.mode && $("aeroMode").value !== r4.mode && document.activeElement !== $("aeroMode")) $("aeroMode").value = r4.mode;
  const bk0 = $("aeroBack"); if (use4 && bk0) bk0.hidden = true;
  if (use4) {
    const k4 = !!r4.locked;
    if (!r4.running) {
      led.className = "led lockled"; const b0 = $("aeroLock"); if (b0) b0.hidden = true;
      el.textContent = " Receiver 4 (L-band dongle) is off – press ▶ Start L-band"; el.style.color = ""; return;
    }
    led.className = "led lockled" + (k4 ? " locked on" : " red on");
    const b4 = $("aeroLock"); if (b4) { b4.hidden = false; b4.textContent = k4 ? "LOCKED" : "NOT LOCKED"; b4.className = "lockbadge" + (k4 ? " ok" : ""); }
    el.textContent = ` Receiver 4 (dongle) · ${r4.mode && r4.mode !== "stdc" ? "AERO" : "STD-C"} ${k4 ? "LOCKED" : (r4.doing || "searching")}` +
      (r4.snr != null ? ` · SNR ${(+r4.snr).toFixed(1)} dB` : "") + ` · ${r4.messages || 0} message${r4.messages === 1 ? "" : "s"}`;
    el.style.color = k4 ? "var(--ok)" : "";
    return;
  }
  const lk = on && st.state === "locked";
  led.className = "led lockled" + (lk ? " locked on" : on ? " red on" : "");
  const bd = $("aeroLock"); if (bd) { bd.hidden = !on; bd.textContent = lk ? "LOCKED" : "NOT LOCKED"; bd.className = "lockbadge" + (lk ? " ok" : ""); }
  // "back to last lock": offered (never done for you) when this channel is not locked and another one was
  let bk = $("aeroBack");
  if (!bk && bd) { bk = document.createElement("button"); bk.id = "aeroBack"; bk.className = "btn sm"; bk.hidden = true; bd.insertAdjacentElement("afterend", bk);
    bk.onclick = () => { const L = S.aero_last_lock; if (!L) return; send({ main: true, cmd: "tune", freq: L.freq, mode: "DIG25" }); setTimeout(() => send({ main: true, cmd: "decoder", id: "aero", sub: L.sub || "auto" }), 200); }; }
  if (bk) {
    const L = S.aero_last_lock, show = on && !lk && L && L.freq && Math.abs(L.freq - (S.freq || 0)) > 5000;
    bk.hidden = !show;
    if (show) { const t = `↩ Back to last lock ${fmtMHz(L.freq, 3)}`; if (bk.textContent !== t) bk.textContent = t;
      bk.title = `Last locked ${new Date(L.t * 1000).toLocaleString()} – AndySDR never moves you there by itself`; }
  }
  if (!on) { el.textContent = S.decoder === "aero" ? " Starting SatDump…" : ""; return; }
  const rate = st.bps ? `${st.bps} bit/s` : "", off = st.off_hz != null ? `${st.off_hz > 0 ? "+" : ""}${Math.round(st.off_hz)} Hz` : "";
  const q = (v, good, lbl) => (v == null ? "" : ` · ${lbl} ${v}`);
  if (st.state === "starting") el.textContent = " Starting SatDump…";
  else if (st.state === "locked") {
    const k = st.kinds || {}, parts = [];
    if (st.codec) aeroCodecGate(st.codec);             // a voice codec has been added by hand: warn + ask to acknowledge
    if (k.acars) parts.push(`${k.acars} ACARS`);
    if (k.logon) parts.push(`${k.logon} log-on`);
    if (k.system) parts.push(`${k.system} system`);
    if (k.voice) parts.push(st.codec ? `${k.voice} voice` : `${k.voice} voice (not decoded)`);
    const act = parts.length ? ` · decoding: ${parts.join(", ")}` : (st.frames ? ` · ${st.frames} frames` : " · locked, waiting for traffic");
    el.textContent = ` LOCKED · ${rate}${q(st.ber, 0.22, "bit-error rate")}${st.ber != null ? (st.ber < 0.22 ? " (good)" : " (poor)") : ""}${q(st.snr, 0, "SNR")}${st.snr != null ? " dB" : ""} · ${st.messages} message${st.messages === 1 ? "" : "s"}${act}` +
      (st.off_hz != null && Math.abs(st.off_hz) > 100 ? ` · carrier ${off} from the cursor – press ⌖` : "");
  }
  else if (st.state === "carrier")
    el.textContent = ` Carrier found ${off} from the cursor (${st.off_snr} dB above the noise) – press ⌖ Centre on carrier · not locked yet at ${rate}${st.auto ? " (AUTO is trying the rates)" : ""}`;
  else el.textContent = ` Searching ${rate}${st.auto ? " (AUTO)" : ""} – click a narrow carrier on the waterfall near 1545–1547 MHz, then wait about a minute`;
  el.style.color = st.state === "locked" ? "var(--ok)" : "";
}
// A voice codec was found in AndySDR's folder (nobody ships one with it).  Warn once and require an acknowledgement
// that the user will use it responsibly and lawfully.  AndySDR still does not decode calls itself.
function aeroCodecGate(name) {
  if (window._aeroCodecOk) return;
  if (sessionStorage.getItem("andysdr_codec_ack") === "1") { window._aeroCodecOk = true; return; }
  if (window._aeroCodecAsking) return;
  window._aeroCodecAsking = true;
  const ok = confirm("A voice codec (" + name + ") has been added to AndySDR.\n\n" +
    "Satellite voice calls are private communications. In the UK the Wireless Telegraphy Act 2006 restricts obtaining " +
    "information from messages you are not the intended recipient of, and disclosing it.\n\n" +
    "AndySDR does not decode calls itself. If you use a codec to do so, you are responsible for using it lawfully and " +
    "responsibly, and for not sharing what you hear.\n\nClick OK to acknowledge, or Cancel.");
  window._aeroCodecAsking = false;
  if (ok) { window._aeroCodecOk = true; try { sessionStorage.setItem("andysdr_codec_ack", "1"); } catch (e) { /* */ } }
  else toast("Not acknowledged — AndySDR will keep showing voice channels as active but not decoded.", "info");
}
$("sondeStart").onclick = () => send({ cmd: "decoder", id: "sonde" });
const SND = { hub: [], t: 0, tiles: new Map(), hit: [] };
const compass8 = (b) => ["N", "NE", "E", "SE", "S", "SW", "W", "NW"][Math.round(b / 45) % 8];
$("sondeHub").onclick = () => { SND.t = 0; sondeHubAsk(); };
function sondeHubAsk() { if (Date.now() - SND.t > 50000) { SND.t = Date.now(); send({ cmd: "sondehub_now" }); } }
setInterval(() => { if ($("tab-sonde").classList.contains("active")) sondeHubAsk(); }, 10000);
function onSondeHub(d) {
  const el = $("sondeHubList");
  if (d.error) { SND.err = d.error; renderSondeSide(); return; }
  SND.err = ""; SND.hub = d.rows || [];
  renderSondeSide(); sondeMapDraw();
}
function renderSondeSide() {
  const el = $("sondeHubList"), mine = DL.sondes || {};
  const rows = SND.hub.slice();
  for (const r of Object.values(mine)) if (!rows.some((x) => x.serial === r.id) && Date.now() / 1000 - r.ts < 600)
    rows.push({ serial: r.id, freq: r.freq, km: r.dist_km, bearing: r.bearing, alt: r.alt, climb: r.vu, lat: r.lat, lon: r.lon, speed: r.vh, heading: r.heading, age: 0 });
  rows.sort((a, b) => (a.km ?? 1e9) - (b.km ?? 1e9));
  el.innerHTML = rows.length ? rows.map((r) => {
    const here = !!mine[r.serial], w = [];
    if (r.temp != null) w.push(`🌡 ${r.temp} °C`);
    if (r.humidity != null) w.push(`💧 ${r.humidity}%`);
    if (r.pressure != null) w.push(`⏲ ${r.pressure} hPa`);
    if (r.speed != null) w.push(`🌬 ${Math.round(r.speed * 3.6)} km/h${r.heading != null ? " to " + compass8(r.heading) : ""}`);
    const up = r.climb > 1 ? `▲ ${r.climb} m/s` : r.climb < -1 ? `▼ ${Math.abs(r.climb)} m/s (falling)` : "";
    return `<div class="snd-card${here ? " here" : ""}" data-f="${r.freq || ""}" title="Click to tune ${r.freq ? (r.freq / 1e6).toFixed(3) + " MHz" : ""} and decode">
      <div class="t"><b>${here ? "📡 " : ""}${esc(r.serial)}</b><span class="mono">${r.freq ? (r.freq / 1e6).toFixed(3) + " MHz" : ""}</span></div>
      <div>${r.km != null ? Math.round(r.km) + " km " + (r.bearing != null ? compass8(r.bearing) : "") : ""} · ${(r.alt / 1000).toFixed(1)} km up ${up}</div>
      ${w.length ? `<div class="w">${w.map((x) => `<span>${x}</span>`).join("")}</div>` : ""}</div>`;
  }).join("") : `<span class="muted small">${SND.err ? esc(SND.err) : "No balloons in the air within 350 km just now. UK launches are about 11:15 and 23:15 UTC."}</span>`;
}
$("sondeHubList").addEventListener("click", (e) => { const b = e.target.closest(".snd-card[data-f]"); if (b && +b.dataset.f) { send({ cmd: "tune", freq: +b.dataset.f, mode: "NFM" }); setTimeout(() => send({ cmd: "decoder", id: "sonde" }), 300); } });
function sondeMapDraw() {
  const c = $("sondeMap"); if (!c || !$("tab-sonde").classList.contains("active")) return;
  const r = c.parentElement.getBoundingClientRect(), dpr = window.devicePixelRatio || 1;
  const w = Math.max(300, Math.round(r.width)), h = Math.max(200, Math.round(r.height));
  if (c.width !== Math.round(w * dpr) || c.height !== Math.round(h * dpr)) { c.width = Math.round(w * dpr); c.height = Math.round(h * dpr); }
  const ctx = c.getContext("2d"); ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  const home = adsRef();
  const pts = [];
  for (const b of SND.hub) pts.push({ lat: b.lat, lon: b.lon, id: b.serial, b, here: false });
  for (const s of Object.values(DL.sondes || {})) { const p = pts.find((x) => x.id === s.id); if (p) { p.here = true; p.s = s; } else pts.push({ lat: s.lat, lon: s.lon, id: s.id, s, here: true }); }
  // fit: home plus every balloon, with a margin
  const all = pts.map((p) => [p.lat, p.lon]).concat(home ? [home] : []);
  if (!all.length) all.push([52.5, -1.5]);
  let z = 9; const cLat = all.reduce((a, p) => a + p[0], 0) / all.length, cLon = all.reduce((a, p) => a + p[1], 0) / all.length;
  for (; z > 3; z--) { const xs = all.map((p) => adsMx(p[1], z)), ys = all.map((p) => adsMy(p[0], z)); if (Math.max(...xs) - Math.min(...xs) < w * 0.8 && Math.max(...ys) - Math.min(...ys) < h * 0.8) break; }
  const ox = adsMx(cLon, z) - w / 2, oy = adsMy(cLat, z) - h / 2, P = (la, lo) => [adsMx(lo, z) - ox, adsMy(la, z) - oy];
  ctx.fillStyle = "#1c2530"; ctx.fillRect(0, 0, w, h);
  const n = 2 ** z; ctx.save(); if ("filter" in ctx) ctx.filter = "invert(1) hue-rotate(180deg) brightness(.9) saturate(.5)";
  for (let tx = Math.floor(ox / 256); tx <= Math.floor((ox + w) / 256); tx++) for (let ty = Math.max(0, Math.floor(oy / 256)); ty <= Math.min(n - 1, Math.floor((oy + h) / 256)); ty++) {
    const key = `${z}/${((tx % n) + n) % n}/${ty}`; let im = SND.tiles.get(key);
    if (!im) { if (SND.tiles.size > 300) SND.tiles.delete(SND.tiles.keys().next().value); im = new Image(); im.src = `https://tile.openstreetmap.org/${key}.png`; im._ok = false; im.onload = () => { im._ok = true; sondeMapDraw(); }; SND.tiles.set(key, im); }
    if (im._ok) ctx.drawImage(im, Math.round(tx * 256 - ox), Math.round(ty * 256 - oy), 257, 257);
  }
  ctx.restore();
  ctx.fillStyle = "rgba(0,0,0,.55)"; ctx.fillRect(w - 168, h - 17, 168, 17); ctx.fillStyle = "#cfd6df"; ctx.font = "10px sans-serif"; ctx.textAlign = "right"; ctx.fillText("© OpenStreetMap contributors", w - 5, h - 5);
  let hx, hy; if (home) [hx, hy] = P(home[0], home[1]);
  SND.hit = [];
  const boxes = [];            // labels already drawn: a new label moves down (then up) until it is clear of them
  const place = (x, y, wd) => {
    for (const dy of [0, 14, -14, 28, -28, 42, -42, 56, -56]) {
      const b = [x + 13, y - 16 + dy, wd, 13];
      if (!boxes.some(o => b[0] < o[0] + o[2] && o[0] < b[0] + b[2] && b[1] < o[1] + o[3] && o[1] < b[1] + b[3])) { boxes.push(b); return dy; }
    }
    boxes.push([x + 13, y - 16, wd, 13]); return 0;
  };
  for (const p of pts) {
    if (p.s && p.s.track && p.s.track.length > 1) { ctx.strokeStyle = "rgba(77,219,122,.8)"; ctx.lineWidth = 2; ctx.beginPath(); p.s.track.forEach((t, i) => { const [x, y] = P(t[0], t[1]); i ? ctx.lineTo(x, y) : ctx.moveTo(x, y); }); ctx.stroke(); }
    const [x, y] = P(p.lat, p.lon);
    if (home) { ctx.strokeStyle = "rgba(150,190,230,.45)"; ctx.setLineDash([4, 4]); ctx.lineWidth = 1; ctx.beginPath(); ctx.moveTo(hx, hy); ctx.lineTo(x, y); ctx.stroke(); ctx.setLineDash([]); }
    ctx.font = "15px sans-serif"; ctx.textAlign = "center"; ctx.fillText("🎈", x, y + 5);
    if (p.here) { ctx.strokeStyle = "#4ddb7a"; ctx.lineWidth = 2; ctx.beginPath(); ctx.arc(x, y, 11, 0, 7); ctx.stroke(); }
    const alt = p.s ? p.s.alt : p.b.alt, km = p.b ? p.b.km : p.s.dist_km;
    ctx.font = "11px sans-serif"; ctx.textAlign = "left";
    const lab = `${p.id} · ${(alt / 1000).toFixed(1)} km up${km != null ? " · " + Math.round(km) + " km" : ""}`;
    const lw = ctx.measureText(lab).width + 6, dy = place(x, y, lw);
    if (dy) { ctx.strokeStyle = "rgba(230,237,243,.5)"; ctx.lineWidth = 1; ctx.beginPath(); ctx.moveTo(x + 8, y - 4); ctx.lineTo(x + 13, y - 10 + dy); ctx.stroke(); }
    ctx.fillStyle = "rgba(11,14,18,.6)"; ctx.fillRect(x + 11, y - 17 + dy, lw, 14);
    ctx.fillStyle = "#e6edf3"; ctx.fillText(lab, x + 14, y - 6 + dy);
    SND.hit.push([x, y, p]);
  }
  if (home) { ctx.fillStyle = "#4ddb7a"; ctx.beginPath(); ctx.arc(hx, hy, 5, 0, 7); ctx.fill(); ctx.strokeStyle = "#0b0e12"; ctx.lineWidth = 1.5; ctx.stroke(); }
  $("sondeMapInfo").textContent = pts.length ? `${pts.length} balloon${pts.length === 1 ? "" : "s"} · ${Object.keys(DL.sondes || {}).length} heard by AndySDR` : "No balloons up near you just now";
}
window.addEventListener("resize", () => sondeMapDraw());
$("acarsClear").onclick = () => { if (confirm("Clear the aircraft text list? (Daily log files are kept.)")) send({ cmd: "datalink_clear", which: "acars" }); };
$("sondeClear").onclick = () => { if (confirm("Clear the balloon list? (Daily log files are kept.)")) send({ cmd: "datalink_clear", which: "sondes" }); };
setInterval(() => { if ($("tab-sonde").classList.contains("active")) renderSondes(); }, 15000);


/* ----- ADS-B aircraft ----- */
const ADS = { list: [], trails: new Map(), cfg: {}, stats: {}, sel: null, sort: { k: "seen", d: 1 },
  view: { lat: 54.0, lon: -2.0, z: 5, user: false, fitN: 0 }, tiles: new Map(), raf: 0, emSeen: new Set(), hit: [], hitBox: null };
const ADS_EMER = { "7500": "hijack", "7600": "radio failure", "7700": "emergency" };
const ADS_SQK = { "7000": "VFR conspicuity (no controller)", "7001": "military low-level", "7004": "aerobatics", "7010": "circuit flying", "2000": "IFR, no code assigned",
  "1200": "VFR (US)", "7500": "hijack", "7600": "radio failure", "7700": "general emergency", "0020": "air ambulance / rescue helicopter", "7616": "police air support" };
const ADS_CAT = { A1: "Light (under 15,500 lb)", A2: "Small (15,500–75,000 lb)", A3: "Large (75,000–300,000 lb)", A4: "High-vortex large (e.g. B757)", A5: "Heavy (over 300,000 lb)",
  A6: "High-performance (fast jet)", A7: "Rotorcraft / helicopter", B1: "Glider / sailplane", B2: "Lighter-than-air (balloon)", B3: "Parachutist", B4: "Ultralight / paraglider",
  B6: "Drone (UAV)", B7: "Space vehicle", C1: "Emergency vehicle (ground)", C2: "Service vehicle (ground)" };
function adsPhase(a) {
  if (a.ground) return a.gs > 40 ? "taxiing / on the runway" : "parked or stopped";
  if (a.vr == null || a.alt == null) return "";
  if (a.vr > 500) return "climbing"; if (a.vr < -500) return "descending";
  return a.alt > 25000 ? "cruising" : "level flight";
}
function adsGc(lat1, lon1, lat2, lon2) {   // great-circle distance in nautical miles
  const r = Math.PI / 180, a = Math.sin((lat2 - lat1) * r / 2) ** 2 + Math.cos(lat1 * r) * Math.cos(lat2 * r) * Math.sin((lon2 - lon1) * r / 2) ** 2;
  return 2 * 3440.065 * Math.asin(Math.min(1, Math.sqrt(a)));
}
function adsTrip(a) {   // origin -> destination block: place names, distance left and a rough arrival time
  const rt = a.rt || {}, o = rt.origin, d = rt.dest; if (!o && !d) return "";
  const place = (x) => x ? `${esc(x.city || x.name)}${x.iata ? " (" + esc(x.iata) + ")" : ""}${x.country ? ", " + esc(x.country) : ""}` : "?";
  let h = `<span class="muted small">From</span> ${place(o)}<br><span class="muted small">To</span> ${place(d)}<br>`;
  if (d && d.lat != null && a.lat != null) {
    const left = adsGc(a.lat, a.lon, d.lat, d.lon), tot = o && o.lat != null ? adsGc(o.lat, o.lon, d.lat, d.lon) : null, m = adsMet();
    h += `To go: ${Math.round(m ? left * 1.852 : left).toLocaleString()} ${m ? "km" : "NM"}`;
    if (tot) h += ` of ${Math.round(m ? tot * 1.852 : tot).toLocaleString()} (${Math.max(0, Math.min(100, Math.round(100 * (1 - left / tot))))}% flown)`;
    if (a.gs > 80 && !a.ground) { const mins = Math.round(left / a.gs * 60), t = new Date(Date.now() + mins * 60000); h += ` · about ${adsAgo(mins * 60)} (${t.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}) at this speed`; }
    h += "<br>";
  }
  return h;
}
function adsAgo(s) { return s < 90 ? Math.round(s) + " s" : s < 5400 ? Math.round(s / 60) + " min" : (s / 3600).toFixed(1) + " h"; }
const adsLS = (k, d) => { try { const v = localStorage.getItem("andysdr_adsb_" + k); return v === null ? d : v; } catch (e) { return d; } };
const adsSetLS = (k, v) => { try { localStorage.setItem("andysdr_adsb_" + k, v); } catch (e) { /* private mode */ } };
const adsMet = () => $("adsbUnits").value === "met";
const adsMapStyle = () => $("adsbTiles").value || "bright";
const adsLight = () => { const m = adsMapStyle(); return m === "bright" || m === "plain"; };
const adsRunning = () => S.decoder === "adsb" || (typeof viewDecoder === "function" && viewDecoder("discone") === "adsb") || !!(window.RX5S && window.RX5S.running);
const adsTabOpen = () => $("tab-adsb").classList.contains("active");
const adsAlt = (a) => (a == null ? null : adsMet() ? Math.round(a * 0.3048) : a);
const adsSpd = (v) => (v == null ? null : adsMet() ? Math.round(v * 1.852) : Math.round(v));
const adsVs = (v) => (v == null ? null : adsMet() ? +(v * 0.00508).toFixed(1) : v);
const adsDist = (v) => (v == null ? null : adsMet() ? Math.round(v * 1.852) : v);
const adsN = (v, d = "–") => (v == null ? d : typeof v === "number" ? v.toLocaleString() : v);
const adsRef = () => (ADS.cfg.lat != null && ADS.cfg.lon != null ? [ADS.cfg.lat, ADS.cfg.lon] : null);

function adsbHello(a) {
  ADS.cfg = a.cfg || {}; ADS.list = a.aircraft || []; ADS.stats = a.stats || {};
  ADS.trails.clear();
  for (const x of ADS.list) if (x.trail && x.trail.length) ADS.trails.set(x.icao, x.trail.map((p) => [p[0], p[1], p[2]]));
  ["units", "tiles", "trails", "labels", "posonly"].forEach((k) => {
    const el = { units: "adsbUnits", tiles: "adsbTiles", trails: "adsbTrails", labels: "adsbLabels", posonly: "adsbPosOnly" }[k];
    const v = adsLS(k, null);
    if (v !== null) { if ($(el).type === "checkbox") $(el).checked = v === "1"; else $(el).value = v; }
  });
  if (!$("adsbTiles").value) $("adsbTiles").value = "bright";      // older saved "street map on/off" values
  adsbCfg(); adsbUnitsHdr();
}
function adsbCfg() {
  const c = ADS.cfg || {};
  if (document.activeElement !== $("adsbLat")) $("adsbLat").value = c.lat != null ? c.lat : "";
  if (document.activeElement !== $("adsbLon")) $("adsbLon").value = c.lon != null ? c.lon : "";
  $("adsbShare").checked = !!c.share; $("adsbLog").checked = c.log !== false; $("adsbLookup").checked = c.lookup !== false;
  $("adsbShareInfo").textContent = `SBS/BaseStation text on port ${c.sbs_port || 30003} and raw AVR on port ${c.raw_port || 30002} – for Virtual Radar Server, tar1090, PlanePlotter, FlightAware/FR24 feeders and similar. Windows may ask to allow AndySDR through the firewall. Keep it on your home network.`;
  $("adsbNote").innerHTML = (c.lat == null ? "Set your position (above) to see distance and bearing and to get the range rings on the map. " : "") +
    (isLocal && c.log && c.log_dir ? `Positions are logged to ${esc(c.log_dir)} (one CSV per day).` : "");
  adsDraw();
}
function adsbUnitsHdr() {
  const m = adsMet();
  $("thAlt").textContent = m ? "Alt (m)" : "Alt (ft)"; $("thGs").textContent = m ? "km/h" : "Speed (kt)";
  $("thVr").textContent = m ? "V/S (m/s)" : "V/S (fpm)"; $("thDist").textContent = m ? "Dist (km)" : "Dist (NM)";
}
function onAdsb(d) {
  ADS.list = d.aircraft || []; ADS.stats = d.stats || {};
  const live = new Set();
  for (const a of ADS.list) {
    live.add(a.icao);
    if (a.lat == null || a.seen > 90) continue;
    let tr = ADS.trails.get(a.icao);
    if (!tr) ADS.trails.set(a.icao, (tr = []));
    const last = tr[tr.length - 1];
    if (!last || Math.abs(last[0] - a.lat) + Math.abs(last[1] - a.lon) > 0.0015) { tr.push([a.lat, a.lon, a.alt]); if (tr.length > 40) tr.shift(); }
    const em = a.squawk && ADS_EMER[a.squawk];
    if (em && !ADS.emSeen.has(a.icao + a.squawk)) { ADS.emSeen.add(a.icao + a.squawk); toast(`⚠ ${a.flight || a.icao} squawking ${a.squawk} (${em})`, "warn"); }
  }
  for (const k of [...ADS.trails.keys()]) if (!live.has(k)) ADS.trails.delete(k);
  const nPos = ADS.list.filter((a) => a.lat != null && a.seen <= 90).length;
  if (!ADS.view.user && nPos > (ADS.view.fitN || 0)) { adsFit(); ADS.view.fitN = nPos; }     // keep zooming out as more aircraft appear, until you touch the map
  adsbBadge();
  if (adsTabOpen()) {
    // the list only re-sorts every ADS_TABLE_MS so rows stay put long enough to click (map and stats still update every second)
    const now = Date.now();
    if (now - (ADS.tableAt || 0) >= ADS_TABLE_MS) { ADS.tableAt = now; renderAdsbTable(); } else adsDetail();
    adsbStat(); adsDraw();
  }
}
const ADS_TABLE_MS = 3000;
function adsbBadge() {
  const n = adsRunning() && ADS.stats ? ADS.stats.aircraft || 0 : 0;
  const b = $("adsbBadge");
  b.hidden = !n || adsTabOpen();
  b.textContent = n;
}
function adsbStat() {
  const st = ADS.stats || {}, run = adsRunning();
  $("adsbStart").classList.toggle("on", run);
  $("adsbStat").innerHTML = run
    ? `<span class="run">● RUNNING</span> · <b>${st.aircraft || 0}</b> aircraft · <b>${st.with_pos || 0}</b> with position · <b>${st.rate || 0}</b> msg/s` +
      (st.max_range ? ` · max range <b>${adsMet() ? Math.round(st.max_range * 1.852) + " km" : st.max_range + " NM"}</b>` : "")
    : `stopped · ${(ADS.list || []).filter((a) => a.seen <= 120).length ? "showing the last aircraft heard" : "press ▶ Start ADS-B"}`;
  adsbBadge();
}
function renderAdsbTable() {
  if (!adsTabOpen()) return;
  const q = $("adsbFind").value.trim().toLowerCase(), posOnly = $("adsbPosOnly").checked;
  const { k, d } = ADS.sort;
  const val = (a) => (k === "airline" ? (a.airline || a.owner || a.country || "") : k === "flight" ? a.flight || "~" : a[k]);
  const rows = ADS.list.filter((a) => a.seen <= 120 && (!posOnly || a.lat != null) &&
    (!q || `${a.icao} ${a.flight} ${a.airline} ${a.country} ${a.squawk} ${a.reg || ""} ${a.type || ""} ${a.tcode || ""} ${a.owner || ""}`.toLowerCase().includes(q)));
  rows.sort((a, b) => {
    const x = val(a), y = val(b);
    if (x == null || x === "") return 1; if (y == null || y === "") return -1;
    return (typeof x === "string" ? x.localeCompare(y) : x - y) * d;
  });
  $("adsbTable").querySelectorAll("th").forEach((th) => { th.classList.toggle("sorted", th.dataset.k === k); th.classList.toggle("asc", th.dataset.k === k && d < 0); });
  $("adsbTable").querySelector("tbody").innerHTML = rows.map((a) => {
    const em = ADS_EMER[a.squawk];
    return `<tr data-id="${a.icao}" class="${ADS.sel === a.icao ? "sel " : ""}${a.seen > 30 ? "stale " : ""}${em ? "emerg" : ""}">
      <td class="cs">${esc(a.flight || "—")}</td><td class="mono">${esc(a.reg || "–")}</td><td class="mono">${a.icao}</td>
      <td class="mono" title="${esc(a.type || "")}">${esc(a.tcode || "–")}</td>
      <td title="${esc(a.owner || a.country)}">${a.airline ? esc(a.airline) : a.owner ? esc(a.owner) : `<span class="muted">${esc(a.country)}</span>`}</td>
      <td class="num">${a.ground ? "GND" : adsN(adsAlt(a.alt))}</td><td class="num">${adsN(adsSpd(a.gs))}</td>
      <td class="num">${a.trk == null ? "–" : Math.round(a.trk) + "°"}</td><td class="num">${adsN(adsVs(a.vr))}</td>
      <td class="mono">${esc(a.squawk || "–")}</td><td class="num">${adsN(adsDist(a.dist))}</td>
      <td class="num">${a.msgs}</td><td class="num">${a.seen < 1 ? "now" : Math.round(a.seen) + "s"}</td></tr>`;
  }).join("") || `<tr><td colspan="13" class="muted">${adsRunning() ? "Listening for aircraft … (they can take a few seconds to appear; a 1090 MHz antenna with a clear view of the sky helps a lot)" : "No aircraft yet. Press ▶ Start ADS-B (1090 MHz)."}</td></tr>`;
  adsDetail();
}
function adsDetail() {
  const a = ADS.list.find((x) => x.icao === ADS.sel), el = $("adsbDetail");
  if (!a) { el.hidden = true; return; }
  const m = adsMet();
  el.hidden = false;
  el.innerHTML = `<button class="x" id="adsbDetX" title="Close">✕</button><b class="big">${esc(a.flight || a.icao)}</b><br>
    ${a.photo ? `<a href="${esc(a.photo_link || a.photo)}" target="_blank" rel="noopener"><img class="adsb-photo" src="${esc(a.photo)}" alt="${esc(a.reg || a.icao)}"></a><div class="muted small">Photo: ${esc(a.photographer || "planespotters.net")} · planespotters.net</div>` : ""}
    ${a.reg ? `<b>${esc(a.reg)}</b> · ` : ""}${a.type ? esc(a.type) + (a.tcode ? ` (${esc(a.tcode)})` : "") + "<br>" : a.reg ? "<br>" : ""}
    ${a.owner ? "Owner: " + esc(a.owner) + "<br>" : ""}${a.airline ? esc(a.airline) + "<br>" : ""}${a.route ? "Route: " + esc(a.route) + (a.route_names && a.route_names !== a.route ? `<br><span class="muted small">${esc(a.route_names)}</span>` : "") + "<br>" : ""}${adsTrip(a)}${a.mil ? "<b>Military aircraft</b> (hex block)<br>" : ""}${a.rt && a.rt.airline && a.rt.airline !== a.airline ? "Airline: " + esc(a.rt.airline) + "<br>" : ""}${a.owner_country ? "Registered in: " + esc(a.owner_country) + (a.operator_code ? " · operator " + esc(a.operator_code) : "") + "<br>" : ""}Hex ${a.icao} · ${esc(a.country || "country unknown")}<br>
    ${a.cat ? "Category: " + esc(ADS_CAT[a.cat] || a.cat) + "<br>" : ""}${adsPhase(a) ? "Now: " + adsPhase(a) + "<br>" : ""}
    ${a.reg ? `<a target="_blank" rel="noopener" href="https://www.flightradar24.com/data/aircraft/${encodeURIComponent(a.reg.toLowerCase())}">FR24 history</a> · ` : ""}<a target="_blank" rel="noopener" href="https://www.planespotters.net/hex/${a.icao}">Planespotters</a> · <a target="_blank" rel="noopener" href="https://globe.adsbexchange.com/?icao=${a.icao.toLowerCase()}">ADSBexchange</a><br>
    Altitude: ${a.ground ? "on the ground" : a.alt == null ? "–" : adsAlt(a.alt).toLocaleString() + (m ? " m" : " ft")}<br>
    Speed: ${a.gs == null ? "–" : adsSpd(a.gs) + (m ? " km/h" : " kt")} · Heading: ${a.trk == null ? "–" : Math.round(a.trk) + "°"}<br>
    Climb: ${a.vr == null ? "–" : adsVs(a.vr) + (m ? " m/s" : " ft/min")}<br>
    Squawk: ${esc(a.squawk || "–")}${ADS_EMER[a.squawk] ? " ⚠ " + ADS_EMER[a.squawk] : ADS_SQK[a.squawk] ? " – " + ADS_SQK[a.squawk] : ""}<br>
    ${a.dist != null ? `Distance: ${adsDist(a.dist)} ${m ? "km" : "NM"} at ${a.brg}°<br>` : ""}
    ${a.lat != null ? `Position: ${a.lat.toFixed(4)}, ${a.lon.toFixed(4)}<br>` : "No position yet<br>"}
    <span class="muted small">Heard for ${adsAgo(a.first)} · peak ${a.max_alt == null ? "–" : adsAlt(a.max_alt).toLocaleString() + (m ? " m" : " ft")} at ${a.max_gs == null ? "–" : adsSpd(a.max_gs) + (m ? " km/h" : " kt")}${a.min_dist != null ? " · closest " + adsDist(a.min_dist) + (m ? " km" : " NM") : ""}</span><br>
    Signal ${a.rssi} dBFS · ${a.msgs} messages`;
  const x = $("adsbDetX"); if (x) x.onclick = () => { ADS.sel = null; renderAdsbTable(); adsDraw(); };
}
$("adsbTable").querySelector("thead").addEventListener("click", (e) => {
  const th = e.target.closest("th"); if (!th) return;
  ADS.sort = ADS.sort.k === th.dataset.k ? { k: th.dataset.k, d: -ADS.sort.d } : { k: th.dataset.k, d: 1 };
  renderAdsbTable();
});
$("adsbTable").querySelector("tbody").addEventListener("click", (e) => {
  const tr = e.target.closest("tr[data-id]"); if (!tr) return;
  ADS.sel = ADS.sel === tr.dataset.id ? null : tr.dataset.id;
  if (ADS.sel) send({ cmd: "adsb_lookup", icao: ADS.sel });
  const a = ADS.list.find((x) => x.icao === ADS.sel);
  if (a && a.lat != null) { ADS.view.lat = a.lat; ADS.view.lon = a.lon; ADS.view.user = true; }
  else if (a) toast((a.flight || a.icao) + " has no position yet, so it cannot be shown on the map", "info");
  renderAdsbTable(); adsDraw();
});
// ADS-B can run on the discone (default) or on the RSP2 when a 1090 MHz aerial is plugged into it (17 Dec)
const adsOnRsp2 = () => adsLS("rx", "discone") === "rsp2";
const adsOnDongle = () => adsLS("rx", "discone") === "dongle";
function adsRxUi() { $("adsbRx").value = adsOnRsp2() ? "rsp2" : adsOnDongle() ? "dongle" : "discone"; $("adsbAntL").hidden = !adsOnRsp2(); $("adsbAnt").value = adsLS("ant", "Antenna B"); }
$("adsbRx").onchange = () => {
  const was = adsLS("rx", "discone");
  if (adsRunning()) send({ cmd: S.decoder === "adsb" ? "adsb_rsp2" : "adsb_stop", on: false, main: true });   // stop where it runs now
  if (was === "dongle" && $("adsbRx").value !== "dongle") send({ cmd: "rx5_cfg", enabled: false, keep: true });   // the dongle stops feeding the decoder
  adsSetLS("rx", $("adsbRx").value); adsRxUi();
  send({ cmd: "settings", values: { adsb_rx: $("adsbRx").value } });     // RSP2 / dongle = the discone never runs ADS-B
  if ($("adsbRx").value === "dongle" && !(window.RX5S && window.RX5S.device)) toast("Pick the ADS-B dongle in Settings → Receivers → Fifth receiver", "info");
};
$("adsbAnt").onchange = () => adsSetLS("ant", $("adsbAnt").value);
$("adsbStart").onclick = () => {
  if (adsOnDongle()) {
    if (!(window.RX5S && window.RX5S.device)) { toast("Pick the ADS-B dongle in Settings → Receivers → Fifth receiver first", "warn"); return; }
    send({ cmd: "rx5_cfg", enabled: true }); return;
  }
  send(adsOnRsp2() ? { cmd: "adsb_rsp2", on: true, antenna: $("adsbAnt").value, main: true } : { cmd: "adsb_start" });
};
$("adsbStop").onclick = () => {
  if (adsOnDongle()) { send({ cmd: "rx5_cfg", enabled: false, keep: true }); return; }
  send(S.decoder === "adsb" ? { cmd: "adsb_rsp2", on: false, main: true } : { cmd: "adsb_stop" });
};
adsRxUi();
$("adsbClear").onclick = () => { if (confirm("Clear the aircraft list?")) { send({ cmd: "adsb_clear" }); ADS.trails.clear(); ADS.list = []; renderAdsbTable(); adsDraw(); } };
$("adsbPosSet").onclick = () => {
  const lat = $("adsbLat").value.trim(), lon = $("adsbLon").value.trim();
  send({ cmd: "adsb_pos", lat: lat === "" ? null : lat.replace(",", "."), lon: lon === "" ? null : lon.replace(",", ".") });
  ADS.view.user = false; ADS.view.fitN = 0;
};
$("adsbPosGps").onclick = () => {
  if (!navigator.geolocation) { toast("This browser cannot give its location – type your latitude and longitude instead", "warn"); return; }
  navigator.geolocation.getCurrentPosition(
    (p) => { send({ cmd: "adsb_pos", lat: p.coords.latitude.toFixed(5), lon: p.coords.longitude.toFixed(5) }); ADS.view.user = false; ADS.view.fitN = 0; },
    () => toast("Location not available here (it only works on https or on the radio PC itself) – type your latitude and longitude instead", "warn"),
    { timeout: 10000 });
};
["adsbUnits", "adsbTiles", "adsbTrails", "adsbLabels", "adsbPosOnly"].forEach((id) => ($(id).onchange = () => {
  const k = { adsbUnits: "units", adsbTiles: "tiles", adsbTrails: "trails", adsbLabels: "labels", adsbPosOnly: "posonly" }[id];
  adsSetLS(k, $(id).type === "checkbox" ? ($(id).checked ? "1" : "0") : $(id).value);
  adsbUnitsHdr(); renderAdsbTable(); adsDraw();
}));
$("adsbFind").oninput = renderAdsbTable;
$("adsbShare").onchange = () => send({ cmd: "adsb_share", on: $("adsbShare").checked });
$("adsbLookup").onchange = () => send({ cmd: "adsb_option", key: "lookup", value: $("adsbLookup").checked });
$("adsbLog").onchange = () => send({ cmd: "adsb_option", key: "log", value: $("adsbLog").checked });
$("adsbFit").onclick = () => { ADS.view.user = false; ADS.view.fitN = 0; adsFit(); adsDraw(); };
$("adsbZoomIn").onclick = () => adsZoom(0.5);
$("adsbZoomOut").onclick = () => adsZoom(-0.5);

/* ---- map (Web Mercator so optional street-map tiles line up with the aircraft) */
const adsMx = (lon, z) => ((lon + 180) / 360) * 256 * 2 ** z;
const adsMy = (lat, z) => { const s = Math.sin((Math.max(-85, Math.min(85, lat)) * Math.PI) / 180); return (0.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI)) * 256 * 2 ** z; };
const adsLon = (x, z) => (x / (256 * 2 ** z)) * 360 - 180;
const adsLat = (y, z) => { const n = Math.PI - (2 * Math.PI * y) / (256 * 2 ** z); return (180 / Math.PI) * Math.atan(Math.sinh(n)); };
function adsSize() {
  const c = $("adsbMap"), r = c.parentElement.getBoundingClientRect(), dpr = window.devicePixelRatio || 1;
  const w = Math.max(200, Math.round(r.width)), h = Math.max(200, Math.round(r.height));
  if (c.width !== Math.round(w * dpr) || c.height !== Math.round(h * dpr)) { c.width = Math.round(w * dpr); c.height = Math.round(h * dpr); c.style.width = w + "px"; c.style.height = h + "px"; }
  return [c.getContext("2d"), w, h, dpr];
}
function adsFit() {
  const r = adsRef(), pts = ADS.list.filter((a) => a.lat != null && a.seen <= 90).map((a) => [a.lat, a.lon]);
  if (r) pts.push(r);
  if (!pts.length) return;
  const [, w, h] = adsSize();
  let cLat, cLon;
  if (r) { [cLat, cLon] = r; } else {
    cLat = (Math.min(...pts.map((p) => p[0])) + Math.max(...pts.map((p) => p[0]))) / 2;
    cLon = (Math.min(...pts.map((p) => p[1])) + Math.max(...pts.map((p) => p[1]))) / 2;
  }
  let z = 12;
  for (; z > 3; z -= 0.25) {
    const cx = adsMx(cLon, z), cy = adsMy(cLat, z);
    if (pts.every((p) => Math.abs(adsMx(p[1], z) - cx) < w * 0.45 && Math.abs(adsMy(p[0], z) - cy) < h * 0.45)) break;
  }
  Object.assign(ADS.view, { lat: cLat, lon: cLon, z: Math.min(z, 11) });
}
function adsZoom(dz, px, py) {
  const [, w, h] = adsSize(), v = ADS.view;
  px = px ?? w / 2; py = py ?? h / 2;
  const z0 = v.z, cx = adsMx(v.lon, z0), cy = adsMy(v.lat, z0);
  const lon = adsLon(cx + px - w / 2, z0), lat = adsLat(cy + py - h / 2, z0);
  v.z = Math.max(3, Math.min(12, v.z + dz)); v.user = true;
  v.lon = lon - (px - w / 2) / (256 * 2 ** v.z) * 360; v.lat = adsLat(adsMy(lat, v.z) - (py - h / 2), v.z);
  adsDraw();
}
function adsAltColor(a, alpha = 1, light = false) {
  if (a.ground) return `hsla(0,0%,60%,${alpha})`;
  if (a.alt == null) return `hsla(0,0%,75%,${alpha})`;
  const hue = 70 + Math.min(Math.max(a.alt, 0), 40000) / 40000 * 170;     // yellow-green (low) -> green -> blue (high)
  return `hsla(${hue},95%,${light ? 42 : 58}%,${alpha})`;
}
const ADS_PLANE = [[0, -10], [1.6, -3], [9, 2], [9, 4], [1.6, 2.5], [1.2, 7], [3.5, 9], [3.5, 10.5], [0, 9.5], [-3.5, 10.5], [-3.5, 9], [-1.2, 7], [-1.6, 2.5], [-9, 4], [-9, 2], [-1.6, -3]];
function adsDraw() { if (!ADS.raf) ADS.raf = requestAnimationFrame(adsRender); }
function adsRender() {
  ADS.raf = 0;
  if (!adsTabOpen()) return;
  const [ctx, w, h, dpr] = adsSize(), v = ADS.view, z = v.z;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  const light = adsLight(), mapStyle = adsMapStyle();
  ctx.fillStyle = light ? "#dfe8ee" : "#1c2530"; ctx.fillRect(0, 0, w, h);
  const cx = adsMx(v.lon, z), cy = adsMy(v.lat, z), ox = cx - w / 2, oy = cy - h / 2;
  const P = (lat, lon) => [adsMx(lon, z) - ox, adsMy(lat, z) - oy];
  if (mapStyle === "plain" || mapStyle === "plaindark") {           // offline: faint lat/lon grid
    ctx.strokeStyle = light ? "rgba(60,90,120,.18)" : "rgba(150,180,210,.12)"; ctx.lineWidth = 1;
    const gs = z >= 9 ? 0.25 : z >= 7 ? 1 : z >= 5 ? 2 : 5;
    for (let lo = Math.floor(adsLon(ox, z) / gs) * gs; lo <= adsLon(ox + w, z); lo += gs) { const x = adsMx(lo, z) - ox; ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, h); ctx.stroke(); }
    for (let la = Math.floor(adsLat(oy + h, z) / gs) * gs; la <= adsLat(oy, z); la += gs) { const y = adsMy(la, z) - oy; ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(w, y); ctx.stroke(); }
  }
  // street map tiles (optional)
  if (mapStyle === "bright" || mapStyle === "dark") {
    const zi = Math.max(3, Math.min(12, Math.round(z))), n = 2 ** zi, ts = 256 * 2 ** (z - zi);
    ctx.save();
    if (!light && "filter" in ctx) ctx.filter = "invert(1) hue-rotate(180deg) brightness(.95) saturate(.6)";
    for (let tx = Math.floor(ox / ts); tx <= Math.floor((ox + w) / ts); tx++) {
      for (let ty = Math.max(0, Math.floor(oy / ts)); ty <= Math.min(n - 1, Math.floor((oy + h) / ts)); ty++) {
        const key = `${zi}/${((tx % n) + n) % n}/${ty}`;
        let im = ADS.tiles.get(key);
        if (!im) {
          if (ADS.tiles.size > 400) ADS.tiles.delete(ADS.tiles.keys().next().value);
          im = new Image(); im.src = `https://tile.openstreetmap.org/${key}.png`; im._ok = false;
          im.onload = () => { im._ok = true; adsDraw(); };
          ADS.tiles.set(key, im);
        }
        if (im._ok) ctx.drawImage(im, Math.round(tx * ts - ox), Math.round(ty * ts - oy), Math.ceil(ts) + 1, Math.ceil(ts) + 1);
      }
    }
    ctx.restore();
    ctx.fillStyle = "rgba(0,0,0,.55)"; ctx.fillRect(w - 168, h - 17, 168, 17);
    ctx.fillStyle = "#cfd6df"; ctx.font = "10px sans-serif"; ctx.textAlign = "right"; ctx.fillText("© OpenStreetMap contributors", w - 5, h - 5);
  }
  const met = adsMet(), ref = adsRef();
  // range rings around the receiver
  if (ref) {
    const [rx, ry] = P(ref[0], ref[1]);
    const pxPerNM = (256 * 2 ** z) / (40075016.686 * Math.cos((ref[0] * Math.PI) / 180)) * 1852;
    const unitPx = met ? pxPerNM / 1.852 : pxPerNM;
    const steps = [1, 2, 5, 10, 20, 25, 50, 100, 200, 250, 500, 1000];
    const step = steps.find((s) => s * unitPx >= 80) || 1000;
    ctx.lineWidth = 1; ctx.font = "10px sans-serif"; ctx.textAlign = "left";
    const far = Math.hypot(Math.max(rx, w - rx), Math.max(ry, h - ry));
    for (let k = 1; k * step * unitPx < far + 20 && k < 40; k++) {
      const r = k * step * unitPx;
      ctx.strokeStyle = light ? "rgba(30,80,140,.45)" : "rgba(120,170,220,.35)"; ctx.beginPath(); ctx.arc(rx, ry, r, 0, 7); ctx.stroke();
      ctx.fillStyle = light ? "rgba(20,60,110,.9)" : "rgba(170,205,240,.85)"; ctx.fillText(`${k * step} ${met ? "km" : "NM"}`, rx + 4, ry - r + 11);
    }
    ctx.strokeStyle = light ? "rgba(30,80,140,.4)" : "rgba(120,170,220,.4)"; ctx.beginPath(); ctx.moveTo(rx - 9999, ry); ctx.lineTo(rx + 9999, ry); ctx.moveTo(rx, ry - 9999); ctx.lineTo(rx, ry + 9999); ctx.stroke();
    ctx.fillStyle = "#4ddb7a"; ctx.beginPath(); ctx.arc(rx, ry, 4, 0, 7); ctx.fill();
    ctx.strokeStyle = light ? "#fff" : "#0b0e12"; ctx.lineWidth = 1.5; ctx.stroke();
  }
  // trails + aircraft
  const showTrails = $("adsbTrails").checked, showLbl = $("adsbLabels").checked, now = performance.now();
  const q = $("adsbFind").value.trim().toLowerCase();
  ADS.hit = [];
  const draw = ADS.list.filter((a) => a.lat != null && a.seen <= 90);
  if (showTrails) {
    ctx.lineWidth = 1.6; ctx.lineCap = "round";
    for (const a of draw) {
      const tr = ADS.trails.get(a.icao); if (!tr || tr.length < 2) continue;
      for (let i = 1; i < tr.length; i++) {
        const [x0, y0] = P(tr[i - 1][0], tr[i - 1][1]), [x1, y1] = P(tr[i][0], tr[i][1]);
        ctx.strokeStyle = adsAltColor({ alt: tr[i][2], ground: a.ground }, (light ? 0.3 : 0.15) + 0.6 * (i / tr.length), light);
        ctx.beginPath(); ctx.moveTo(x0, y0); ctx.lineTo(x1, y1); ctx.stroke();
      }
    }
  }
  ctx.font = "11px sans-serif"; ctx.textAlign = "left";
  for (const a of draw) {
    const [x, y] = P(a.lat, a.lon);
    if (x < -30 || y < -30 || x > w + 30 || y > h + 30) continue;
    const dim = q && !`${a.icao} ${a.flight} ${a.airline} ${a.country}`.toLowerCase().includes(q);
    const fade = (dim ? 0.25 : 1) * (a.seen > 30 ? 0.55 : 1);
    ADS.hit.push([x, y, a.icao]);
    const em = ADS_EMER[a.squawk];
    if (em) { ctx.strokeStyle = `rgba(255,59,48,${0.5 + 0.5 * Math.sin(now / 200)})`; ctx.lineWidth = 2.5; ctx.beginPath(); ctx.arc(x, y, 16, 0, 7); ctx.stroke(); }
    if (ADS.sel === a.icao) {                       // the aircraft picked in the list: a bold ring that shows on a light or a dark map
      ctx.lineWidth = 6; ctx.strokeStyle = "rgba(0,0,0,.85)"; ctx.beginPath(); ctx.arc(x, y, 17, 0, 7); ctx.stroke();
      ctx.lineWidth = 3.5; ctx.strokeStyle = "#ffd60a"; ctx.beginPath(); ctx.arc(x, y, 17, 0, 7); ctx.stroke();
    }
    ctx.save(); ctx.translate(x, y); ctx.globalAlpha = fade;
    if (a.trk != null) ctx.rotate((a.trk * Math.PI) / 180);
    ctx.beginPath();
    if (a.ground || a.trk == null) { ctx.arc(0, 0, 4.5, 0, 7); } else { ADS_PLANE.forEach(([px, py], i) => (i ? ctx.lineTo(px * 0.85, py * 0.85) : ctx.moveTo(px * 0.85, py * 0.85))); ctx.closePath(); }
    ctx.fillStyle = adsAltColor(a, 1, light); ctx.fill(); ctx.strokeStyle = light ? "rgba(0,0,0,.85)" : "rgba(255,255,255,.55)"; ctx.lineWidth = 1; ctx.stroke();
    ctx.restore();
    if (showLbl && !dim) {
      const t1 = a.flight || a.icao, t2 = a.ground ? "GND" : a.alt != null ? (met ? Math.round(a.alt * 0.3048) + "m" : "FL" + String(Math.round(a.alt / 100)).padStart(3, "0")) : "";
      ctx.globalAlpha = fade; ctx.lineWidth = 3; ctx.strokeStyle = light ? "rgba(255,255,255,.9)" : "rgba(0,0,0,.8)"; ctx.fillStyle = light ? "#10202e" : "#e8edf3";
      ctx.strokeText(t1, x + 12, y - 1); ctx.fillText(t1, x + 12, y - 1);
      ctx.fillStyle = light ? "#34506a" : "#9fb0c3"; ctx.strokeText(t2, x + 12, y + 10); ctx.fillText(t2, x + 12, y + 10);
      ctx.globalAlpha = 1;
    }
  }
  const sa = ADS.sel ? draw.find((a) => a.icao === ADS.sel) : null;
  if (sa) {                                         // on top of everything: a pulsing ring and a yellow name tag, even with labels off
    const [x, y] = P(sa.lat, sa.lon), ph = (now % 1400) / 1400;
    ctx.lineWidth = 2.5; ctx.strokeStyle = `rgba(255,214,10,${(1 - ph).toFixed(2)})`; ctx.beginPath(); ctx.arc(x, y, 17 + 26 * ph, 0, 7); ctx.stroke();
    const alt = sa.ground ? "GND" : sa.alt != null ? (met ? Math.round(sa.alt * 0.3048) + "m" : "FL" + String(Math.round(sa.alt / 100)).padStart(3, "0")) : "";
    const tag = (sa.flight || sa.icao) + (alt ? "  " + alt : "");
    ctx.font = "bold 12px sans-serif"; ctx.textAlign = "left";
    const tw = ctx.measureText(tag).width + 14, tx = Math.min(Math.max(4, x - tw / 2), w - tw - 4), ty = y - 52 < 4 ? y + 28 : y - 52;
    ctx.fillStyle = "#ffd60a"; ctx.strokeStyle = "rgba(0,0,0,.9)"; ctx.lineWidth = 1.5;
    ctx.beginPath(); if (ctx.roundRect) ctx.roundRect(tx, ty, tw, 22, 6); else ctx.rect(tx, ty, tw, 22); ctx.fill(); ctx.stroke();
    ctx.fillStyle = "#101820"; ctx.fillText(tag, tx + 7, ty + 15.5);
    ctx.beginPath(); ctx.moveTo(x, ty < y ? ty + 22 : ty); ctx.lineTo(x, ty < y ? y - 19 : y + 19); ctx.lineWidth = 2; ctx.strokeStyle = "#ffd60a"; ctx.stroke();
    setTimeout(adsDraw, 60);                        // keep the ring pulsing while it is selected
  }
  if (!draw.length) {
    ctx.fillStyle = light ? "#4a5a6a" : "#9fb0c3"; ctx.font = "13px sans-serif"; ctx.textAlign = "center";
    ctx.fillText(adsRunning() ? "Waiting for aircraft with a position …" : "Press ▶ Start ADS-B (1090 MHz)", w / 2, h / 2);
  }
  if (ADS.list.some((a) => ADS_EMER[a.squawk] && a.seen <= 90)) setTimeout(adsDraw, 120);   // keep the emergency ring pulsing
}
(function adsMapEvents() {
  const c = $("adsbMap");
  let drag = null;
  c.addEventListener("pointerdown", (e) => { c.setPointerCapture(e.pointerId); drag = { x: e.clientX, y: e.clientY, lat: ADS.view.lat, lon: ADS.view.lon, moved: false }; c.classList.add("drag"); });
  c.addEventListener("pointermove", (e) => {
    if (!drag) return;
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true;
    if (!drag.moved) return;
    const z = ADS.view.z;
    ADS.view.lon = adsLon(adsMx(drag.lon, z) - dx, z); ADS.view.lat = adsLat(adsMy(drag.lat, z) - dy, z); ADS.view.user = true; adsDraw();
  });
  c.addEventListener("pointerup", (e) => {
    c.classList.remove("drag");
    if (drag && !drag.moved) {
      const r = c.getBoundingClientRect(), x = e.clientX - r.left, y = e.clientY - r.top;
      let best = null, bd = 16;
      for (const [hx, hy, id] of ADS.hit) { const dd = Math.hypot(hx - x, hy - y); if (dd < bd) { bd = dd; best = id; } }
      ADS.sel = best === ADS.sel ? null : best; if (ADS.sel) send({ cmd: "adsb_lookup", icao: ADS.sel }); renderAdsbTable(); adsDraw();
    }
    drag = null;
  });
  c.addEventListener("wheel", (e) => { e.preventDefault(); const r = c.getBoundingClientRect(); adsZoom(e.deltaY < 0 ? 0.5 : -0.5, e.clientX - r.left, e.clientY - r.top); }, { passive: false });
  c.addEventListener("dblclick", (e) => { const r = c.getBoundingClientRect(); adsZoom(1, e.clientX - r.left, e.clientY - r.top); });
  new ResizeObserver(() => adsDraw()).observe(c.parentElement);
})();
setInterval(() => { if (adsTabOpen()) { renderAdsbTable(); } }, 5000);

/* ----- AIS ships (2.2.8): the discone listens on 161.975 + 162.025 MHz; the server keeps the ship table ----- */
const AIS = { list: [], stats: {}, active: false, t: 0, sel: null, view: { lat: 50.8, lon: -1.3, z: 8, user: false }, raf: 0, hit: [], sort: { k: "age", dir: 1 }, unseen: 0, csv: "" };
const aisTabOpen = () => $("tab-ais").classList.contains("active");
const aisAgeOf = (s) => Math.round(s.age + Math.max(0, (performance.now() - AIS.t) / 1000));
function aisColor(s, alpha = 1) {
  const t = s.shiptype || 0;
  const c = s.cls === "AtoN" ? "25,199,217" : s.cls === "Base" ? "178,124,255" : s.cls === "SAR" ? "255,93,93"
    : t >= 60 && t < 70 ? "77,141,255" : t >= 70 && t < 80 ? "60,207,106" : t >= 80 && t < 90 ? "255,95,87" : t === 30 ? "255,159,26"
    : t === 36 || t === 37 ? "192,107,255" : t >= 40 && t < 50 ? "53,214,208" : (t >= 31 && t <= 34) || (t >= 50 && t <= 59) ? "255,216,74" : "170,180,192";
  return `rgba(${c},${alpha})`;
}
function aisAgoText(sec) { return sec < 90 ? sec + " s" : sec < 5400 ? Math.round(sec / 60) + " min" : (sec / 3600).toFixed(1) + " h"; }
function aisList() {
  const q = $("aisFind").value.trim().toLowerCase(), ty = $("aisType").value, maxAge = +$("aisAge").value, pos = $("aisPosOnly").checked;
  const T = (s) => s.shiptype || 0;
  const test = { "": () => true, cargo: (s) => T(s) >= 70 && T(s) < 80, tanker: (s) => T(s) >= 80 && T(s) < 90, pass: (s) => T(s) >= 60 && T(s) < 70,
    fish: (s) => T(s) === 30, pleasure: (s) => T(s) === 36 || T(s) === 37, work: (s) => (T(s) >= 31 && T(s) <= 34) || (T(s) >= 50 && T(s) <= 59),
    hsc: (s) => T(s) >= 40 && T(s) < 50, classb: (s) => s.cls === "B", aton: (s) => s.cls === "AtoN", base: (s) => s.cls === "Base",
    moving: (s) => (s.sog || 0) > 0.5 }[ty] || (() => true);
  let a = AIS.list.filter((s) => aisAgeOf(s) <= maxAge && test(s) && (!pos || s.lat != null));
  if (q) a = a.filter((s) => [s.name, String(s.mmsi), s.callsign, s.dest, s.country].some((v) => v && String(v).toLowerCase().includes(q)));
  const k = AIS.sort.k, dir = AIS.sort.dir;
  const val = (s) => k === "age" ? aisAgeOf(s) : s[k];
  a.sort((x, y) => { const p = val(x), q2 = val(y); if (p == null && q2 == null) return 0; if (p == null) return 1; if (q2 == null) return -1;
    return (typeof p === "string" ? p.localeCompare(q2) : p - q2) * dir; });
  return a;
}
function hfOnlyRxSelects() {                      // 19 Dec: the RSP2 only has the HF loop, so AIS and the zombie sats can only use the discone dongle
  ["aisRx", "zombRx"].forEach((id) => {
    const sel = $(id); if (!sel) return;
    const o = sel.querySelector('option[value="rsp2"]'); if (!o) return;
    const hf = typeof S !== "undefined" && !!(S && S.hf_only);
    o.disabled = hf; o.textContent = hf ? "RSP2 (HF only – no VHF aerial)" : "RSP2";
    if (hf && sel.value !== "dongle") sel.value = "dongle";
  });
}
function aisStat() {
  hfOnlyRxSelects();
  const r = window.RX3S, st = AIS.stats || {}, dongle = $("aisRx").value === "dongle";
  const run = AIS.active || !!(r && r.running && r.mode === "ais"), src = AIS.src || (r && r.running && r.mode === "ais" ? "dongle" : "");
  let t;
  if (run) t = `${src === "dongle" ? "Discone dongle" : "RSP2"} listening on 161.975 + 162.025 MHz · ${st.ships || 0} ships (${st.with_pos || 0} with a position) · ${st.msgs || 0} messages · ${st.rate || 0}/s`;
  else if (dongle && r && r.enabled === false) t = "The discone dongle is switched off – ▶ Start AIS turns it on";
  else if (dongle && r && r.running) t = `The discone dongle is busy with: ${r.doing || r.mode}. ▶ Start AIS switches it to ships (ADS-B on the discone pauses meanwhile).`;
  else if (dongle) t = r && r.error ? "Not running: " + r.error : "AIS is off";
  else t = "AIS is off – ▶ Start AIS tunes the RSP2 to the ship channels (it stops whatever the RSP2 was doing)";
  $("aisStat").textContent = t;
  $("aisStart").disabled = run; $("aisStop").disabled = !run;
  $("aisRx").disabled = run;
  const n = $("aisNote");
  n.textContent = run && !st.msgs ? "Nothing yet. Ships only transmit every few seconds to a few minutes, and the signal travels in a straight line: an aerial that sees the sea or a river helps most. Watch the waterfall for short bursts at 161.975 and 162.025 MHz." :
    "Map style, units and your position come from the ADS-B tab. A ship's name and type arrive in a separate, slower message, so they appear a little after its position.";
}
function aisRenderTable() {
  const rows = aisList(), met = adsMet(), u = met ? "km" : "NM", f = met ? 1.852 : 1;
  const th = $("aisTable").querySelector("thead tr");
  if (!th.dataset.done) {
    th.innerHTML = [["name", "Name"], ["mmsi", "MMSI"], ["country", "Flag"], ["tname", "Type"], ["dist", "Dist"], ["brg", "Brg"], ["sog", "Speed kn"], ["cog", "Course"],
      ["dest", "Destination / status"], ["length", "Size m"], ["callsign", "Call sign"], ["age", "Heard"], ["n", "Msgs"]].map(([k, h]) => `<th data-k="${k}" title="Click to sort">${h}</th>`).join("");
    th.dataset.done = "1";
    th.onclick = (e) => { const c = e.target.closest("th[data-k]"); if (!c) return; const k = c.dataset.k; AIS.sort = { k, dir: AIS.sort.k === k ? -AIS.sort.dir : 1 }; aisRenderTable(); };
  }
  th.querySelectorAll("th").forEach((c) => { c.classList.toggle("sorted", c.dataset.k === AIS.sort.k); });
  th.querySelector('th[data-k="dist"]').textContent = "Dist " + u;
  $("aisTable").querySelector("tbody").innerHTML = rows.slice(0, 500).map((s) => {
    const age = aisAgeOf(s), old = age > 600;
    const size = s.length ? s.length + "×" + (s.beam || "?") : "";
    return `<tr data-m="${s.mmsi}" class="${AIS.sel === s.mmsi ? "sel" : ""}${old ? " old" : ""}"><td><span class="ais-dot" style="background:${aisColor(s)}"></span><b>${esc(s.name || "—")}</b></td><td>${s.mmsi}</td>
      <td>${esc(s.country || "")}</td><td>${esc(s.tname || (s.cls === "Base" ? "Base station" : s.cls === "B" ? "Class B" : ""))}</td>
      <td>${s.dist != null ? (s.dist * f).toFixed(1) : ""}</td><td>${s.brg != null ? s.brg + "°" : ""}</td><td>${s.sog != null ? s.sog : ""}</td><td>${s.cog != null ? Math.round(s.cog) + "°" : ""}</td>
      <td>${esc(s.dest || s.sname || "")}</td><td>${size}</td><td>${esc(s.callsign || "")}</td><td>${aisAgoText(age)}</td><td>${s.n}</td></tr>`;
  }).join("") || `<tr><td colspan="13" class="muted">${AIS.list.length ? "No ships match the filters." : "No ships heard yet."}</td></tr>`;
  const head = "name,mmsi,flag,type,callsign,destination,length,beam,lat,lon,speed_kn,course,heard_s_ago,messages";
  AIS.csv = head + "\n" + rows.map((s) => [s.name, s.mmsi, s.country, s.tname, s.callsign, s.dest, s.length, s.beam, s.lat, s.lon, s.sog, s.cog, aisAgeOf(s), s.n]
    .map((v) => v == null ? "" : /[",\n]/.test(String(v)) ? '"' + String(v).replace(/"/g, '""') + '"' : v).join(",")).join("\n");
  aisDetail();
}
function aisDetail() {
  const el = $("aisDetail"), s = AIS.list.find((x) => x.mmsi === AIS.sel);
  if (!s) { el.hidden = true; return; }
  const met = adsMet(), f = met ? 1.852 : 1, row = (k, v) => v == null || v === "" ? "" : `<div><span class="muted">${k}</span> ${esc(String(v))}</div>`;
  el.hidden = false;
  el.innerHTML = `<button class="x" id="aisDetX">✕</button><b class="big">${esc(s.name || "MMSI " + s.mmsi)}</b>
    ${row("MMSI", s.mmsi)}${row("Flag", s.country)}${row("Type", s.tname)}${row("Call sign", s.callsign)}${row("IMO", s.imo)}
    ${row("Size", s.length ? s.length + " × " + (s.beam || "?") + " m" : "")}${row("Draught", s.draught ? s.draught + " m" : "")}${row("Destination", s.dest)}${row("Status", s.sname)}
    ${row("Speed", s.sog != null ? s.sog + " kn" : "")}${row("Course", s.cog != null ? Math.round(s.cog) + "°" : "")}${row("Heading", s.hdg != null ? s.hdg + "°" : "")}
    ${row("Position", s.lat != null ? s.lat.toFixed(4) + ", " + s.lon.toFixed(4) : "")}${row("From me", s.dist != null ? (s.dist * f).toFixed(1) + (met ? " km " : " NM ") + s.brg + "°" : "")}
    ${row("Heard", aisAgoText(aisAgeOf(s)) + " ago, " + s.n + " messages, " + (s.db != null ? s.db + " dB, " : "") + "AIS " + s.chan)}`;
  $("aisDetX").onclick = () => { AIS.sel = null; aisRenderTable(); aisDraw(); };
}
function onAis(d) {
  AIS.list = d.ships || []; AIS.stats = d.stats || {}; AIS.active = !!d.active; AIS.src = d.active ? d.src || "" : ""; AIS.t = performance.now();
  if (d.rx && !AIS.rxSet) { $("aisRx").value = d.rx; AIS.rxSet = true; }
  if (!AIS.view.user) aisFit();
  if (aisTabOpen()) { aisRenderTable(); aisDraw(); }
  else if (AIS.stats.msgs) { const b = $("aisBadge"); b.textContent = AIS.list.length; b.hidden = !AIS.list.length; }
  aisStat();
}
function aisSize() {
  const c = $("aisMap"), r = c.parentElement.getBoundingClientRect(), dpr = window.devicePixelRatio || 1;
  const w = Math.max(200, Math.round(r.width)), h = Math.max(200, Math.round(r.height));
  if (c.width !== Math.round(w * dpr) || c.height !== Math.round(h * dpr)) { c.width = Math.round(w * dpr); c.height = Math.round(h * dpr); c.style.width = w + "px"; c.style.height = h + "px"; }
  return [c.getContext("2d"), w, h, dpr];
}
function aisFit() {
  const r = adsRef(), pts = AIS.list.filter((s) => s.lat != null && aisAgeOf(s) < 3600).map((s) => [s.lat, s.lon]);
  if (r) pts.push(r);
  if (!pts.length) return;
  const [, w, h] = aisSize();
  const cLat = (Math.min(...pts.map((p) => p[0])) + Math.max(...pts.map((p) => p[0]))) / 2, cLon = (Math.min(...pts.map((p) => p[1])) + Math.max(...pts.map((p) => p[1]))) / 2;
  let z = 13;
  for (; z > 3; z -= 0.25) {
    const cx = adsMx(cLon, z), cy = adsMy(cLat, z);
    if (pts.every((p) => Math.abs(adsMx(p[1], z) - cx) < w * 0.42 && Math.abs(adsMy(p[0], z) - cy) < h * 0.42)) break;
  }
  Object.assign(AIS.view, { lat: cLat, lon: cLon, z: Math.min(z, 12) });
}
function aisZoom(dz, px, py) {
  const [, w, h] = aisSize(), v = AIS.view;
  px = px ?? w / 2; py = py ?? h / 2;
  const z0 = v.z, cx = adsMx(v.lon, z0), cy = adsMy(v.lat, z0);
  const lon = adsLon(cx + px - w / 2, z0), lat = adsLat(cy + py - h / 2, z0);
  v.z = Math.max(3, Math.min(14, v.z + dz)); v.user = true;
  v.lon = lon - (px - w / 2) / (256 * 2 ** v.z) * 360; v.lat = adsLat(adsMy(lat, v.z) - (py - h / 2), v.z);
  aisDraw();
}
function aisDraw() { if (!AIS.raf) AIS.raf = requestAnimationFrame(aisRender); }
function aisRender() {
  AIS.raf = 0;
  if (!aisTabOpen()) return;
  const [ctx, w, h, dpr] = aisSize(), v = AIS.view, z = v.z, light = adsLight(), style = adsMapStyle();
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.fillStyle = light ? "#cfe0ee" : "#16222e"; ctx.fillRect(0, 0, w, h);
  const ox = adsMx(v.lon, z) - w / 2, oy = adsMy(v.lat, z) - h / 2, P = (lat, lon) => [adsMx(lon, z) - ox, adsMy(lat, z) - oy];
  if (style === "plain" || style === "plaindark") {
    ctx.strokeStyle = light ? "rgba(60,90,120,.18)" : "rgba(150,180,210,.12)"; ctx.lineWidth = 1;
    const gs = z >= 9 ? 0.25 : z >= 7 ? 1 : z >= 5 ? 2 : 5;
    for (let lo = Math.floor(adsLon(ox, z) / gs) * gs; lo <= adsLon(ox + w, z); lo += gs) { const x = adsMx(lo, z) - ox; ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, h); ctx.stroke(); }
    for (let la = Math.floor(adsLat(oy + h, z) / gs) * gs; la <= adsLat(oy, z); la += gs) { const y = adsMy(la, z) - oy; ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(w, y); ctx.stroke(); }
  }
  if (style === "bright" || style === "dark") {
    const zi = Math.max(3, Math.min(14, Math.round(z))), n = 2 ** zi, ts = 256 * 2 ** (z - zi);
    ctx.save();
    if (!light && "filter" in ctx) ctx.filter = "invert(1) hue-rotate(180deg) brightness(.95) saturate(.6)";
    for (let tx = Math.floor(ox / ts); tx <= Math.floor((ox + w) / ts); tx++) {
      for (let ty = Math.max(0, Math.floor(oy / ts)); ty <= Math.min(n - 1, Math.floor((oy + h) / ts)); ty++) {
        const key = `${zi}/${((tx % n) + n) % n}/${ty}`;
        let im = ADS.tiles.get(key);
        if (!im) {
          if (ADS.tiles.size > 400) ADS.tiles.delete(ADS.tiles.keys().next().value);
          im = new Image(); im.src = `https://tile.openstreetmap.org/${key}.png`; im._ok = false;
          im.onload = () => { im._ok = true; aisDraw(); adsDraw(); };
          ADS.tiles.set(key, im);
        }
        if (im._ok) ctx.drawImage(im, Math.round(tx * ts - ox), Math.round(ty * ts - oy), Math.ceil(ts) + 1, Math.ceil(ts) + 1);
      }
    }
    ctx.restore();
    ctx.fillStyle = "rgba(0,0,0,.55)"; ctx.fillRect(w - 168, h - 17, 168, 17);
    ctx.fillStyle = "#cfd6df"; ctx.font = "10px sans-serif"; ctx.textAlign = "right"; ctx.fillText("© OpenStreetMap contributors", w - 5, h - 5);
  }
  const ref = adsRef();
  if (ref) {
    const [rx, ry] = P(ref[0], ref[1]);
    ctx.fillStyle = "#4ddb7a"; ctx.beginPath(); ctx.arc(rx, ry, 5, 0, 7); ctx.fill(); ctx.strokeStyle = light ? "#fff" : "#0b0e12"; ctx.lineWidth = 1.5; ctx.stroke();
  }
  const rows = aisList().filter((s) => s.lat != null), showTrail = $("aisTrails").checked, showName = $("aisLabels").checked;
  AIS.hit = [];
  ctx.font = "11px sans-serif"; ctx.textAlign = "left";
  for (const s of rows) {
    const age = aisAgeOf(s), alpha = age > 1800 ? 0.35 : age > 600 ? 0.6 : 1, [x, y] = P(s.lat, s.lon);
    if (x < -30 || y < -30 || x > w + 30 || y > h + 30) continue;
    AIS.hit.push([x, y, s.mmsi]);
    if ((showTrail || s.mmsi === AIS.sel) && s.trail && s.trail.length > 1) {
      ctx.strokeStyle = aisColor(s, 0.55 * alpha); ctx.lineWidth = 1.5; ctx.beginPath();
      s.trail.forEach((p, i) => { const [tx, ty] = P(p[0], p[1]); i ? ctx.lineTo(tx, ty) : ctx.moveTo(tx, ty); }); ctx.lineTo(x, y); ctx.stroke();
    }
    ctx.fillStyle = aisColor(s, alpha); ctx.strokeStyle = light ? "rgba(20,30,40,.9)" : "rgba(0,0,0,.8)"; ctx.lineWidth = 1;
    ctx.save(); ctx.translate(x, y);
    const dir = s.hdg != null ? s.hdg : s.cog;
    if (s.cls === "AtoN") { ctx.rotate(Math.PI / 4); ctx.fillRect(-4, -4, 8, 8); ctx.strokeRect(-4, -4, 8, 8); }
    else if (s.cls === "Base") { ctx.fillRect(-5, -5, 10, 10); ctx.strokeRect(-5, -5, 10, 10); }
    else if (dir != null && (s.sog || 0) > 0.5) {
      ctx.rotate((dir * Math.PI) / 180); ctx.beginPath(); ctx.moveTo(0, -9); ctx.lineTo(5.5, 7); ctx.lineTo(0, 4); ctx.lineTo(-5.5, 7); ctx.closePath(); ctx.fill(); ctx.stroke();
    } else { ctx.beginPath(); ctx.arc(0, 0, 4.5, 0, 7); ctx.fill(); ctx.stroke(); }
    ctx.restore();
    if (s.mmsi === AIS.sel) { ctx.strokeStyle = "#ffcc33"; ctx.lineWidth = 2; ctx.beginPath(); ctx.arc(x, y, 13, 0, 7); ctx.stroke(); }
    if ((showName && z >= 9 && s.name) || s.mmsi === AIS.sel) {
      ctx.fillStyle = light ? "rgba(15,25,40,.95)" : "rgba(235,240,247,.95)"; ctx.fillText(s.name || String(s.mmsi), x + 9, y - 6);
    }
  }
  if (!rows.length) {
    ctx.fillStyle = light ? "#3c4c5c" : "#9fb0c3"; ctx.font = "13px sans-serif"; ctx.textAlign = "center";
    ctx.fillText(AIS.stats && AIS.stats.msgs ? "No ships with a position yet …" : "Press ▶ Start AIS to listen for ships", w / 2, h / 2);
  }
}
(function aisEvents() {
  const c = $("aisMap");
  let drag = null;
  c.addEventListener("pointerdown", (e) => { c.setPointerCapture(e.pointerId); drag = { x: e.clientX, y: e.clientY, lat: AIS.view.lat, lon: AIS.view.lon, moved: false }; c.classList.add("drag"); });
  c.addEventListener("pointermove", (e) => {
    if (!drag) return;
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true;
    if (!drag.moved) return;
    const z = AIS.view.z;
    AIS.view.lon = adsLon(adsMx(drag.lon, z) - dx, z); AIS.view.lat = adsLat(adsMy(drag.lat, z) - dy, z); AIS.view.user = true; aisDraw();
  });
  c.addEventListener("pointerup", (e) => {
    c.classList.remove("drag");
    if (drag && !drag.moved) {
      const r = c.getBoundingClientRect(), x = e.clientX - r.left, y = e.clientY - r.top;
      let best = null, bd = 16;
      for (const [hx, hy, id] of AIS.hit) { const dd = Math.hypot(hx - x, hy - y); if (dd < bd) { bd = dd; best = id; } }
      AIS.sel = best === AIS.sel ? null : best; aisRenderTable(); aisDraw();
    }
    drag = null;
  });
  c.addEventListener("wheel", (e) => { e.preventDefault(); const r = c.getBoundingClientRect(); aisZoom(e.deltaY < 0 ? 0.5 : -0.5, e.clientX - r.left, e.clientY - r.top); }, { passive: false });
  c.addEventListener("dblclick", (e) => { const r = c.getBoundingClientRect(); aisZoom(1, e.clientX - r.left, e.clientY - r.top); });
  new ResizeObserver(() => aisDraw()).observe(c.parentElement);
  $("aisTable").querySelector("tbody").addEventListener("click", (e) => {
    const tr = e.target.closest("tr[data-m]"); if (!tr) return;
    const m = +tr.dataset.m, s = AIS.list.find((x) => x.mmsi === m);
    AIS.sel = AIS.sel === m ? null : m;
    if (AIS.sel && s && s.lat != null) { AIS.view.lat = s.lat; AIS.view.lon = s.lon; AIS.view.user = true; }
    aisRenderTable(); aisDraw();
  });
})();
$("aisStart").onclick = () => { const rx = $("aisRx").value; send({ cmd: "ais_start", rx }); toast(rx === "dongle" ? "Switching the discone dongle to AIS ships …" : "Tuning the RSP2 to AIS ships …", "info"); };
$("aisStop").onclick = () => { send({ cmd: "ais_stop" }); toast("AIS stopped", "info"); };
$("aisRx").onchange = () => { AIS.rxSet = true; aisStat(); };
$("aisClear").onclick = () => { AIS.list = []; AIS.stats = {}; AIS.sel = null; send({ cmd: "ais_clear" }); aisRenderTable(); aisDraw(); aisStat(); };
$("aisFit").onclick = () => { AIS.view.user = false; aisFit(); aisDraw(); };
$("aisZoomIn").onclick = () => aisZoom(1); $("aisZoomOut").onclick = () => aisZoom(-1);
["aisType", "aisAge", "aisPosOnly", "aisTrails", "aisLabels"].forEach((id) => $(id).addEventListener("change", () => { aisRenderTable(); aisDraw(); }));
$("aisFind").addEventListener("input", () => { aisRenderTable(); aisDraw(); });
$("aisExport").addEventListener("click", () => { const b = new Blob(["\ufeff" + AIS.csv], { type: "text/csv" }); $("aisExport").href = URL.createObjectURL(b); });
setInterval(() => { if (aisTabOpen()) { aisRenderTable(); aisDraw(); } }, 5000);

/* ----- space data: AO-73 telemetry (28 Dec, Andy: "telemetry and scientific data i would love to receive") ----- */
const SPACE = { d: null, live: null };
const spaceOpen = () => $("tab-space").classList.contains("active");
function spaceOn(d) {
  const o = SPACE.d || {}; SPACE.d = { ...o, ...d };                 // a frame's update has no pass list: keep the one we have
  if (d.live) SPACE.live = d.live;
  if (spaceOpen()) spaceRender();
}
const spAgo = (t) => { const s = Date.now() / 1000 - t; return s < 90 ? "just now" : s < 5400 ? Math.round(s / 60) + " min ago" : s < 129600 ? Math.round(s / 3600) + " h ago" : Math.round(s / 86400) + " days ago"; };
function spaceStat() {
  if (!spaceOpen()) return;
  const d = SPACE.d || {}, l = SPACE.live || {}, now = Date.now() / 1000, p = (d.next || []).find((x) => x.los > now);
  let t;
  if (l.on) t = `<span class="run">● Listening</span> on ${(l.freq / 1e6).toFixed(4)} MHz · <b>${l.good || 0}</b> frame${l.good === 1 ? "" : "s"}` + (l.snr != null ? ` · signal ${l.snr} dB` : "");
  else if (p) t = (p.aos <= now ? "<b>Overhead now</b>" : `Next pass <b>${fmtLocal(p.aos)}</b>`) + `, up to ${p.max_el}°`;
  else t = d.observer === false ? "Set your position in the SCHEDULER to see its passes" : "Fetching its orbit …";
  $("spStat").innerHTML = t + (d.total ? ` · ${d.total.toLocaleString()} frames so far` : "");
}
/* one chart: lines over time, with the satellite's nights shaded. rows: [time, v1, v2 ...]; dark(row) says when it was in shadow */
function spChart(title, unit, rows, lines, dark, xfmt) {
  const W = 640, H = 210, L = 44, R = 12, T = 10, B = 24;
  const vs = rows.flatMap((r) => lines.map((l) => l.v(r))).filter((v) => v != null && isFinite(v));
  if (rows.length < 2 || !vs.length) return "";
  let lo = Math.min(...vs), hi = Math.max(...vs); if (hi - lo < 1e-6) { hi += 1; lo -= 1; }
  const raw = (hi - lo) / 4, mag = 10 ** Math.floor(Math.log10(raw)), st = [1, 2, 5, 10].map((m) => m * mag).find((x) => x >= raw);
  lo = Math.floor(lo / st) * st; hi = Math.ceil(hi / st) * st;
  const t0 = rows[0][0], t1 = rows[rows.length - 1][0], x = (t) => L + (t - t0) / (t1 - t0) * (W - L - R), y = (v) => T + (hi - v) / (hi - lo) * (H - T - B);
  const gap = (t1 - t0) / rows.length * 4, dp = st < 1 ? (st < 0.1 ? 2 : 1) : 0;
  let g = "";
  for (let i = 0, s = null; i <= rows.length; i++) {
    const on = i < rows.length && dark && dark(rows[i]);
    if (on && s === null) s = i;
    if (!on && s !== null) { g += `<rect class="sp-dark" x="${x(rows[s][0]).toFixed(1)}" y="${T}" width="${Math.max(1, x(rows[Math.min(i, rows.length - 1)][0]) - x(rows[s][0])).toFixed(1)}" height="${H - T - B}"/>`; s = null; }
  }
  for (let v = lo; v <= hi + st / 2; v += st) g += `<line class="sp-grid" x1="${L}" x2="${W - R}" y1="${y(v).toFixed(1)}" y2="${y(v).toFixed(1)}"/><text class="sp-ax" x="${L - 6}" y="${(y(v) + 4).toFixed(1)}" text-anchor="end">${v.toFixed(dp)}</text>`;
  for (let i = 0; i <= 4; i++) { const t = t0 + (t1 - t0) * i / 4; g += `<text class="sp-ax" x="${x(t).toFixed(1)}" y="${H - 6}" text-anchor="${i === 0 ? "start" : i === 4 ? "end" : "middle"}">${xfmt(t, t0, t1)}</text>`; }
  for (const l of lines) {
    let p = "", last = null;
    for (const r of rows) { const v = l.v(r); if (v == null) { last = null; continue; } p += (last === null || r[0] - last > gap ? "M" : "L") + x(r[0]).toFixed(1) + " " + y(v).toFixed(1); last = r[0]; }
    g += `<path class="sp-line ${l.c}" d="${p}"/>`;
  }
  return `<figure class="sp-chart"><figcaption>${title} <span class="muted small">${unit}</span></figcaption><svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(title)}">${g}</svg>
    ${lines.length > 1 ? `<div class="sp-key small">${lines.map((l) => `<span><svg width="22" height="8"><path class="sp-line ${l.c}" d="M0 4L22 4"/></svg> ${l.n}</span>`).join("")}</div>` : ""}</figure>`;
}
function spaceRender() {
  const d = SPACE.d; spaceStat();
  if (!d) return;
  $("spAuto").checked = !!d.enabled;
  $("spCsv1").href = `/space/ao73_orbit.csv?token=${encodeURIComponent(token)}`; $("spCsv2").href = `/space/ao73_frames.csv?token=${encodeURIComponent(token)}`;
  $("spCsv1").hidden = !(d.orbit || []).length; $("spCsv2").hidden = !d.last;
  if (!d.last) {
    $("spCards").innerHTML = `<div class="sp-empty">Nothing received yet. Tick <b>Record every pass with the discone</b>: the first readings arrive on its next good pass.</div>`;
    $("spCharts").innerHTML = $("spMsgs").innerHTML = ""; return;
  }
  const l = d.last, n = l.now, pc = Object.values(n.panel_c), card = (k, v, s) => `<div class="sp-card"><div class="muted small">${k}</div><div class="sp-val">${v}</div><div class="muted small">${s || "&nbsp;"}</div></div>`;
  $("spCards").innerHTML = card("Newest frame", spAgo(l.t), fmtLocal(l.t))
    + card("Where it was", n.eclipse ? "🌑 Earth's shadow" : "☀ In sunlight", n.safe_mode ? "safe mode" : "")
    + card("Battery", n.battery_v.toFixed(2) + " V", n.battery_c + " °C")
    + card("Solar power", n.solar_ma + " mA", "satellite uses " + n.system_ma + " mA")
    + card("Side panels", (Math.round(Math.min(...pc)) === Math.round(Math.max(...pc)) ? "" : Math.round(Math.min(...pc)) + " to ") + Math.round(Math.max(...pc)) + " °C", "outside, four sides")
    + card("Radio", Math.round(n.radio_c) + " °C", "sending " + Math.round(n.power_mw) + " mW")
    + card("Computer restarts", n.reboots.toLocaleString(), "since launch");
  let o = d.orbit || [];                               // [time, black chassis, silver chassis, black panel, silver panel, battery V, solar mA]
  for (let i = o.length - 1; i > 0; i--) if (o[i][0] - o[i - 1][0] > 1800) { o = o.slice(i); break; }       // the newest unbroken stretch
  const hm = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }), night = (r) => r[6] === 0;
  let h = spChart("Metal bars in space", "°C · shaded = in the Earth's shadow", o, [{ n: "black bar, on the body", c: "a", v: (r) => r[1] }, { n: "silver bar, on the body", c: "b", v: (r) => r[2] },
    { n: "black bar, on a solar panel", c: "a dash", v: (r) => r[3] }, { n: "silver bar, on a solar panel", c: "b dash", v: (r) => r[4] }], night, hm)
    + spChart("Solar power", "mA", o, [{ n: "", c: "c", v: (r) => r[6] }], night, hm) + spChart("Battery", "V", o, [{ n: "", c: "d", v: (r) => r[5] }], night, hm);
  const m = ((d.detail || {}).rows || []).map((r) => [r.s, ...r.sun]);
  h += spChart("Spinning: the light on five of its sides", "sensor reading, one minute second by second" + (d.detail && d.detail.t ? " · " + hm(d.detail.t) : ""), m,
    ["+X", "+Y", "−Y", "+Z", "−Z"].map((nm, i) => ({ n: nm, c: "s" + i, v: (r) => r[i + 1] })), null, (t) => Math.round(t) + " s");
  $("spCharts").innerHTML = h;
  $("spMsgs").innerHTML = (d.messages || []).length ? `<h4 style="margin:12px 0 4px">Messages it carries</h4>` + d.messages.slice(0, 9).map((x) => `<div class="sp-msg">${esc(x.text)} <span class="muted small">· ${spAgo(x.t)}</span></div>`).join("") : "";
}
$("spAuto").onchange = () => { send({ cmd: "sat_cfg", id: "ao73", enabled: $("spAuto").checked }); if (SPACE.d) SPACE.d.enabled = $("spAuto").checked; setTimeout(() => send({ cmd: "space_status" }), 4000); };
$("spNow").onclick = () => { send({ cmd: "rx3_tune", freq: 145935000, mode: "DIG" }); setTimeout(() => send({ cmd: "rx_cmd", id: "discone", action: "decoder", value: "funcube" }), 300); toast("Discone on 145.935 MHz, decoder running", "info"); };
setInterval(() => { if (spaceOpen()) { spaceStat(); pkStat(); } }, 5000);
/* CANVAS: the readings in its newest status packet, then every packet, newest first */
const PKT = { d: null, live: null, open: new Set() };
function packetsOn(d) { PKT.d = { ...(PKT.d || {}), ...d }; if (d.live) PKT.live = d.live; if (spaceOpen()) pkRender(); }
function pkStat() {
  if (!spaceOpen()) return;
  const d = PKT.d || {}, l = PKT.live || {}, now = Date.now() / 1000, p = (d.next || []).find((x) => x.los > now);
  let t;
  if (l.on) t = `<span class="run">● Listening</span> on ${(l.freq / 1e6).toFixed(4)} MHz · <b>${l.good || 0}</b> packet${l.good === 1 ? "" : "s"}` + (l.snr != null && l.snr > 1.5 ? ` · signal ${l.snr} dB` : "");
  else if (p) t = (p.aos <= now ? "<b>Overhead now</b>" : `Next pass <b>${fmtLocal(p.aos)}</b>`) + `, up to ${p.max_el}°`;
  else t = d.observer === false ? "Set your position in the SCHEDULER to see its passes" : "Fetching its orbit …";
  $("pkStat").innerHTML = t + (d.total ? ` · ${d.total.toLocaleString()} packets so far` : "");
}
function pkRender() {
  const d = PKT.d; pkStat();
  if (!d) return;
  $("pkAuto").checked = !!d.enabled;
  $("pkCsv").href = `/space/canvas_packets.csv?token=${encodeURIComponent(token)}`; $("pkCsv").hidden = !d.total;
  $("pkCsv2").href = `/space/canvas_readings.csv?token=${encodeURIComponent(token)}`; $("pkCsv2").hidden = !(d.recent || []).some((x) => x.read);
  const r = d.recent || [];
  if (!r.length) {
    $("pkCards").innerHTML = `<div class="sp-empty">Nothing received yet. Its packets are short and weak, so high passes are the ones to wait for.</div>`;
    $("pkList").innerHTML = ""; return;
  }
  const card = (k, v, s) => `<div class="sp-card"><div class="muted small">${k}</div><div class="sp-val" title="${esc(String(v))}">${esc(String(v))}</div><div class="muted small">${esc(s || "") || "&nbsp;"}</div></div>`;
  const n = r[0], c = r.find((x) => x.clock), s = r.find((x) => x.read), q = s && s.read;
  if (q) {
    const turn = q.spin >= 0.05 ? 360 / q.spin : 0;
    $("pkCards").innerHTML = card("Newest readings", spAgo(s.t), fmtLocal(s.t))
      + card("Where it was", q.shadow ? "🌑 Earth's shadow" : "☀ In sunlight", "solar panels at " + q.panel_v.toFixed(1) + " V")
      + card("Battery", q.soc + "%", q.bus_v.toFixed(2) + " V, " + (q.charging ? "charging" : "not charging"))
      + card("Angle off the Sun", q.off_sun == null ? "Not in view" : Math.round(q.off_sun) + "°", q.sun)
      + card("Turning", q.spin.toFixed(1) + " °/s", !turn ? "holding still" : "once round in " + (turn < 100 ? Math.round(turn) + " s" : Math.round(turn / 60) + " min"))
      + card("Inside", Math.round(q.t_cdh) + " °C", "computer board; backplane " + Math.round(q.t_back) + " °C")
      + card("Computer on for", q.up_days < 1 ? Math.round(q.up_days * 24) + " hours" : q.up_days.toFixed(1) + " days", "since its last start")
      + card("Commands obeyed", q.cmd_ok.toLocaleString(), q.cmd_no + " refused")
      + card("Lightning instrument", q.instrument ? "On" : "Off", "science transmitter " + (q.science_tx ? "on" : "off"))
      + card("Packets", d.total.toLocaleString(), "kept so far");
  } else $("pkCards").innerHTML = card("Newest packet", spAgo(n.t), fmtLocal(n.t)) + card("Sent by", n.from, "to " + n.to) + card("Packets", d.total.toLocaleString(), (d.types || []).length + " kind" + ((d.types || []).length === 1 ? "" : "s"))
    + (c ? card("Its own clock", new Date(c.clock * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }), (Math.abs(c.clock - c.t) < 2 ? "right to the second" : Math.abs(c.clock - c.t) < 7200 ? Math.round(Math.abs(c.clock - c.t)) + " s " + (c.clock > c.t ? "ahead" : "behind") : new Date(c.clock * 1000).toLocaleDateString())) : "");
  const id = (x) => x.t + x.hex.slice(0, 24), hex = (h) => h.match(/.{1,32}/g).map((l, i) => (i * 16).toString(16).padStart(4, "0") + "  " + l.match(/../g).join(" ").padEnd(48) + " " + l.match(/../g).map((b) => { const v = parseInt(b, 16); return v > 31 && v < 127 ? String.fromCharCode(v) : "."; }).join("")).join("\n");
  $("pkList").innerHTML = `<h4 style="margin:12px 0 4px">Newest packets</h4>` + r.slice(0, 12).map((x) => `<details class="sp-msg sp-pk" data-k="${esc(id(x))}"${PKT.open.has(id(x)) ? " open" : ""}><summary>${fmtLocal(x.t)} · ${x.read ? `${x.read.shadow ? "🌑" : "☀"} battery ${x.read.soc}%, ${x.read.off_sun == null ? "no Sun in view" : Math.round(x.read.off_sun) + "° off the Sun"}, turning ${x.read.spin.toFixed(1)}°/s · ` : ""}${x.type != null ? "type " + x.type + " · " : ""}${x.size} bytes${x.count != null ? ` · no. ${x.count}` : ""}${x.fixed ? ` · <span class="muted">${x.fixed} bit${x.fixed === 1 ? "" : "s"} mended</span>` : ""}${x.text ? ` · “${esc(x.text.slice(0, 80))}”` : ""}</summary>${x.read ? `<p class="small muted" style="margin:6px 0">Every reading. A number without a unit is shown as the satellite sent it.</p><div class="sp-all">${x.read.all.map((v, i) => `<div><span>${esc((d.labels || [])[i] || "")}</span><b>${esc(v)}</b></div>`).join("")}</div>` : ""}<pre>${esc(hex(x.hex))}</pre></details>`).join("");
}
$("pkList").addEventListener("toggle", (e) => { const k = e.target.dataset && e.target.dataset.k; if (k) PKT.open[e.target.open ? "add" : "delete"](k); }, true);
$("pkAuto").onchange = () => { send({ cmd: "sat_cfg", id: "canvas", enabled: $("pkAuto").checked }); if (PKT.d) PKT.d.enabled = $("pkAuto").checked; setTimeout(() => send({ cmd: "space_status" }), 4000); };
$("pkNow").onclick = () => { send({ cmd: "rx3_tune", freq: 437250000, mode: "DIG25" }); setTimeout(() => send({ cmd: "rx_cmd", id: "discone", action: "decoder", value: "satpkt" }), 300); toast("Discone on 437.250 MHz, decoder running", "info"); };
setInterval(() => { if (spaceOpen()) send({ cmd: "space_status" }); }, 60000);

/* ----- zombie satellites (2.2.8) ----- */
const ZOMB = { d: null, t: 0, open: "" };
const zombTabOpen = () => $("tab-zomb").classList.contains("active");
const zombHM = (ts) => new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
const zombIn = (s) => { const m = Math.round(s / 60); return m < 1 ? "now" : m < 90 ? "in " + m + " min" : "in " + (m / 60).toFixed(1) + " h"; };
const AZN = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"];
const zombAz = (a) => AZN[Math.round(a / 45) % 8] + " " + Math.round(a) + "°";
function onZombie(d) {
  ZOMB.d = d; ZOMB.t = performance.now();
  if (d.rx && !ZOMB.rxSet) { $("zombRx").value = d.rx; ZOMB.rxSet = true; }
  hfOnlyRxSelects();
  if (zombTabOpen()) zombRender();
}
function zombRender() {
  const d = ZOMB.d;
  if (!d) { $("zombStat").textContent = "Loading …"; return; }
  const now = d.t + (performance.now() - ZOMB.t) / 1000, ses = d.session;
  if ($("zombLat") && document.activeElement !== $("zombLat") && d.observer) { $("zombLat").value = d.observer[0]; $("zombLon").value = d.observer[1]; }
  let st;
  if (!d.have_sgp4) st = "The satellite-prediction library (sgp4) is missing from this copy of AndySDR.";
  else if (!d.observer) st = "Set your position first (boxes above) so AndySDR can work out when each one is overhead.";
  else if (d.fetching) st = "Downloading orbit data … " + (d.fetch && d.fetch[1] ? d.fetch[0] + " of " + d.fetch[1] : "");
  else if (d.err) st = "Orbit download problem: " + d.err + " (press Refresh orbits to try again)";
  else if (d.calculating && !d.sats.some((s) => s.passes)) st = "Working out passes …";
  else st = d.sats.filter((s) => s.el > 0).length + " above your horizon now · " + d.sats.filter((s) => s.heard).length + " of " + d.sats.length + " ever heard here";
  if (ses) st = `${ses.via === "dongle" ? "Discone dongle" : "RSP2"} listening to ${ses.name} on ${(ses.freq / 1e6).toFixed(4)} MHz (Doppler-corrected) · ${Math.ceil(ses.left / 60)} min left`
    + (d.live && d.live.db != null ? ` · carrier check: ${d.live.db} dB above the noise${Math.abs(d.live.off) < 2500 ? ", " + (d.live.off > 0 ? "+" : "") + d.live.off + " Hz from predicted" : ""}` : "");
  $("zombStat").textContent = st;
  $("zombStop").hidden = !ses;
  const rows = d.sats.slice().sort((a, b) => {
    const A = (a.el > 0 ? -1e9 + (-a.el) : (a.passes && a.passes[0] ? a.passes[0].aos : 9e12)), B = (b.el > 0 ? -1e9 + (-b.el) : (b.passes && b.passes[0] ? b.passes[0].aos : 9e12));
    return A - B;
  });
  $("zombList").innerHTML = rows.map((s) => {
    const up = s.el > 0, p = s.passes && s.passes.find((x) => x.los > now), open = ZOMB.open === s.id;
    const next = up ? `<b class="zup">overhead now</b> · ${Math.round(s.el)}° ${zombAz(s.az)}` + (p && p.aos <= now ? ", sets " + zombHM(p.los) : "")
      : p ? `${zombHM(p.aos)} <span class="muted">(${zombIn(p.aos - now)})</span> · up to ${p.max_el}° · from ${zombAz(p.az_aos)}`
      : !s.has_orbit ? '<span class="muted">needs orbit data</span>' : d.calculating ? '<span class="muted">working …</span>' : '<span class="muted">no pass in 24 h</span>';
    const h = s.heard ? `<b>${s.heard.n}×</b> best ${s.heard.best} dB<br><span class="muted small">last ${new Date(s.heard.last * 1000).toLocaleDateString([], { day: "numeric", month: "short" })} ${zombHM(s.heard.last)}</span>` : '<span class="muted">not yet</span>';
    const btns = s.freqs.map((f, i) => `<button class="btn sm${ses && ses.id === s.id && ses.i === i ? " primary" : ""}" data-zl="${s.id}" data-i="${i}" title="Tunes the discone to ${(f.hz / 1e6).toFixed(4)} MHz (${f.mode}) and follows the Doppler shift. ${esc(f.label)}">▶ ${(f.hz / 1e6).toFixed(3)}</button>`).join(" ");
    const dop = up && s.dop ? s.freqs.map((f, i) => `${(s.dop[i] / 1e6).toFixed(4)}`).join(" / ") + " MHz" : "";
    return `<tr class="${up ? "zup-row" : ""}" data-z="${s.id}"><td><b>${esc(s.name)}</b><div class="muted small">${s.year ? s.year + " · " : ""}${s.sun ? "sunlight only · " : ""}NORAD ${s.norad}</div></td>
      <td>${next}${dop ? `<div class="muted small">tune ${dop}</div>` : ""}</td>
      <td>${s.freqs.map((f) => `<div>${(f.hz / 1e6).toFixed(3)} <span class="muted small">${esc(f.label)}</span></div>`).join("")}</td>
      <td>${h}</td><td class="nowrap">${btns}</td></tr>
      ${open ? `<tr class="zdesc"><td colspan="5">${esc(s.what)}</td></tr>` : ""}`;
  }).join("");
  $("zombRecent").innerHTML = d.recent && d.recent.length ? d.recent.slice(0, 12).map((r) => `<div>${new Date(r.t * 1000).toLocaleString([], { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })} · <b>${esc(r.name)}</b> on ${r.freq} MHz · ${r.db} dB above the noise · ${r.off > 0 ? "+" : ""}${r.off} Hz from predicted</div>`).join("")
    : '<span class="muted">Nothing logged yet. A possible carrier is logged when a steady signal 6 dB or more above the noise sits within 2.5 kHz of where the orbit says the satellite should be, for 3 seconds in a row.</span>';
}
$("zombList").addEventListener("click", (e) => {
  const b = e.target.closest("button[data-zl]");
  if (b) { ZOMB.rxSet = true; send({ cmd: "zombie_listen", id: b.dataset.zl, i: +b.dataset.i, rx: $("zombRx").value }); return; }
  const tr = e.target.closest("tr[data-z]");
  if (tr) { ZOMB.open = ZOMB.open === tr.dataset.z ? "" : tr.dataset.z; zombRender(); }
});
$("zombStop").onclick = () => send({ cmd: "zombie_stop" });
$("zombRx").onchange = () => { ZOMB.rxSet = true; };
$("zombRefresh").onclick = () => { send({ cmd: "zombie_status", force: true }); toast("Downloading fresh orbit data …", "info"); };
$("zombClear").onclick = () => { if (confirm("Clear the list of zombies heard?")) send({ cmd: "zombie_clear" }); };
$("zombPosSet").onclick = () => { send({ cmd: "sat_observer", lat: $("zombLat").value.trim().replace(",", "."), lon: $("zombLon").value.trim().replace(",", ".") }); setTimeout(() => send({ cmd: "zombie_status", force: true }), 600); };
setInterval(() => { if (zombTabOpen()) { zombRender(); } }, 2000);
setInterval(() => { if (zombTabOpen()) send({ cmd: "zombie_status" }); }, 10000);

/* ----- images ----- */
const imgUrl = (f) => `/images/${f.split("/").map(encodeURIComponent).join("/")}?token=${encodeURIComponent(token)}&t=${Date.now()}`;
const recUrl = (f) => `/recordings/${f.split("/").map(encodeURIComponent).join("/")}?token=${encodeURIComponent(token)}`;
const fmtMHzUnit = (hz) => (hz ? fmtMHz(hz, 4) + " MHz" : "");
let IMGS = {};
const imgCaption = (x) => [x.name || "Picture", fmtMHzUnit(x.freq), x.when].filter(Boolean).join(" · ");
function renderImages(list) {
  const items = (list || []).map((x) => (typeof x === "string" ? { f: x, name: "", freq: 0, when: "", dl: x.split("/").pop() } : x));
  IMGS = {}; items.forEach((x) => (IMGS[x.f] = x));
  $("imgGrid").innerHTML = items.map((x) => `<figure><img loading="lazy" src="${imgUrl(x.f)}" data-f="${esc(x.f)}">
    <figcaption><b>${esc(x.name || "Picture")}</b>
      <div class="cap-meta">${esc([fmtMHzUnit(x.freq), x.when].filter(Boolean).join(" · "))}</div>
      <div class="cap-file">${esc(x.f)}</div>
      <a class="btn small dl" data-kind="images" data-f="${esc(x.f)}" href="${imgUrl(x.f)}" download="${esc(x.dl || x.f.split("/").pop())}" title="Save this picture to your Downloads folder">⬇ Download</a> <button class="btn small danger del" data-kind="images" data-f="${esc(x.f)}" title="Delete this picture">🗑 Delete</button></figcaption></figure>`).join("") ||
    '<p class="muted">No pictures yet. Tune a WEFAX station in USB and start the WEFAX decoder, or record a Meteor-M pass with the LRPT decoder.</p>';
  $("imgGrid").querySelectorAll("img").forEach((im) => im.onclick = () => {
    const x = IMGS[im.dataset.f] || { f: im.dataset.f, dl: im.dataset.f.split("/").pop() };
    const v = document.createElement("div"); v.className = "imgview";
    v.innerHTML = `<div class="imgbar"><span>${esc(imgCaption(x))}</span><a class="btn small dl" data-kind="images" data-f="${esc(x.f)}" href="${im.src}" download="${esc(x.dl)}">⬇ Download</a><button class="btn small danger del" data-kind="images" data-f="${esc(x.f)}" title="Delete this picture">🗑 Delete</button><span class="muted small">click anywhere else to close</span></div><img src="${im.src}">`;
    v.onclick = () => v.remove();
    v.querySelector("a").onclick = (e) => e.stopPropagation();
    v.querySelector("button.del").onclick = (e) => { e.stopPropagation(); v.remove(); deleteCapture("images", x.f); };
    document.body.appendChild(v);
  });
}
function addImage(f) {
  const ex = [...$("imgGrid").querySelectorAll("img")].find((i) => i.dataset.f === f);
  if (ex) ex.src = imgUrl(f); else send({ cmd: "images" });
}
$("imgRefresh").onclick = () => send({ cmd: "images" });
// On the radio PC itself the desktop window cannot do browser downloads, so AndySDR copies the file into the
// Downloads folder; on a remote PC / phone the normal browser download (the link's own href) is used.
document.addEventListener("click", (e) => {
  const a = e.target.closest("a.dl[data-kind]");
  if (!a || !isLocal) return;
  e.preventDefault(); e.stopPropagation();
  send({ cmd: "save_download", kind: a.dataset.kind, f: a.dataset.f, name: a.getAttribute("download") });
}, true);
// Exports (CSV and the like). On the radio PC the desktop window cannot do browser downloads, so AndySDR shows
// Windows' Save As box and writes the file where you choose. On another PC or a phone the browser saves it (a phone
// puts it in Downloads unless its browser is set to ask where).
function saveFile(name, text) {
  if (isLocal) { send({ cmd: "save_as", name, text }); return; }
  const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([text], { type: "text/csv" }));
  a.download = name; a.style.display = "none"; document.body.appendChild(a); a.click();
  setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 5000);
  toast(`Saved ${name} – look in this device's Downloads`);
}
document.addEventListener("click", (e) => {
  const a = e.target.closest("a[download]");
  if (!a || !isLocal || a.matches("a.dl[data-kind]")) return;
  const href = a.getAttribute("href") || "";
  if (!href.startsWith("/api/")) return;
  e.preventDefault(); e.stopPropagation();
  send({ cmd: "save_as", url: href, name: a.getAttribute("download") || "andysdr_" + href.split("?")[0].split("/").pop() });
}, true);

/* ----- instant replay: what you heard in the last few seconds, for stations you just missed ----- */
try { const v = localStorage.getItem("andysdr_replay_secs"); if (v) $("replaySecs").value = v; } catch (e) {}
$("replaySecs").onchange = () => { try { localStorage.setItem("andysdr_replay_secs", $("replaySecs").value); } catch (e) {} };
function doReplay() {
  const a = $("replayAudio"), secs = $("replaySecs").value;
  a.onerror = () => toast("Nothing was heard in the last " + secs + " seconds", "warn");
  a.src = `/api/replay.wav?secs=${secs}&token=${encodeURIComponent(token)}&t=${Date.now()}`;
  a.play().then(() => toast(`Replaying the last ${secs} s of what you heard`)).catch(() => {});
}
$("replayPlay").onclick = doReplay;
$("replaySave").onclick = () => send({ cmd: "replay_save", secs: +$("replaySecs").value });

function deleteCapture(kind, f) {
  if (confirm(`Delete ${f.split("/").pop()}? This cannot be undone.`)) send({ cmd: "delete_capture", kind, f });
}
document.addEventListener("click", (e) => {
  const b = e.target.closest("button.del[data-kind]");
  if (b) { e.stopPropagation(); deleteCapture(b.dataset.kind, b.dataset.f); }
});

/* ----- recordings ----- */
const fmtSize = (b) => (b >= 1048576 ? (b / 1048576).toFixed(1) + " MB" : Math.max(1, Math.round(b / 1024)) + " KB");
function renderRecordings(list) {
  $("recList").innerHTML = (list || []).map((x) => `<div class="recrow">
      <div class="recinfo"><b>${esc(x.name)}</b>
        <div class="cap-meta">${esc([fmtMHzUnit(x.freq), x.when, fmtSize(x.size || 0)].filter(Boolean).join(" · "))}</div>
        <div class="cap-file">${esc(x.f)}</div></div>
      ${x.iq ? '<span class="muted small">${x.f.startsWith("ao73_") ? "an AO-73 pass that gave nothing, kept to find out why" : "raw IQ for SatDump"}</span>' : `<audio controls preload="none" src="${recUrl(x.f)}"></audio>`}
      <a class="btn small dl" data-kind="recordings" data-f="${esc(x.f)}" href="${recUrl(x.f)}" download="${esc(x.dl || x.f)}" title="Save this recording to your Downloads folder">⬇ Download</a> <button class="btn small danger del" data-kind="recordings" data-f="${esc(x.f)}" title="Delete this recording">🗑 Delete</button></div>`).join("") ||
    '<p class="muted">No recordings yet. Press the REC key to record what you are listening to, or add a "Record audio" capture in the SCHEDULER.</p>';
}
$("recRefresh").onclick = () => send({ cmd: "recordings" });

/* ----- unknown signals: the 📌 Capture button (discone) and its tab ----- */
const UNK = { list: [], unseen: 0, info: {} };
function capBtnSync() {
  const b = $("capBtn"); if (!b) return;
  const on = window.RXID === "discone";
  b.hidden = !on; if (!on) return;
  const left = (window.RX3S && RX3S.cap_left) || 0;
  b.classList.toggle("busy", left > 0);
  b.textContent = left > 0 ? `● Capturing ${Math.ceil(left)} s` : "📌 Capture";
  b.title = "Save the last 10 seconds and the next 20 seconds of this signal (raw radio data, sound and a picture) to the UNKNOWN SIGNALS tab, so it can be identified later";
}
setInterval(capBtnSync, 700);
/* Wide (Andy, 28 Dec: "see more of the band im looking at"): 2.4 MHz of the band on the discone instead of 0.96. Remembered on the PC. */
let rx3WideT = 0;
function rx3WideSync() {
  const l = $("rx3WideLbl"); if (!l) return;
  l.hidden = window.RXID !== "discone";
  if (window.RX3S && Date.now() - rx3WideT > 1500) $("rx3Wide").checked = !!RX3S.wide;      // not while a click is on its way to the radio
}
setInterval(rx3WideSync, 700);
$("rx3Wide").onchange = () => {
  const on = $("rx3Wide").checked; rx3WideT = Date.now();
  send({ cmd: "rx3_cfg", wide: on });
  if (on) $("zoomFit").onclick();                       // show all of it, not the zoomed-in part
  if (on && window.RX3S && !RX3S.manual) toast("Wide is on – you will see it when you tune the discone by hand", "info");
};
$("capBtn").addEventListener("click", () => {
  if (window.RXID !== "discone") { toast("Capture works on the discone for now - switch RX to the discone", "warn"); return; }
  if (window.RX3S && RX3S.cap_left > 0) { toast("Already capturing - it saves 20 seconds after you press", "info"); return; }
  send({ cmd: "capture_unknown" });
  toast("Capturing: the last 10 seconds and the next 20 seconds of this signal", "info");
});
function unkAdded(d) {
  UNK.unseen += 1;
  const bd = $("unkBadge"); if (bd) { bd.textContent = UNK.unseen; bd.hidden = !!document.querySelector("#tab-unk.active"); }
  if (document.querySelector("#tab-unk.active")) send({ cmd: "unknown_list" });
}
function unkDraw(cv, m) {
  if (!cv || !m || !m.spec) return;
  const dpr = window.devicePixelRatio || 1, W = cv.clientWidth || 400, H = cv.clientHeight || 150;
  cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr);
  const g = cv.getContext("2d"); g.scale(dpr, dpr);
  const split = Math.round(H * 0.4);
  // spectrum on top
  const sp = m.spec, lo = Math.min(...sp), hi = Math.max(...sp) || 1;
  g.fillStyle = "#061018"; g.fillRect(0, 0, W, H);
  g.strokeStyle = "#3fd0ff"; g.beginPath();
  sp.forEach((v, i) => { const x = (i / (sp.length - 1)) * W, y = split - 4 - ((v - lo) / Math.max(1, hi - lo)) * (split - 10); i ? g.lineTo(x, y) : g.moveTo(x, y); });
  g.stroke();
  // waterfall below (time runs downwards, oldest at the top)
  const rows = m.wf_rows, cols = m.wf_cols, bin = atob(m.wf);
  const img = g.createImageData(cols, rows);
  for (let i = 0; i < rows * cols; i++) {
    const v = bin.charCodeAt(i) / 255, o = i * 4;
    img.data[o] = Math.round(255 * Math.min(1, Math.max(0, (v - 0.5) * 2.4)));
    img.data[o + 1] = Math.round(255 * Math.min(1, Math.max(0, v < 0.5 ? v * 1.6 : 1.2 - v)));
    img.data[o + 2] = Math.round(255 * Math.min(1, Math.max(0.12, 0.6 - Math.abs(v - 0.2))));
    img.data[o + 3] = 255;
  }
  const tmp = document.createElement("canvas"); tmp.width = cols; tmp.height = rows; tmp.getContext("2d").putImageData(img, 0, 0);
  g.imageSmoothingEnabled = true; g.drawImage(tmp, 0, split, W, H - split);
  // the VFO position and the pre/post marker
  const cx = m.centre_hz, fs = m.fs;
  if (cx && fs && m.freq_hz) {
    const x = ((m.freq_hz - cx) / fs + 0.5) * W;
    g.strokeStyle = "#ff4d4d"; g.beginPath(); g.moveTo(x, 0); g.lineTo(x, H); g.stroke();
  }
  const pre = m.pre_s || 0, tot = pre + (m.post_s || 0);
  if (tot > 0) { const y = split + (H - split) * (pre / tot); g.strokeStyle = "#ffd24d"; g.setLineDash([4, 3]); g.beginPath(); g.moveTo(0, y); g.lineTo(W, y); g.stroke(); g.setLineDash([]); }
}
function unkLoadPicture(x, cv) {
  if (UNK.info[x.id]) { unkDraw(cv, UNK.info[x.id]); return; }
  fetch(recUrl("unknown/" + x.id + "/info.json")).then((r) => r.json()).then((m) => { UNK.info[x.id] = m; unkDraw(cv, m); }).catch(() => {});
}
function renderUnknown(list) {
  UNK.list = list || [];
  const box = $("unkList"); if (!box) return;
  box.innerHTML = UNK.list.length ? UNK.list.map((x) => {
    const a = x.auto || {}, guess = [a.label, a.snr != null ? Math.round(a.snr) + " dB SNR" : "", a.bw ? (a.bw / 1000).toFixed(1) + " kHz wide" : ""].filter(Boolean).join(" · ");
    const dur = x.pending ? "saving…" : `${(x.pre_s || 0) + (x.post_s || 0)} s` + (x.truncated ? ` (stopped early: ${x.truncated})` : "");
    return `<div class="unkcard" data-id="${esc(x.id)}">
      <div class="unkhead"><b>${esc(x.name || (x.freq_hz ? fmtMHz(x.freq_hz, 4) + " MHz" : x.id))}</b>
        <span class="muted small">${esc([x.when, x.freq_hz ? fmtMHz(x.freq_hz, 4) + " MHz" : "", x.mode, dur, x.iq_bytes ? fmtSize(x.iq_bytes) : ""].filter(Boolean).join(" · "))}</span></div>
      <div>
        <div class="small muted">${guess ? "Auto ID thought: " + esc(guess) : "Auto ID had no guess"}${x.decoder ? " · decoder running: " + esc(x.decoder + (x.decoder_sub && x.decoder_sub !== "auto" ? " " + x.decoder_sub : "")) : ""}</div>
        <div class="small muted">${x.fs ? "IQ: centre " + fmtMHz(x.centre_hz, 4) + " MHz · " + (x.fs / 1000) + " kS/s · complex unsigned 8-bit" : ""}</div>
        ${x.pending ? "" : `<audio controls preload="none" src="${recUrl("unknown/" + x.id + "/audio.wav")}" style="width:100%;margin:6px 0"></audio>`}
        <input type="text" class="unk-name" placeholder="Name it, e.g. 'buzzing data at the end of the garden'" value="${esc(x.name || "")}">
        <textarea class="unk-note" placeholder="Notes: what you heard, where, what time">${esc(x.note || "")}</textarea>
        <div class="unkbtns">
          <button class="btn sm unk-open" ${x.freq_hz ? "" : "disabled"}>Open on the discone</button>
          <a class="btn sm dl" data-kind="recordings" data-f="${esc("unknown/" + x.id + "/iq.cu8")}" href="${recUrl("unknown/" + x.id + "/iq.cu8")}" download="${esc(x.id)}_${x.fs || 960000}sps.cu8" title="Save the raw radio data to your Downloads folder">⬇ Download IQ</a>
          <a class="btn sm dl" data-kind="recordings" data-f="${esc("unknown/" + x.id + "/audio.wav")}" href="${recUrl("unknown/" + x.id + "/audio.wav")}" download="${esc(x.id)}.wav" title="Save the sound to your Downloads folder">⬇ Sound</a>
          <button class="btn sm unk-del">Delete</button></div>
      </div>
      <div><canvas class="unk-pic" title="Top: spectrum. Below: waterfall, oldest at the top. Red line: the VFO. Yellow dashes: the moment you pressed Capture"></canvas></div>
    </div>`;
  }).join("") : '<p class="muted">Nothing captured yet. On the discone, press 📌 Capture beside the VFO when a signal will not decode.</p>';
  box.querySelectorAll(".unkcard").forEach((c) => {
    const x = UNK.list.find((q) => q.id === c.dataset.id); if (!x || x.pending) return;
    unkLoadPicture(x, c.querySelector("canvas"));
    const save = () => send({ cmd: "unknown_edit", id: x.id, name: c.querySelector(".unk-name").value, note: c.querySelector(".unk-note").value, quiet: true });
    c.querySelector(".unk-name").addEventListener("change", save);
    c.querySelector(".unk-note").addEventListener("change", save);
    c.querySelector(".unk-open").onclick = () => { if (window.RXID !== "discone") setRxView("discone"); send({ cmd: "rx3_tune", freq: x.freq_hz, mode: x.mode }); showTab("mem"); };
    c.querySelector(".unk-del").onclick = () => { if (confirm("Delete this capture (the radio data, the sound and your notes)? This cannot be undone.")) { delete UNK.info[x.id]; send({ cmd: "unknown_delete", id: x.id }); } };
  });
}
$("unkRefresh").onclick = () => send({ cmd: "unknown_list" });

/* ----- receiver ----- */
function renderDevices(list) {
  list = list || [];
  // The radio in use is not always in the list: the SDRplay API leaves out an RSP2 that is already open, so the
  // Receiver 1 box came up empty (11 Dec 2026). Always show the one we are using, at the top.
  if (DEV && DEV.key && !list.some((d) => d.key === DEV.key)) list = [{ key: DEV.key, label: DEV.label || DEV.key, kind: DEV.kind || "" }, ...list];
  window.DEVLIST = list.length ? list : (window.DEVLIST || []);
  $("devSel").innerHTML = list.map((d) => `<option value="${esc(d.key)}" ${d.key === DEV.key ? "selected" : ""}>${esc(d.label)} (${d.kind})</option>`).join("");
  renderTopRx();
}
function topRxName(d) {
  if (d.kind === "sim") return "Simulator";
  if (d.kind === "sdrplay" || /sdrplay|rsp/i.test(d.label)) return "RSP2 \u00b7 HF loop";
  if (/DIPOLE/i.test(d.label)) return "Dipole \u00b7 137 MHz";              // by the dongle's own name, not the USB socket
  if (/SPARE/i.test(d.label)) return "L-band \u00b7 STD-C";
  if (/discone|21509821/i.test(d.label)) return "Discone";
  return d.label;
}
function renderTopRx() {
  const sel = $("tRxSel"); if (!sel) return;
  syncMainRxName();
  // Receivers 4 and 5 are listed once they are switched on
  sel.innerHTML = Object.entries(RX_NAMES).filter(([v]) => rxListed(v) || window.RXID === v).map(([v, t]) => `<option value="${v}">${esc(t)}</option>`).join("");
  sel.value = window.RXID || "lband";
  renderRxLights();
}
function applyDeviceBandplan() {
  if (!DEV || !DEV.freq_max) return;
  if (!limitBandplan(DEV.freq_min, DEV.freq_max)) return;       // the band plan only lists what this receiver can tune
  MAP_HI = Math.min(6.5e9, Math.max(3e7, DEV.freq_max * 1.12));
  const keep = $("pkPlan").value;
  $("pkPlan").innerHTML = Object.entries(BANDPLAN_CATS).filter(([k]) => mainBands(k).length).map(([k, c]) => `<option value="${k}">${esc(c.label)} (${mainBands(k).length})</option>`).join("");
  if ([...$("pkPlan").options].some((o) => o.value === keep)) $("pkPlan").value = keep;
  fillBands($("pkPlan").value);
  renderBandPlan(); drawBandMap(); queueDraw();
}
function renderDevice() {
  if (!DEV || !DEV.key) return;
  applyDeviceBandplan();
  if (knobs.gain) { knobs.gain.min = DEV.gain_min; knobs.gain.max = gainMax(); knobs.gain.render(); }
  // The radio in use must always be in the Receiver box and selected. When the saved main receiver was missing at start
  // the box came up empty (21 Dec 2026) and there was nothing to choose: add the one in use if it is not listed.
  if (![...$("devSel").options].some((o) => o.value === DEV.key))
    $("devSel").insertAdjacentHTML("afterbegin", `<option value="${esc(DEV.key)}">${esc(DEV.label || DEV.key)} (${esc(DEV.kind || "")})</option>`);
  [...$("devSel").options].forEach((o) => (o.selected = o.value === DEV.key));
  $("rateSel").innerHTML =(DEV.rates || []).filter((r) => r >= 960000).map((r) => `<option value="${r}" ${r === DEV.sample_rate ? "selected" : ""}>${(r / 1e6).toFixed(2)} MS/s</option>`).join("");
  $("antSel").innerHTML = (DEV.antennas || []).map((a) => `<option ${a === DEV.antenna ? "selected" : ""}>${esc(a)}</option>`).join("") || "<option>default</option>";
  $("antHfSel").innerHTML = `<option value="">the same input</option>` + (DEV.antennas || []).map((a) => `<option ${a === DEV.antenna_hf ? "selected" : ""}>${esc(a)}</option>`).join("");
  $("antHfSel").parentElement.hidden = (DEV.antennas || []).length < 2;
  const box = $("devSettings");
  box.innerHTML = (DEV.settings || []).map((s, i) => {
    let ctl;
    if (s.type === 0) ctl = `<input type="checkbox" data-i="${i}" ${String(s.value).toLowerCase() === "true" ? "checked" : ""}>`;
    else if (s.options && s.options.length) ctl = `<select data-i="${i}">${s.options.map((o) => `<option ${o === s.value ? "selected" : ""}>${esc(o)}</option>`).join("")}</select>`;
    else ctl = `<input class="inp" data-i="${i}" value="${esc(s.value)}" style="width:7em"><button class="btn sm" data-set="${i}">Set</button>`;
    return `<label title="${esc(s.description)}">${ctl} ${esc(s.name)}</label>`;
  }).join("");
  box.querySelectorAll("input[type=checkbox][data-i], select[data-i]").forEach((el) => el.onchange = () => {
    const s = DEV.settings[+el.dataset.i]; send({ cmd: "device_setting", key: s.key, value: el.type === "checkbox" ? String(el.checked) : el.value });
  });
  box.querySelectorAll("[data-set]").forEach((b) => b.onclick = () => {
    const s = DEV.settings[+b.dataset.set]; send({ cmd: "device_setting", key: s.key, value: box.querySelector(`input[data-i="${b.dataset.set}"]`).value });
  });
  const so = DEV.soapy || {}, sp = so.sdrplay || {};
  $("soapyInfo").textContent = (sp.available ? `SDRplay API ${sp.version} ready. ` : `SDRplay API not found (install it from sdrplay.com for RSP receivers). `) +
    (so.available ? `SoapySDR ${so.version || ""} – driver modules: ${(so.modules || []).map((m) => m.split(/[\\/]/).pop()).join(", ")}`
    : `SoapySDR not loaded (${so.error || "not installed"}) – RTL-SDR/Airspy/HackRF need it; see Help › Receivers.`);
}
const BIAS_CHIP = {
  ok: ["● On – noise floor steady", "pic"], settling: ["… settling (measuring)", ""], off: ["Off", ""], no_path: ["⚠ On, but not reaching the antenna", "warn"],
  drop: ["⚠ Noise floor has dropped – power lost?", "warn"], testing: ["Testing …", ""], unsupported: ["Not available on this receiver", ""],
};
function renderBias(b) {
  const card = $("biasCard"); if (!card) return;
  card.hidden = !b || !b.supported; if (card.hidden) return;
  let c = BIAS_CHIP[b.state] || ["–", ""];
  if (b.state === "ok" && b.result && b.result.state === "ok") c = [`● Verified – powered antenna adds ${(b.result.on_db - b.result.off_db).toFixed(1)} dB`, "pic"];
  else if (b.state === "ok" && b.result && b.result.state === "none") c = ["● On – no change seen in power check", ""];
  $("biasChip").textContent = c[0]; $("biasChip").className = "sig-chip " + c[1];
  $("biasAnt").textContent = b.antenna || "–";
  $("biasEff").textContent = !b.on ? "(bias-T is off)" : b.effective ? "Yes" : "NO – select Antenna B";
  $("biasFloor").textContent = b.floor == null ? "–" : b.floor.toFixed(1) + " dB";
  $("biasDelta").textContent = b.delta == null ? "–" : (b.delta > 0 ? "+" : "") + b.delta.toFixed(1) + " dB";
  $("biasOvl").textContent = `${b.overloads}` + (b.overload_rate > 2 ? ` (${b.overload_rate}/min – lower RF GAIN)` : "");
  const h = b.hist || [];
  if (h.length > 1) {
    const lo = Math.min(...h) - 1, hi = Math.max(...h) + 1, w = 240 / (h.length - 1);
    $("biasSpark").innerHTML = `<polyline fill="none" stroke="currentColor" stroke-width="1.5" points="${h.map((v, i) => `${(i * w).toFixed(1)},${(38 - ((v - lo) / (hi - lo)) * 36).toFixed(1)}`).join(" ")}"/>`;
  }
  $("biasMsg").textContent = b.result ? b.result.text : "";
  $("biasTest").disabled = b.state === "testing" || !b.on;
}
$("biasTest").onclick = () => send({ cmd: "bias_test" });
$("devOpen").onclick = () => send({ cmd: "device", key: $("devSel").value });
$("tRxSel").onchange = () => setRxView($("tRxSel").value);   // switches the VFO, waterfall, gain and audio; every receiver keeps its job
$("devRefresh").onclick = () => send({ cmd: "refresh_devices" });
$("tcpAdd").onclick = () => { if ($("tcpAddr").value.includes(":")) send({ cmd: "add_rtltcp", addr: $("tcpAddr").value.trim() }); else toast("Use host:port, e.g. 192.168.1.20:1234", "warn"); };
$("rateSel").onchange = () => send({ cmd: "device_setting", key: "sample_rate", value: +$("rateSel").value });
$("antSel").onchange = () => send({ cmd: "device_setting", key: "antenna", value: $("antSel").value });
$("antHfSel").onchange = () => send({ cmd: "device_setting", key: "antenna_hf", value: $("antHfSel").value });
$("ppmSet").onclick = () => send({ cmd: "device_setting", key: "ppm", value: +$("ppmInp").value });
$("gainAgc").onclick = () => send({ cmd: "agc", on: !$("agcChk").checked });
$("agcChk").onchange = () => send({ cmd: "agc", on: $("agcChk").checked });
$("autoGain").onchange = (e) => send({ cmd: "settings", values: { auto_gain: e.target.checked }, quiet: true });
if ($("hfOnly")) $("hfOnly").onchange = (e) => send({ cmd: "settings", values: { rsp2_hf_only: e.target.checked }, quiet: true });

/* ----- settings / remote ----- */
["setDelay", "setDwell", "setDeemph"].forEach((id) => ($(id).onchange = () => send({ cmd: "settings", values: { scan_delay: +$("setDelay").value, scan_dwell: +$("setDwell").value, deemphasis_us: +$("setDeemph").value } })));
$("setPass").onclick = () => {
  const p = $("newPass").value.trim();
  if (p.length < 4) { toast("Password must be at least 4 characters", "warn"); return; }
  send({ cmd: "settings", values: { password: p } }); $("netPass").textContent = p; $("newPass").value = "";
};
$("reqLocal").onchange = () => send({ cmd: "settings", values: { require_password_local: $("reqLocal").checked } });
$("loginGo").onclick = () => { token = $("loginPass").value; send({ cmd: "auth", password: token }); };
$("loginPass").addEventListener("keydown", (e) => { if (e.key === "Enter") $("loginGo").click(); });

/* ----- button style: Neon outline (default) or Classic, remembered on this device ----- */
(function btnStyle() {
  let v = "neon"; try { v = localStorage.getItem("andysdr_btnstyle") || "neon"; } catch (e) { /* private mode */ }
  const apply = (x) => { if (x === "neon") document.body.dataset.btn = "neon"; else delete document.body.dataset.btn; };
  apply(v);
  if ($("btnStyleSel")) { $("btnStyleSel").value = v; $("btnStyleSel").onchange = () => { const x = $("btnStyleSel").value; apply(x); try { localStorage.setItem("andysdr_btnstyle", x); } catch (e) { /* private */ } }; }
})();
/* ----- theme ----- */
function setTheme(t, save = true) {
  if (!THEME_TEXT[t]) { t = THEME_GONE[t] || "andysdr"; if (save === false) save = true; }   // a retired theme: move to its nearest and remember that
  document.body.dataset.theme = t;
  $("themeSel").value = t;
  $("modelTag").textContent = THEME_TEXT[t][0];
  $("modelSub").textContent = THEME_TEXT[t][1];
  makePalette();
  if (save) { localStorage.setItem("andysdr_theme", t); send({ cmd: "settings", values: { theme: t }, quiet: true }); }
}
$("themeSel").onchange = () => setTheme($("themeSel").value);
/* ----- screen layout (AndySDR 2): Wide = one side panel + big waterfall, Classic = as before ----- */
function setLayout2(v, save = true) {
  if (v !== "classic") v = "wide";
  document.body.classList.toggle("lay-wide", v === "wide");
  $("lay2Sel").value = v;
  if (save) { try { localStorage.setItem("andysdr_layout2", v); } catch (e) { /* private window */ } }
  setTimeout(() => { sizeCanvases(); window.dispatchEvent(new Event("resize")); }, 50);
}
$("lay2Sel").onchange = () => setLayout2($("lay2Sel").value);
try { setLayout2(localStorage.getItem("andysdr_layout2") || "wide", false); } catch (e) { setLayout2("wide", false); }
// 1.36.0: show the new look once after the update; the old styles stay in Settings > Display > Style
try { if (!localStorage.getItem("andysdr_gui136")) { localStorage.setItem("andysdr_gui136", "1"); localStorage.setItem("andysdr_theme", "andysdr"); } } catch (e) { /* private window */ }
setTheme(localStorage.getItem("andysdr_theme") || "andysdr", false);

/* ----- toasts ----- */
function toast(text, level = "info") {
  const t = document.createElement("div"); t.className = "toast " + level; t.textContent = text;
  $("toasts").appendChild(t); setTimeout(() => t.remove(), level === "error" ? 9000 : 4500);
}

/* ======================================================= quick buttons, status strip, LEDs */
const Q_BANDS = [
  // label, tune Hz, mode, step, range MHz [lo, hi], tooltip
  ["AIR", 121500000, "AM", 8330, [118, 137], "UK airband (118–137 MHz, AM). Jumps to 121.500 MHz, the emergency channel."],
  ["MARINE", 156800000, "NFM", 25000, [156, 162.025], "Marine VHF. Jumps to channel 16 (156.800 MHz), the calling and distress channel."],
  ["PMR", 446006250, "NFM", 6250, [446, 446.2], "PMR446 licence-free handhelds. Jumps to channel 1 (446.00625 MHz)."],
  ["2M", 145500000, "NFM", 12500, [144, 146], "2 m amateur band. Jumps to the 145.500 MHz FM calling channel."],
  ["70CM", 433500000, "NFM", 12500, [430, 440], "70 cm amateur band. Jumps to 433.500 MHz."],
  ["CB", 27601250, "NFM", 10000, [27.6, 27.992], "UK CB (27/81 set, 40 channels). Jumps to channel 1 (27.60125 MHz)."],
  ["FM BC", 100000000, "WFM", 100000, [87.5, 108], "FM broadcast radio. Jumps to 100.0 MHz in wide FM."],
  ["ACARS", 131725000, "AM", 25000, [131.4, 131.95], "Aircraft text messages (ACARS, AM). Jumps to 131.725 MHz; the other UK channels are 131.525 and 131.825. Press the ACARS decoder key."],
  ["VDL2", 136975000, "DIG25", 25000, [136.7, 137], "Digital aircraft data link (VDL2, 25 kHz wide). Jumps to 136.975 MHz, the busiest UK channel; others are 136.725 to 136.925 MHz. Press the VDL2 decoder key."],
  ["SONDE", 403000000, "NFM", 12500, [400.15, 406], "Weather balloons (radiosondes, 400.15–406 MHz). Use SRCH or step ▲ to find one, then press the SONDE decoder key."],
  ["PAGER", 153000000, "DIG", 12500, [153, 154], "UK pager band (153.0–153.5 MHz busiest). Jumps to the bottom of it – then use SRCH or ▲ to find the active channel."],
  ["L-BAND", 1546100000, "DIG25", 25000, [1525, 1559], "Inmarsat L-band downlink (1525–1559 MHz). Jumps to 1546.100 MHz, an AERO channel reported on Alphasat. Needs an L-band patch antenna with an LNA – press the AERO decoder key."],
  ["SATS", 137900000, "DIG25", 25000, [137, 138], "Weather satellites (Meteor-M LRPT on 137.9 MHz). Start the LRPT decoder when a satellite is overhead."],
];
// digital voice bands: label, lo MHz, hi MHz, mode, step Hz, decoder, sub, note
const Q_DIGI = [
  ["DMR – 70 cm amateur", 430, 440, "DIG", 12500, "dsd", "dmr", "UK amateur DMR repeaters and simplex sit in the 70 cm band (430–440 MHz). Use SEARCH BAND to find active slots."],
  ["DMR – PMR446 (Tier 1)", 446.1, 446.2, "DIG", 6250, "dsd", "dmr", "Licence-free digital PMR446 (446.1–446.2 MHz, 12.5 kHz, DMR Tier 1 handhelds)."],
  ["dPMR – PMR446", 446.1, 446.2, "DIG", 6250, "dsd", "dpmr", "Licence-free dPMR446 handhelds on 446.1–446.2 MHz."],
  ["P25 – 70 cm amateur", 430, 440, "DIG", 12500, "dsd", "p25p1", "Amateur P25 Phase 1 on 70 cm. The big public-safety P25 networks are in the USA, not the UK."],
  ["M17 – 70 cm amateur", 430, 440, "DIG", 12500, "dsd", "m17", "Open-source M17 digital voice, mostly on 70 cm (and 2 m) amateur frequencies."],
  ["M17 – 2 m amateur", 144, 146, "DIG", 12500, "dsd", "m17", "M17 on the 2 m amateur band (144–146 MHz)."],
  ["NXDN – 70 cm", 430, 440, "DIG", 6250, "dsd", "nxdn48", "NXDN 4800 (6.25 kHz) – a few amateur and business users on 70 cm."],
  ["TETRA – Airwave base (390–395)", 390, 395, "DIG25", 25000, "tetra", "", "UK emergency-services TETRA (Airwave) base-station transmit band, 390–395 MHz, 25 kHz channels. Control signalling only – voice is encrypted."],
  ["TETRA – Airwave terminals (380–385)", 380, 385, "DIG25", 25000, "tetra", "", "UK Airwave handset/vehicle transmit band, 380–385 MHz – only strong when a terminal is near you."],
  ["TETRAPOL (380–400)", 380, 400, "DIG", 12500, "tetrapol", "", "TETRAPOL control channels (12.5 kHz) – used in France and parts of Europe, not in the UK."],
];
const Q_DECS = [
  ["DMR", "dsd", "dmr"], ["P25", "dsd", "p25p1"], ["NXDN", "dsd", "nxdn48"], ["dPMR", "dsd", "dpmr"], ["M17", "dsd", "m17"],
  ["TETRA", "tetra", ""], ["TETRAPOL", "tetrapol", ""], ["PAGER", "pager", ""], ["APRS", "data", ""], ["WEFAX", "wefax", ""], ["SSTV", "sstv", ""],
  ["ACARS", "acars", ""], ["VDL2", "vdl2", ""], ["HFDL", "hfdl", ""], ["AERO", "aero", ""], ["SONDE", "sonde", ""], ["LRPT", "lrpt", ""], ["METOP", "metop", ""], ["ADS-B", "adsb", ""], ["FT8", "ft8", "ft8"], ["FT4", "ft8", "ft4"], ["MORSE", "morse", ""],
];
const Q_DEC_TIPS = { dmr: "DMR digital voice", p25p1: "P25 Phase 1 digital voice", nxdn48: "NXDN 4800 digital voice", dpmr: "dPMR digital voice",
  m17: "M17 digital voice", tetra: "TETRA network and call signalling (25 kHz, DIG25)", tetrapol: "TETRAPOL control-channel signalling (12.5 kHz, DIG) – used in France and parts of Europe, not the UK; no speech", pager: "POCSAG / FLEX pagers – messages appear in PAGER MESSAGES",
  aero: "Inmarsat AERO aircraft messages via satellite (1545 MHz, needs an L-band antenna with LNA) – listed in AIRCRAFT TEXT", acars: "ACARS aircraft text messages (AM, 131 MHz) – listed in AIRCRAFT TEXT", vdl2: "VDL2 digital aircraft data link (136 MHz) – ACARS inside it is listed in AIRCRAFT TEXT", hfdl: "HFDL long-range aircraft data link on shortwave (3–22 MHz, needs the HF loop) – listed in AIRCRAFT TEXT", sonde: "Radiosonde weather balloons (RS41, 400–406 MHz) – listed in SONDES",
  data: "APRS, DTMF, ZVEI, EAS", wefax: "Weather fax charts (USB mode)", sstv: "SSTV pictures", lrpt: "Meteor-M satellite pictures",
  adsb: "Aircraft tracking on 1090 MHz – opens the ADS-B tab data", goes: "GOES-East/West HRIT images on 1694.1 MHz (needs a dish and LNA)", metop: "Metop-B/C AHRPT images on 1701.3 MHz (needs a dish, an LNA and the 6 or 10 MS/s sample rate)",
  ft8: "FT8 weak-signal digital (USB, 15 s slots) – messages appear in the FT8 tab", ft4: "FT4 (USB, 7.5 s slots)", morse: "Morse code (CW) decoder – opens a box with a ticker tape and the most popular Morse frequencies" };
let sqPrev = -60;

function buildQuick() {
  $("qMode").innerHTML = MODES.map((m) => `<button class="key q" data-m="${m}" title="Switch to ${m}">${m}</button>`).join("");
  // the band buttons, under two small headings so the long row reads as two short ones
  const BAND_EVERYDAY = ["AIR", "MARINE", "PMR", "2M", "70CM", "CB", "FM BC"];
  const bandBtn = (b, i) => `<button class="key q" data-b="${i}" title="${b[5]}">${b[0]}</button>`;
  const bandList = Q_BANDS.map((b, i) => [b, i]);
  $("qBand").innerHTML = `<span class="q-sub">EVERYDAY</span>` + bandList.filter(([b]) => BAND_EVERYDAY.includes(b[0])).map(([b, i]) => bandBtn(b, i)).join("") +
    `<span class="q-sub">DATA &amp; SATELLITES</span>` + bandList.filter(([b]) => !BAND_EVERYDAY.includes(b[0])).map(([b, i]) => bandBtn(b, i)).join("");
  $("qDigi").innerHTML = `<option value="">Choose a band…</option>` + Q_DIGI.map((d, i) => `<option value="${i}">${d[0]}</option>`).join("");
  $("qDigi").addEventListener("change", (e) => {
    const d = Q_DIGI[+e.target.value]; $("qDigiInfo").textContent = d ? d[7] : ""; if (!d) return;
    send({ cmd: "tune", freq: Math.round(d[1] * 1e6), mode: d[3] }); send({ cmd: "stepsize", hz: d[4] });
    send({ cmd: "decoder", id: d[5], sub: d[6] || "auto" });
  });
  $("qDigiSrch").addEventListener("click", () => {
    const d = Q_DIGI[+$("qDigi").value]; if (!d) { toast("Pick a digital voice band first", "info"); return; }
    send({ cmd: "decoder", id: d[5], sub: d[6] || "auto" });
    send({ cmd: "search", start: Math.round(d[1] * 1e6), stop: Math.round(d[2] * 1e6), step: d[4], mode: d[3] });
  });
  // the decoders under three small headings: voice, data & messages, pictures
  const decBtn = (n) => { const i = Q_DECS.findIndex((d) => d[0] === n); if (i < 0) return ""; const d = Q_DECS[i]; return `<button class="key q" data-d="${i}" title="${Q_DEC_TIPS[d[2] || d[1]]}">${d[0]}</button>`; };
  const DEC_GROUPS = [["VOICE", ["DMR", "P25", "NXDN", "dPMR", "M17", "TETRA", "TETRAPOL"]],
    ["DATA &amp; MESSAGES", ["PAGER", "APRS", "ACARS", "VDL2", "HFDL", "AERO", "ADS-B", "SONDE", "FT8", "FT4", "MORSE"]],
    ["PICTURES", ["WEFAX", "SSTV", "LRPT", "METOP"]]];
  const decSeen = DEC_GROUPS.flatMap((g) => g[1]), decExtra = Q_DECS.map((d) => d[0]).filter((n) => !decSeen.includes(n));   // anything added to Q_DECS later still shows up
  $("qDec").innerHTML = `<button class="key q" data-d="autoid" title="Automatic signal identification (Auto ID): AndySDR picks the mode and decoder for you">AUTO</button>` +
    DEC_GROUPS.map((g, k) => `<span class="q-sub">${g[0]}</span>` + g[1].map(decBtn).join("") + (k === DEC_GROUPS.length - 1 ? decExtra.map(decBtn).join("") : "")).join("") +
    `<span class="q-sub"></span><button class="key q danger k-rec" data-d="off" title="Stop the running decoder">OFF</button>`;
  $("qLock").innerHTML = [
    "SKIP|next|Leave this channel / frequency and carry on scanning straight away (nothing is locked out – it is visited again next time round). Same as the SKIP key or N on the keyboard.",
    "SKIP 10 MIN|t10|Ignore the channel you are stopped on (or the current one) for 10 minutes, then scan it again. Works while scanning and searching.",
    "LOCK OUT|perm|Permanent lockout (same as the L/O key): a memory channel stays locked out until you untick L/O in the MEMORY tab; a searched frequency is ignored until UNSKIP.",
    "UNSKIP|clr|Stop ignoring everything you skipped or locked out while searching."]
    .map((x) => { const [l, k, t] = x.split("|"); return `<button class="key q ${k === "next" ? "" : "k-lock"}" data-l="${k}" title="${t}">${l}</button>`; }).join("");
  $("qTog").innerHTML = ["@SOUND", "AGC|agc|Automatic gain control on/off (turns RF GAIN to automatic)", "MUTE|mute|Silence the sound on this screen without changing the volume knob",
    "MONITOR|mon|Hold the squelch open to listen to the hiss/background – press again to go back to your squelch setting",
    "@TUNING", "STEP −|stepdn|Smaller tuning step", "STEP +|stepup|Larger tuning step",
    "🔓 LOCK|flock|Lock the frequency so it cannot be moved by accident (scroll, click, keypad). Tap again to unlock."]
    .map((x) => { if (x[0] === "@") return `<span class="q-sub">${x.slice(1)}</span>`; const [l, k, t] = x.split("|"); return `<button class="key q" data-t="${k}" title="${t}">${l}</button>`; }).join("");
  // a button whose longest word is wider than its cell takes two cells, so no label is cut off (12 Dec)
  const fitQuickKeys = () => document.querySelectorAll("#quick .q-row > .key.q, #decBtns > .key.q").forEach((k) => {
    if (!k.offsetParent) return;
    k.classList.remove("span2");
    if (k.scrollWidth > k.clientWidth + 1) k.classList.add("span2");
  });
  try { new ResizeObserver(() => requestAnimationFrame(fitQuickKeys)).observe($("quick")); } catch (e) { /* old browser */ }
  window.fitQuickKeys = fitQuickKeys;
  $("quick").addEventListener("click", (e) => {
    const b = e.target.closest("button"); if (!b || explainOn) return;
    if (b.dataset.m) send({ cmd: "mode", mode: b.dataset.m });
    else if (b.dataset.b !== undefined) { const q = Q_BANDS[+b.dataset.b]; send({ cmd: "tune", freq: q[1], mode: q[2] }); send({ cmd: "stepsize", hz: q[3] }); }
    else if (b.dataset.d === "autoid") send({ cmd: "auto_identify", on: !(S.auto_identify !== false) });
    else if (b.dataset.d === "off") send({ cmd: "decoder", id: "" });
    else if (b.dataset.d !== undefined) {
      const d = Q_DECS[+b.dataset.d];
      if (d[1] === "morse") { morseOpen(true); return; }
      send({ cmd: "decoder", id: d[1], sub: d[2] || "auto" });
    }
    else if (b.dataset.l) {
      const k = b.dataset.l;
      if (k === "next") send({ cmd: "skip" });
      else if (k === "perm") send({ cmd: "lockout" });
      else if (k === "clr") send({ cmd: "lockout_clear" });
      else send({ cmd: "lockout_temp", minutes: +k.slice(1) });
    }
    else if (b.dataset.f === "replay") doReplay();
    else if (b.dataset.f) showTab(b.dataset.f === "images" ? "img" : "rec");
    else if (b.dataset.t === "flock") setFreqLock(!freqLocked);
    else if (b.dataset.t === "agc") send({ cmd: "agc", on: !S.agc });
    else if (b.dataset.t === "mute") toggleSound();
    else if (b.dataset.t === "mon") monToggle();
    else if (b.dataset.t === "stepdn" || b.dataset.t === "stepup") {
      const i = STEPS.indexOf(S.step), j = Math.max(0, Math.min(STEPS.length - 1, (i < 0 ? STEPS.findIndex((x) => x >= S.step) : i) + (b.dataset.t === "stepup" ? 1 : -1)));
      send({ cmd: "stepsize", hz: STEPS[j] });
    }
  });
}
/* ----- "AndySDR" style: drop-down lists instead of rows of buttons (the buttons stay for the other styles) ----- */
function buildDrops() {
  $("adMode").innerHTML = MODES.map((m) => `<option value="${m}">${m}</option>`).join("");
  $("adMode").onchange = () => { const b = $("qMode").querySelector(`button[data-m="${$("adMode").value}"]`); if (b) b.click(); };
  const opts = (sel) => [...$("qBand").querySelectorAll(sel)].map((b) => `<option value="${b.dataset.b}">${b.textContent}</option>`).join("");
  const EV = ["AIR", "MARINE", "PMR", "2M", "70CM", "CB", "FM BC"];
  const all = [...$("qBand").querySelectorAll("button[data-b]")];
  $("adBand").innerHTML = `<option value="">Choose a band…</option><optgroup label="Everyday">` +
    all.filter((b) => EV.includes(b.textContent)).map((b) => `<option value="${b.dataset.b}">${esc(b.textContent + (b.title ? " – " + b.title.split(".")[0] : ""))}</option>`).join("") +
    `</optgroup><optgroup label="Data &amp; satellites">` +
    all.filter((b) => !EV.includes(b.textContent)).map((b) => `<option value="${b.dataset.b}">${esc(b.textContent + (b.title ? " – " + b.title.split(".")[0] : ""))}</option>`).join("") + "</optgroup>";
  $("adBand").onchange = () => { const b = $("qBand").querySelector(`button[data-b="${$("adBand").value}"]`); if (b) b.click(); };
  $("adMem").onchange = () => { const v = $("adMem").value; if (!v) return; const [bk, ch] = v.split(":").map(Number); send({ cmd: "recall", bank: bk, ch }); };
}
function renderMemDrop() {
  if (!MEM || !$("adMem")) return;
  let h = '<option value="">Choose a channel…</option>';
  for (let b = 0; b < 10; b++) {
    const bk = MEM.banks[b], keys = Object.keys(bk.channels).sort((x, y) => x - y);
    if (!keys.length) continue;
    h += `<optgroup label="${b} – ${esc(bk.name)}">` + keys.map((k) => { const c = bk.channels[k];
      return `<option value="${b}:${k}">${esc(c.name || fmtMHz(c.freq, 4))} · ${fmtMHz(c.freq, 4)}</option>`; }).join("") + "</optgroup>";
  }
  $("adMem").innerHTML = h;
  const ch = S && S.channel; $("adMem").value = ch && ch.bank != null ? `${ch.bank}:${ch.ch}` : "";
}
function renderQuick() {
  renderQuiet();
  if (!$("qMode").firstChild) return;
  if (!$("adMode").options.length) buildDrops();
  $("adMode").value = vfoMode();                             // follow the receiver being viewed, not always the RSP2
  { const f0 = (vfoFreq() || 0) / 1e6, hit = [...$("qBand").querySelectorAll("button[data-b]")].find((b) => { const r = Q_BANDS[+b.dataset.b][4]; return f0 >= r[0] && f0 <= r[1]; });
    $("adBand").value = hit ? hit.dataset.b : ""; }
  const f = (vfoFreq() || 0) / 1e6;
  $("qMode").querySelectorAll("button").forEach((b) => b.classList.toggle("on", b.dataset.m === vfoMode()));
  $("qBand").querySelectorAll("button").forEach((b) => { const r = Q_BANDS[+b.dataset.b][4]; b.classList.toggle("on", f >= r[0] && f <= r[1]); });
  // the decoder of the receiver that runs it: the buttons followed the RSP2 only, so with decoding on the discone DMR never
  // lit and OFF always did - no way to see what was selected (13 Dec)
  const decOf = (id) => { if (id === "lband") return [S.decoder || "", S.decoder_sub || ""];
    const r = (window.RXS || []).find((x) => x.id === id) || {}; const x = id === "discone" && window.RX3S ? RX3S : {};
    return [r.decoder || x.decoder || "", x.decoder_sub || r.decoder_sub || ""]; };
  const vid = window.RXID || "lband", vdec = decOf(vid), ddec = decOf("discone");
  const runs = (id, sub) => { const [a, s] = (vid === "lband" && S.hf_only && DEC_DISCONE_WHEN_HF.includes(id) && !S.decoder) ? ddec : vdec;
    return a === id && (id !== "dsd" || !sub || s === sub); };
  $("qDec").querySelectorAll("button").forEach((b) => {
    const d = b.dataset.d;
    if (d === "autoid") b.classList.toggle("on", S.auto_identify !== false);
    else if (d === "off") b.classList.toggle("on", !vdec[0] && !(vid === "lband" && S.hf_only && ddec[0]));
    else { const q = Q_DECS[+d]; b.classList.toggle("on", runs(q[1], q[2]));
      const info = decoders.find((x) => x.id === q[1]); b.classList.toggle("na", !!info && !info.ready); }
  });
  const lo = S.lockouts || { count: 0, list: [] };
  $("qLock").querySelectorAll("button").forEach((b) => {
    if (b.dataset.l === "clr") { b.textContent = lo.count ? `UNSKIP (${lo.count})` : "UNSKIP"; b.title = lo.count ? "Ignored now – click to scan them again:\n" + lo.list.join("\n") : "Nothing is being skipped"; b.classList.toggle("on", lo.count > 0); }
    else if (b.dataset.l.startsWith("t")) b.classList.toggle("on", !!lo.current);
  });
  $("qTog").querySelectorAll("button").forEach((b) => {
    const t = b.dataset.t;
    if (t === "agc") b.classList.toggle("on", !!S.agc);
    else if (t === "mute") b.classList.toggle("on", !player.live());
    else if (t === "mon") b.classList.toggle("on", viewSquelch() <= -119);
    else if (t === "flock") { b.classList.toggle("on", freqLocked); b.textContent = freqLocked ? "🔒 LOCKED" : "🔓 LOCK"; }
  });
}
/* ======================================================= bandwidth selector */
const fmtBw = (hz) => hz >= 1000 ? (hz / 1000).toFixed(hz % 1000 ? 1 : 0).replace(/\.0$/, "") + " kHz" : hz + " Hz";
// What each decoder / identified signal needs: [mode-independent width in Hz, why]
const BW_DECODER = { dsd: [12500, "digital voice channel"], tetra: [25000, "TETRA 25 kHz carrier"], tetrapol: [12500, "TETRAPOL 12.5 kHz channel"], pager: [12500, "pager channel"], data: [12500, "data channel"],
  sstv: null, wefax: [2400, "weather-fax audio"], lrpt: [25000, "Meteor LRPT"], ft8: [2700, "FT8/FT4 audio"], wspr: [2700, "WSPR audio"], rtty: [2700, "RTTY audio"] };
const BW_SIGNAL = [[/M17/, 9000], [/TETRAPOL/, 12500], [/TETRA/, 25000], [/DMR|P25|NXDN|dPMR|Digital|Pager|APRS|DTMF/, 12500]];
function nearestBw(mode, want, atLeast) {
  const list = (BWS[mode] || []).map((x) => x[0]);
  if (!list.length) return 0;
  if (atLeast) { const ok = list.filter((h) => h >= want); if (ok.length) return ok[0]; }
  return list.reduce((a, b) => Math.abs(b - want) < Math.abs(a - want) ? b : a);
}
function suggestBw() {
  const mode = S.mode, list = BWS[mode] || [];
  if (!list.length) return null;
  const def = (list.find((x) => /default/.test(x[1])) || list[0])[0];
  if (mode === "WFM") return { hz: list[0][0], why: "broadcast FM is always 200 kHz" };
  // 1. a decoder that is running knows what it needs
  const d = S.decoder === "dsd" && /m17/i.test(S.decoder_sub || "") ? [9000, "M17 voice"] : BW_DECODER[S.decoder];
  if (S.decoder && d) {
    if (["USB", "LSB"].includes(mode) || mode === "CW") return { hz: nearestBw(mode, d[0]), why: "for " + d[1] };
    return { hz: nearestBw(mode, d[0]), why: "for the " + d[1] };
  }
  // analogue FM voice never needs less than the mode's normal width (the band plan's 6.25 kHz is only a grid)
  const fm = (hz) => ["NFM", "FM"].includes(mode) ? Math.max(hz, def) : hz;
  // broadcast stations and CW have a well-known width of their own
  const bb = S.freq ? bandsAt(S.freq).filter((x) => !x.point)[0] : null;
  if (mode === "AM" && bb && bb.cat === "broadcast") {
    const lw = S.freq < 1.7e6;
    return { hz: nearestBw(mode, lw ? 6000 : 8000), why: lw ? "long/medium-wave station (9 kHz channel spacing)" : "shortwave broadcast station" };
  }
  if (mode === "CW") return { hz: nearestBw(mode, 500), why: "standard Morse filter" };
  // 2. what Auto ID measured / recognised
  const sg = S.signal;
  if (sg && sg.stable !== false) {
    const hit = BW_SIGNAL.find(([re]) => re.test(sg.kind || sg.label || ""));
    if (hit && !["USB", "LSB", "CW"].includes(mode)) return { hz: nearestBw(mode, hit[1]), why: "identified: " + (sg.label || sg.kind) };
    if (sg.bw && sg.bw > 1 && !["USB", "LSB", "CW"].includes(mode)) {
      const hz = fm(nearestBw(mode, sg.bw * 1000 * 1.15, true));
      return { hz, why: hz === def ? "normal width for " + mode + " (signal measures " + sg.bw + " kHz)" : `measured ${sg.bw} kHz signal` };
    }
  }
  // 3. the band plan: channel spacing of the band you are tuned to
  const b = S.freq ? bandsAt(S.freq).filter((x) => !x.point)[0] : null;
  const step = b && b.step;
  if (b && step >= 6250 && step <= 25000 && !["USB", "LSB", "CW"].includes(mode)) {
    const ideal = step <= 12500 ? step : step * (mode === "AM" ? 0.6 : 0.68);
    const hz = fm(nearestBw(mode, ideal));
    return { hz, why: `${b.name}: ${fmtBw(step)} channel spacing` };
  }
  if (["USB", "LSB"].includes(mode)) return { hz: 2700, why: "standard SSB voice" };
  return { hz: def, why: "normal width for " + mode };
}
// saved DMR hotspot: one button to tune it and start the DMR decoder
function renderHotspot() {
  const h = S.hotspot; if (!h || !$("hotGo")) return;
  $("hotGo").textContent = h.name.toUpperCase();
  if ($("hotMode") && document.activeElement !== $("hotMode")) $("hotMode").value = h.mode || "all";
  const mhz = (h.freq / 1e6).toFixed(4);
  let t = `${mhz} MHz · colour code ${h.cc} · timeslot ${h.ts}` + (h.tg ? ` · TG ${h.tg}` : "");
  if (h.freq >= 435e6 && h.freq <= 438e6) t += " – note: 435–438 MHz is the amateur-satellite segment in the UK band plan, check where your hotspot is allowed to work";
  $("hotInfo").textContent = t;
  if ($("hotForm").hidden) {
    $("hotName").value = h.name; $("hotFreq").value = mhz; $("hotCc").value = h.cc; $("hotTs").value = String(h.ts); $("hotTg").value = h.tg;
  }
}
/* Listening to your own hotspot (BlueDV dongle, Pi-Star...): it sits a few feet away, so it needs low gain, an open
   squelch and Auto ID off, or the start of each call is lost.  These are applied whenever the radio is on the hotspot
   frequency, remembered (gain and squelch) if you change them there, and Auto ID is put back when you tune away. */
const HOT_DEF = { sq: -110 };
let hotOn = false;
function hotStore() { try { return JSON.parse(localStorage.getItem("andysdr_hotspot_rx") || "{}"); } catch (e) { return {}; } }
function hotspotSettings(force) {
  const h = S.hotspot; if (!h || !S.freq) return;
  const on = Math.abs(S.freq - h.freq) < 3000;
  if (on && (!hotOn || force)) {
    hotOn = true;
    const st = hotStore();
    // first time: keep the gain you have and only open the squelch; after that, what you last used here
    // the RF gain for the hotspot is now set by AndySDR itself (kept with the hotspot, 1 dB to start)
    const sq = st.sq != null ? st.sq : Math.min(knobs.sq.value, HOT_DEF.sq);
    if (sq !== knobs.sq.value) knobs.sq.set(sq, true);
    if (S.auto_identify !== false) { try { localStorage.setItem("andysdr_hotspot_autoid", "1"); } catch (e) { /* */ } send({ cmd: "auto_identify", on: false }); }
  }
  if (on && !hotspotSettings.started && (S.hotspot && S.hotspot.mode) !== "off" && !(S.decoder === "dsd" && [hotSub(), "bm"].includes(S.decoder_sub || "dmr"))) {
    hotspotSettings.started = true;              // arrived on the hotspot without its decoder (e.g. after a restart): start it once
    if (S.mode !== "DIG") send({ cmd: "tune", freq: h.freq, mode: "DIG" });
    send({ cmd: "decoder", id: "dsd", sub: hotSub() });
  }
  if (!on) hotspotSettings.started = false;
  if (!on && hotOn) {
    hotOn = false;
    let back = false; try { back = localStorage.getItem("andysdr_hotspot_autoid") === "1"; localStorage.removeItem("andysdr_hotspot_autoid"); } catch (e) { /* */ }
    if (back) send({ cmd: "auto_identify", on: true });
  }
}
// the decoder for the modes picked beside the HOTSPOT button: ALL = DMR + Fusion (YSF) + D-Star together
function hotSub() {
  const m = (S.hotspot && S.hotspot.mode) || "all";
  return m === "all" ? "hotspot" : m === "freedmr" ? "bm" : m === "off" ? "dmr" : m;
}
function hotRemember() {          // you changed gain or squelch while on the hotspot: use that next time
  if (!hotOn) return;
  try { localStorage.setItem("andysdr_hotspot_rx", JSON.stringify({ gain: knobs.gain.value, sq: knobs.sq.value })); } catch (e) { /* */ }
}
function hotspotInit() {
  $("hotGo").addEventListener("click", () => {
    const h = S.hotspot; if (!h) return;
    send({ cmd: "tune", freq: h.freq, mode: "DIG" }); send({ cmd: "stepsize", hz: 12500 });
    if (!(S.decoder === "dsd" && S.decoder_sub === hotSub())) send({ cmd: "decoder", id: "dsd", sub: hotSub() });
    hotspotSettings(true);
  });
  $("hotMode").addEventListener("change", () => {
    const mode = $("hotMode").value;
    const netChanged = (mode === "freedmr") !== ((S.hotspot && S.hotspot.mode) === "freedmr");
    S.hotspot = Object.assign({}, S.hotspot, { mode });
    send({ cmd: "hotspot_net", mode });          // switches BlueDV / AndySDR over and starts the right decoder
    if (netChanged) {                            // the talkgroup lists are per network
      TGP.prof = null; TGP.all = null;
      setTimeout(() => { send({ cmd: "bm_tg", action: "list" }); if (!$("tgModal").hidden) send({ cmd: "bm_tg", action: "all" }); }, 600);
    }
    toast({ all: "BlueDV – all modes over the air", dmr: "BrandMeister DMR through BlueDV", ysf: "Fusion through BlueDV",
            dstar: "D-Star through BlueDV", freedmr: "FreeDMR – closing BlueDV, AndySDR runs the dongle",
            off: "Hotspot off – closing BlueDV so the dongle stops transmitting" }[mode], "info");
  });
  $("hotEdit").addEventListener("click", () => { $("hotForm").hidden = !$("hotForm").hidden; renderHotspot(); });
  $("hotSave").addEventListener("click", () => {
    const f = parseFloat(String($("hotFreq").value).replace(",", "."));
    if (!(f >= 30 && f <= 2000)) { toast("Enter the hotspot frequency in MHz, e.g. 438.800", "error"); return; }
    send({ cmd: "hotspot_save", name: $("hotName").value.trim(), freq: Math.round(f * 1e6), cc: +$("hotCc").value || 0, ts: +$("hotTs").value, tg: $("hotTg").value.trim() });
    $("hotForm").hidden = true; toast("Hotspot saved", "info");
  });
}
// notch filters (manual pitch + auto-notch)
let notchDrag = false;
function renderNotch() {
  const n = S.notch; if (!n || !$("notchMan")) return;
  $("notchMan").classList.toggle("on", !!n.on);
  $("notchAuto").classList.toggle("on", !!n.auto);
  if (!notchDrag) { $("notchHz").value = n.hz; }
  $("notchHzTxt").textContent = Math.round(n.hz) + " Hz";
  $("notchQ").value = String(n.q >= 30 ? 40 : n.q <= 12 ? 8 : 20);
  const bits = [];
  if (n.on) bits.push("cutting " + Math.round(n.hz) + " Hz");
  if (n.auto) bits.push(n.found && n.found.length ? "auto-notch removing " + n.found.join(", ") + " Hz" : "auto-notch listening for whistles");
  $("notchInfo").textContent = bits.join(" · ");
}
function notchInit() {
  $("notchMan").addEventListener("click", () => send({ cmd: "notch", on: !(S.notch && S.notch.on) }));
  $("notchAuto").addEventListener("click", () => send({ cmd: "notch", auto: !(S.notch && S.notch.auto) }));
  $("notchQ").addEventListener("change", (e) => send({ cmd: "notch", q: parseFloat(e.target.value) }));
  let last = 0;
  $("notchHz").addEventListener("input", (e) => {
    notchDrag = true; $("notchHzTxt").textContent = e.target.value + " Hz";
    if (Date.now() - last > 80) { last = Date.now(); send({ cmd: "notch", hz: parseFloat(e.target.value), on: true }); }
  });
  $("notchHz").addEventListener("change", (e) => { notchDrag = false; send({ cmd: "notch", hz: parseFloat(e.target.value), on: true }); });
}
let bwLastAuto = { hz: 0, t: 0 };
function renderBw() {
  const sel = $("bwSel"); if (!sel) return;
  const l4 = (window.RXID || "lband") === "stdc" && window.RX4S;    // the L-band receiver's own channel filter (19 Dec)
  const dis = ((window.RXID || "lband") === "discone" && window.RX3S) || l4;   // the discone's / L-band receiver's own filter when you view it
  const dm = dis && !l4 ? String(RX3S.m_mode || "NFM").toUpperCase() : "";
  const mode = l4 ? "STDC" : dis ? (dm === "FM" ? "NFM" : dm) : S.mode, list = l4 ? STDC_BWS : (BWS[mode] || []);
  const sug = dis ? null : suggestBw();
  const cur = l4 ? (+RX4S.bw || 0) : dis ? (+RX3S.m_bw_set || 0) : (S.bw || 0);
  const auto = dis ? !cur : S.bw_auto !== false;
  const key = (dis ? "d|" : "") + mode + "|" + (sug ? sug.hz : 0) + "|" + cur + "|" + auto;
  if (sel.dataset.k !== key) {
    sel.dataset.k = key;
    let html = l4 ? `<option value="auto" ${auto ? "selected" : ""}>Default – no extra filter</option>`
      : dis ? `<option value="auto" ${auto ? "selected" : ""}>Default – ${((list.find((x) => /default/.test(x[1])) || [])[1]) || "this mode's normal width"}</option>`
      : `<option value="auto" ${auto ? "selected" : ""}>Auto – ${sug ? fmtBw(sug.hz) : "default"} (suggested)</option>`;
    html += list.map(([hz, lab]) => `<option value="${hz}" ${!auto && hz === cur ? "selected" : ""}>${sug && hz === sug.hz ? "★ " : ""}${lab}</option>`).join("");
    if (!auto && cur && !list.some(([hz]) => hz === cur)) html += `<option value="${cur}" selected>${fmtBw(cur)} – set by hand</option>`;
    sel.innerHTML = html;
    sel.disabled = mode === "WFM";
    const btn = $("bwSug");
    btn.disabled = !sug || mode === "WFM";
    btn.classList.toggle("suggest", !!sug && (auto ? false : cur !== sug.hz));
    btn.title = sug ? `Use the suggested ${fmtBw(sug.hz)} (${sug.why})` : "";
    $("bwWhy").textContent = l4 ? "STD-C needs about 3 kHz; too narrow loses the lock" : sug ? `★ ${fmtBw(sug.hz)} – ${sug.why}` : "";
  }
  // Auto: keep the radio on the suggestion (the first screen to notice sends it; the rest see the new state)
  if (!dis && auto && sug && sug.hz !== cur && !(bwLastAuto.hz === sug.hz && Date.now() - bwLastAuto.t < 1500)) {
    bwLastAuto = { hz: sug.hz, t: Date.now() };
    send({ cmd: "bandwidth", bw: sug.hz, auto: true });
  }
}
/* ----- customise: hide the buttons you never use (kept on the radio PC, so every screen matches) ----- */
let custRemote = () => {};   // set by customInit: takes the PC's list (hello message, or another screen changing it)
function customInit() {
  const KEY = "andysdr.hidden";
  const btnId = (b) => {
    const g = (b.closest("[data-help]") || {}).dataset ? b.closest("[data-help]").dataset.help : "";
    const a = b.closest("#qDec") ? b.textContent.trim() : (["m", "b", "d", "l", "t", "f", "k"].map((k) => b.dataset[k]).find(Boolean) || b.id || b.textContent.trim());
    return g + ":" + a;
  };
  let hidden, haveLocal = false;
  try { const v = localStorage.getItem(KEY); haveLocal = v !== null; hidden = v === null ? ["qdec:TETRAPOL"] : JSON.parse(v); } catch (e) { hidden = []; }   // first run: TETRAPOL is not used in the UK
  if (!Array.isArray(hidden)) hidden = [];
  const cache = () => { try { localStorage.setItem(KEY, JSON.stringify(hidden)); } catch (e) { /* ignore */ } };   // a copy in this browser, for the moment before the PC answers
  const save = () => { cache(); send({ cmd: "hidden_buttons", ids: hidden }); };
  custRemote = (list) => {
    if (Array.isArray(list)) { hidden = list.filter((x) => typeof x === "string"); cache(); apply(); }
    else if (haveLocal) send({ cmd: "hidden_buttons", ids: hidden });   // the PC has no list yet: the first screen that already had one lends it
  };
  const keys = () => document.querySelectorAll(".radio .key:not(.key-power)");
  function apply() {
    keys().forEach((b) => b.classList.toggle("u-hide", hidden.includes(btnId(b))));
    document.querySelectorAll("#quick .q-group").forEach((g) => {
      const any = [...g.querySelectorAll(".key:not(.u-hide)")].some((k) => !k.closest("[hidden]")) || [...g.querySelectorAll("select")].length;
      g.classList.toggle("u-hide", !any);
    });
    $("qRestore").textContent = `SHOW HIDDEN (${hidden.length})`;
    $("qRestore").hidden = !(document.body.classList.contains("customise") && hidden.length);
  }
  $("qCust").addEventListener("click", () => {
    const on = document.body.classList.toggle("customise");
    $("qCust").classList.toggle("on", on); $("qCust").textContent = on ? "✓ DONE" : "⚙ CUSTOMISE";
    if (on) toast("Click any button to hide it. Press DONE when finished.", "info");
    apply();
  });
  $("qRestore").addEventListener("click", () => { hidden = []; save(); apply(); });
  document.querySelector(".radio").addEventListener("click", (e) => {
    if (!document.body.classList.contains("customise")) return;
    const b = e.target.closest(".key:not(.key-power)"); if (!b || b.closest("#qJump")) return;
    e.preventDefault(); e.stopPropagation();
    const id = btnId(b); if (!hidden.includes(id)) hidden.push(id);
    save(); apply();
  }, true);
  new MutationObserver(() => apply()).observe($("quick"), { childList: true, subtree: true });
  apply();
}
function bwInit() {
  notchInit(); hotspotInit();
  const setPage = (pg) => {
    $("quick").dataset.page = pg;
    requestAnimationFrame(() => window.fitQuickKeys && window.fitQuickKeys());
    $("qJump").querySelectorAll("button").forEach((x) => x.classList.toggle("on", x.dataset.pg === pg));
    try { localStorage.setItem("andysdr.qpage", pg); } catch (e) { /* storage can be unavailable */ }
  };
  $("qJump").addEventListener("click", (e) => { const b = e.target.closest("button"); if (b && b.dataset.pg) setPage(b.dataset.pg); });
  customInit();
  let savedPg = "tune"; try { savedPg = localStorage.getItem("andysdr.qpage") || "tune"; } catch (e) { /* ignore */ }
  setPage(["tune", "digital", "tools"].includes(savedPg) ? savedPg : "tune");
  $("bwSel").addEventListener("change", (e) => {
    const v = e.target.value;
    if (v === "auto") { const sug = window.RXID === "stdc" ? null : suggestBw(); send({ cmd: "bandwidth", bw: sug ? sug.hz : 0, auto: true }); }
    else send({ cmd: "bandwidth", bw: parseInt(v, 10), auto: false });
  });
  $("bwSug").addEventListener("click", () => { const sug = suggestBw(); if (sug) send({ cmd: "bandwidth", bw: sug.hz, auto: false }); });
}

function renderTop() {
  const set = (id, v) => { const e = $(id); if (e.textContent !== v) e.textContent = v; };
  if (window.renderTopRx) renderTopRx();
  const other = (window.RXID || "lband") !== "lband";          // span / filter of the receiver you view (showed the RSP2's, 12 Dec)
  const vfs = other ? (spec && spec.fs) : S.fs;
  set("tSpan", vfs ? (vfs / 1e6).toFixed(2) + " MS/s" : "–");
  const dbw = (window.RXID === "discone" && window.RX3S && RX3S.manual && +RX3S.m_bw) ? fmtBw(+RX3S.m_bw) + " " : "";
  set("tBw", other ? (dbw + (vfoMode() || "–")) : (S.bw ? fmtBw(S.bw) + " " + S.mode : "–"));
  document.body.classList.toggle("rxv-other", other);
  const st = { scan: "SCANNING", search: "SEARCHING", hold: "HOLD", manual: "MANUAL" }[S.scan] || String(S.scan || "").toUpperCase();
  const vr = (window.RXID || "lband") !== "lband" ? rxView() : null, vd = viewDecoder();
  // HFDL hops between bands by itself, so say so here instead of MANUAL (Andy, 18 Dec: "why does it say manual? where is auto?")
  const hfdlOn = !vr && !S.job && S.decoder === "hfdl" && !["scan", "search", "hold"].includes(S.scan);
  const hfdlSub = parseInt(S.decoder_sub, 10);
  const hfdlTxt = hfdlOn ? (hfdlSub > 0 ? "HFDL \u00b7 " + (hfdlSub / 1000).toFixed(2) + " MHZ" : "HFDL \u00b7 AUTO HOP") : "";
  set("tState", vr ? String(vr.doing || (vr.running ? "running" : "idle")).slice(0, 22).toUpperCase() : S.job ? "JOB: " + (S.job.name || "").slice(0, 14).toUpperCase() : hfdlTxt || st);
  const autoOn = S.auto_identify !== false && ["lband", "discone"].includes(window.RXID || "lband");
  const dec = vd ? ((decoders.find((x) => x.id === vd) || {}).name || vd).replace(/\s*\(.*$/, "").slice(0, 18)
    : autoOn ? "AUTO · listening" : "OFF";              // 12 Dec: said OFF while Auto ID was on and waiting for a signal
  set("tDec", dec.toUpperCase());
  set("tLinks", String(S.listeners || 1));
  $("tState").parentElement.classList.toggle("hot", S.scan === "scan" || S.scan === "search" || S.scan === "hold" || hfdlOn);
  $("tDec").parentElement.classList.toggle("hot", !!vd);
  $("ledRx").classList.toggle("on", !!S.sq_open);
  $("ledScan").classList.toggle("on", S.scan === "scan" || S.scan === "search" || S.scan === "hold");
  $("ledScan").classList.toggle("blink", S.scan === "scan" || S.scan === "search");
  $("ledDec").classList.toggle("on", !!S.decoder);
  $("ledRec").classList.toggle("on", !!S.recording);
}
function topbarH() {
  const t = document.querySelector(".topbar");
  document.documentElement.style.setProperty("--topbar-h", (t && getComputedStyle(t).position === "sticky" ? Math.round(t.getBoundingClientRect().height) : 0) + "px");
}
window.addEventListener("resize", topbarH); setTimeout(topbarH, 300); setTimeout(topbarH, 2000);
function renderClock() {
  const d = new Date(), p = (n) => String(n).padStart(2, "0");
  $("tLocal").textContent = `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
  $("tUtc").textContent = `${p(d.getUTCHours())}:${p(d.getUTCMinutes())}:${p(d.getUTCSeconds())}`;
  renderPassChip();
}
/* next satellite pass (from the passes the scheduler already plans for the satellites ticked Record) */
function passCountdown(secs) {
  secs = Math.max(0, Math.round(secs));
  if (secs < 90) return secs + " s";
  if (secs < 3600) return Math.round(secs / 60) + " min";
  if (secs < 86400) return `${Math.floor(secs / 3600)} h ${String(Math.floor(secs % 3600 / 60)).padStart(2, "0")} min`;
  return null;
}
function passChipText(passes, now) {          // -> {text, title} or null when no pass is planned; now in seconds
  const p = (passes || []).filter((x) => !x.geo && x.los > now).sort((a, b) => a.aos - b.aos)[0];
  if (!p) return null;
  const hm = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  const dir = typeof azName === "function" ? azName(p.az) : "";
  let text;
  if (p.state === "recording" || (p.aos <= now && now < p.los)) text = `● ${p.name} · until ${hm(p.los)}`;
  else {
    const cd = passCountdown(p.aos - now);
    text = `${p.name} · ${cd ? "in " + cd : new Date(p.aos * 1000).toLocaleDateString([], { weekday: "short" }) + " " + hm(p.aos)} · ${p.max_el}°`;
  }
  const title = `Next satellite pass: ${p.name}, ${hm(p.aos)}–${hm(p.los)}, rises in the ${dir || "?"}, highest point ${p.max_el}° above the horizon` +
    `, ${(p.freq / 1e6).toFixed(3)} MHz${p.track ? " (Doppler corrected)" : ""}. Click for the scheduler.`;
  return { text, title, live: text.startsWith("●") };
}
function renderPassChip() {
  const chip = $("tPassChip");
  const r = SCH && SCH.sats ? passChipText(SCH.sats.passes, Date.now() / 1000) : null;
  chip.hidden = !r;
  if (!r) return;
  $("tPass").textContent = r.text;
  chip.title = r.title;
  chip.classList.toggle("live", r.live);
}
$("tPassChip").onclick = () => showTab("sch");
$("tPassChip").onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); showTab("sch"); } };
setInterval(() => { try { send({ cmd: "schedule" }); } catch (e) { /* not connected right now */ } }, 600000);
buildQuick(); bwInit(); renderClock(); setInterval(renderClock, 1000);

/* ======================================================= updates */
let UPD = { state: "idle", progress: 0 };
const updDismissed = () => sessionStorage.getItem("andysdr_upd_later");
const ANDROID_APP = /AndySDRRemote/.test(navigator.userAgent);   // the phone app is only a window onto the PC: updates are installed on the PC
function onUpdate(u, hello = false) {
  if (ANDROID_APP) {
    $("updCur").textContent = "v" + u.current;
    $("updLine").textContent = u.state === "available" || u.state === "ready" ? `– version ${u.latest} is available. Update it on the PC running AndySDR.` : "– updates are installed on the PC running AndySDR";
    $("updShow").hidden = true; $("updateModal").hidden = true;
    return;
  }
  const prev = UPD.state;
  UPD = Object.assign({}, u);
  $("updCur").textContent = "v" + u.current;
  const line = $("updLine");
  $("updShow").hidden = !["available", "downloading", "ready"].includes(u.state);
  switch (u.state) {
    case "checking": line.textContent = "– checking…"; break;
    case "uptodate": line.textContent = "– you are up to date"; break;
    case "available": line.textContent = `– version ${u.latest} is available` + (u.skipped ? " (skipped)" : ""); break;
    case "downloading": line.textContent = `– downloading ${u.latest}…`; break;
    case "ready": line.textContent = `– ${u.latest} downloaded, ` + (u.auto ? "installs by itself when the radio is free and you have not touched it for 5 minutes" : "ready to install"); break;
    case "installing": line.textContent = "– installing…"; break;
    case "error": line.textContent = "– " + u.error; break;
    default: line.textContent = "";
  }
  if (u.state === "uptodate" && u.manual && prev === "checking") toast("AndySDR is up to date (v" + u.current + ")");
  if (u.state === "error" && u.manual && prev === "checking") toast("Update check failed: " + u.error, "error");
  // Pop up for a new version unless it was skipped or "remind me later" was pressed in this session;
  // pressing Check always shows it. A freshly finished download always asks about installing.
  const later = updDismissed() === u.latest;
  let show = false;
  if (u.auto && !u.manual && ["available", "downloading", "ready"].includes(u.state)) show = false;          // it installs by itself: no box to answer
  else if (u.state === "available") show = (!u.skipped || u.manual) && (!later || u.manual);
  else if (u.state === "ready") show = prev === "downloading" || !later;
  else if (!$("updateModal").hidden) show = ["downloading", "installing", "error"].includes(u.state);
  if (show) renderUpdateModal();
  if (["uptodate", "idle", "checking"].includes(u.state)) $("updateModal").hidden = true;
}
function renderUpdateBar() {
  $("updBar").style.width = Math.round((UPD.progress || 0) * 100) + "%";
  if (UPD.state === "downloading") $("updMsg").textContent = `Downloading AndySDR ${UPD.latest}… ${Math.round((UPD.progress || 0) * 100)}%`;
}
function renderUpdateModal() {
  const u = UPD, go = $("updGo");
  $("updateModal").hidden = false;
  const mb = u.size ? ` (${(u.size / 1048576).toFixed(0)} MB)` : "";
  $("updNotes").textContent = u.notes || "";
  $("updErr").textContent = u.state === "error" ? u.error : "";
  $("updBarWrap").hidden = !["downloading", "ready"].includes(u.state);
  $("updBar").style.width = Math.round((u.progress || 0) * 100) + "%";
  $("updLater").hidden = $("updSkip").hidden = ["downloading", "installing"].includes(u.state);
  $("updSkip").hidden = $("updSkip").hidden || u.state === "ready";
  go.hidden = false; go.disabled = false;
  const remote = !isLocal;
  switch (u.state) {
    case "available":
      $("updTitle").textContent = "Update available";
      if (u.can_install) {
        $("updMsg").textContent = `AndySDR ${u.latest} is available – you have ${u.current}. Download${mb} and install it now?`;
        go.textContent = "Download & install"; go.onclick = () => send({ cmd: "update_download" });
      } else {
        $("updMsg").textContent = `AndySDR ${u.latest} is available – you have ${u.current}.` +
          (u.mode === "source" ? " This copy runs from source, so update it with git pull or download the new release." : " The download could not be found – open the release page.");
        go.textContent = "Open release page"; go.onclick = () => { window.open(u.url, "_blank", "noopener"); };
      }
      break;
    case "downloading":
      $("updTitle").textContent = "Downloading update"; renderUpdateBar(); go.hidden = true; break;
    case "ready":
      $("updTitle").textContent = "Ready to install";
      $("updMsg").textContent = `AndySDR ${u.latest} has been downloaded and checked. AndySDR will close, update itself and restart` +
        (remote ? " on the radio PC (this screen reconnects in a few seconds)" : "") + ". Install now?" + (u.auto ? " Otherwise it installs by itself when the radio is free and you have not touched it for 5 minutes." : "") +
        // the update task failed to start last time (watchdog): this install goes through the Windows permission prompt
        (u.task_failed ? " Last time Windows' update task did not start, so this time Windows asks for permission on the radio PC – click Yes there." : "");
      go.textContent = "Install & restart"; go.onclick = () => { go.disabled = true; send({ cmd: "update_install" }); setTimeout(() => { go.disabled = false; }, 8000); };
      $("updLater").textContent = "Not now"; break;
    case "installing":
      $("updTitle").textContent = "Updating…"; $("updMsg").textContent = "AndySDR is closing to install the update and will restart by itself.";
      $("updBarWrap").hidden = true; go.hidden = true; break;
    case "error":
      $("updTitle").textContent = "Update problem"; $("updMsg").textContent = "The update could not be completed.";
      go.textContent = "Try again"; go.onclick = () => send({ cmd: "update_check" }); break;
    default: break;
  }
  if (u.state !== "ready") $("updLater").textContent = "Remind me later";
}
$("updLater").onclick = () => { sessionStorage.setItem("andysdr_upd_later", UPD.latest || ""); $("updateModal").hidden = true; };
$("updClose").onclick = () => { sessionStorage.setItem("andysdr_upd_later", UPD.latest || ""); $("updateModal").hidden = true; };
$("updSkip").onclick = () => { send({ cmd: "update_skip" }); $("updateModal").hidden = true; toast(`Version ${UPD.latest} skipped. Check for updates now brings it back.`); };
$("updCheck").onclick = () => send({ cmd: "update_check" });
$("updShow").onclick = () => { renderUpdateModal(); };
function showAutostart(a, saved) {
  const box = $("startWin"), why = $("startWinWhy");
  if (!box) return;
  a = a || {};
  box.checked = a.on !== undefined ? !!a.on : !!saved;
  box.disabled = a.available === false;
  if (a.available === false && a.why) why.textContent = a.why;
  else why.textContent = "Keeps recording satellite passes after a restart \u2013 a pass is only recorded while AndySDR is running.";
}
// ---- finding the best RF gain for the band -------------------------------------------------------
function gcalBand() {
  const here = S.freq ? bandsAt(S.freq).filter((b) => !b.point) : [];
  return here.length ? here[here.length - 1].name : "";
}
function gcalWhere() {
  const b = gcalBand();
  $("gcalWhere").textContent = b ? `for ${b} on this receiver` : "for the frequency you are tuned to";
}
function gcalEvent(d) {
  const run = !!d.running;
  $("gcalRun").hidden = run; $("gcalStop").hidden = !run;
  $("gcalProgress").hidden = !run;
  if (run) {
    const pc = d.steps ? Math.round(100 * d.step / d.steps) : 0;
    $("gcalBarFill").style.width = pc + "%";
    $("gcalStep").textContent = `Trying ${d.gain != null ? d.gain.toFixed(1) : "?"} dB – step ${d.step} of ${d.steps}`;
    $("gcalResult").hidden = true;
    return;
  }
  if (!d.done) {
    if (d.why) {
      toast("Gain test " + d.why);
      $("gcalResult").hidden = false;          // a toast vanishes; if nobody was watching, this stays put
      $("gcalResult").innerHTML = `<div class="gcal-res gcal-bad"><b>Gain test did not finish</b>` +
        `<div class="small">${esc(d.why)}</div></div>`;
    }
    return;
  }
  $("gcalResult").hidden = false;
  $("gcalResult").innerHTML = `<div class="gcal-res"><b>${d.gain.toFixed(1)} dB</b>` +
    (d.band ? ` for <b>${esc(d.band)}</b>` : "") +
    // the ceiling gets a line of its own below, so take that sentence out of the reason rather than saying it twice
    `<div class="small">${esc(String(d.why || "").split(" Above about")[0])}</div>` +
    (d.squelch != null ? `<div class="small">Squelch moved with it, <b>${Number(d.squelch_was).toFixed(0)}</b> to <b>${Number(d.squelch).toFixed(0)} dB</b>, so the same signals still open it.</div>` : "") +
    (d.ceiling != null ? `<div class="small gcal-ceil">Do not go above <b>${Number(d.ceiling).toFixed(0)} dB</b> on this aerial – past there the front end is compressing, which costs you the strong signals and gains nothing.</div>` : "") +
    `<div class="small muted">Was ${Number(d.was).toFixed(1)} dB · ${d.headroom.toFixed(0)} dB of gain left in hand` +
    ` · <a href="#" id="gcalUndo">put it back</a></div></div>`;
  const u = $("gcalUndo");
  if (u) u.onclick = (e) => {
    e.preventDefault();
    send({ cmd: "gain_cal_use", gain: d.was, was: d.gain });
    toast("RF gain put back to " + Number(d.was).toFixed(0) + " dB");
  };
  send({ cmd: "gain_cal_list" });
}
/* ---------- trunking ----------
   DSD-FME reads the control channel and works out which frequency each call has gone to; it then asks a rigctl
   server to retune. AndySDR is that server, so a call grant moves the radio - and inside the slice the receiver is
   already capturing, that is just a change of which part is being listened to, with nothing lost and no delay. */
const TRUNK_HINTS = {
  channels: "One line per channel: the number the system uses, then the frequency. 451200000 and 451.2 both work. Most DMR Tier III, Capacity+ and Connect+ systems need this, because the control channel talks in channel numbers.",
  groups: "Optional. Talkgroup number, name, mode – so the log says who is talking rather than a number.",
};
let TRUNK = null;
function trunkRender(d) {
  TRUNK = d || null;
  const box = $("trunkState"); if (!box || !d) return;
  const r = d.rigctl || {};
  const on = !!r.on;
  const trunked = /_trunk$/.test(d.sub || "");
  const bits = [];
  bits.push(`<div><b>${on ? "Ready" : "Off"}</b> <span class="muted small">${on ? `listening on port ${r.port} for the decoder` : "starts when you choose a trunked sub-mode"}</span></div>`);
  if (r.error) bits.push(`<div class="warn small">${esc(r.error)}</div>`);
  if (on) {
    bits.push(`<div class="small">${r.clients ? "Decoder connected" : "Waiting for the decoder to connect"}` +
      ` · <b>${r.tunes || 0}</b> call${r.tunes === 1 ? "" : "s"} followed` +
      (r.last ? ` · last ${fmtMHz(r.last.freq, 4)} MHz, ${Math.round(r.last.ago)} s ago` : "") + `</div>`);
    if ((r.not_understood || []).length)
      bits.push(`<div class="warn small">The decoder asked for ${r.not_understood.map(esc).join(", ")}, which AndySDR does not answer yet – worth reporting.</div>`);
  }
  bits.push(`<div class="small muted">Channel map: <b>${d.channels || 0}</b> channel${d.channels === 1 ? "" : "s"}` +
    ` · talkgroup names: <b>${d.groups || 0}</b></div>`);
  if (trunked && !d.channels)
    bits.push(`<div class="warn small">No channel map yet. The control channel will still be decoded, but calls cannot be followed until the channel numbers it uses can be turned into frequencies.</div>`);
  box.innerHTML = bits.join("");
  const chip = $("trunkChip");
  if (chip) chip.textContent = on ? (r.tunes ? `· ${r.tunes} followed` : "· ready") : "";
}
function trunkList(d) {
  if (!d || $("trunkWhich").value !== d.which) return;
  $("trunkText").value = d.text || "";
  $("trunkHint").textContent = TRUNK_HINTS[d.which] || "";
}
function trunkAsk() {
  send({ cmd: "trunk_status" });
  send({ cmd: "trunk_list", which: $("trunkWhich").value });
}
function gcalSaved(list) {
  const el = $("gcalSaved");
  if (!el) return;
  if (!list || !list.length) { el.innerHTML = ""; return; }
  el.innerHTML = `<div class="gcal-list"><table><tr><th>Band</th><th>Gain</th><th>Measured</th><th></th></tr>` +
    list.slice(0, 12).map((v) => `<tr><td>${esc(v.band || (v.freq / 1e6).toFixed(3) + " MHz")}</td>` +
      `<td><b>${Number(v.gain).toFixed(1)} dB</b></td><td class="muted">${v.when ? fmtLocal(v.when) : ""}</td>` +
      `<td><button class="btn sm" data-g="${v.gain}">Use</button></td></tr>`).join("") + "</table></div>";
  el.querySelectorAll("button[data-g]").forEach((b) => (b.onclick = () => {
    send({ cmd: "gain_cal_use", gain: +b.dataset.g, was: S.gain });
    toast("RF gain set to " + Number(b.dataset.g).toFixed(0) + " dB");
  }));
}
$("gcalRun").onclick = () => { gcalWhere(); send({ cmd: "gain_cal", band: gcalBand() }); };
$("gcalStop").onclick = () => send({ cmd: "gain_cal", stop: true });

$("startWin").onchange = () => send({ cmd: "settings", values: { start_with_windows: $("startWin").checked } });
$("updAuto").onchange = () => send({ cmd: "settings", values: { update_check: $("updAuto").checked }, quiet: true });
$("fillWide").onchange = () => send({ cmd: "settings", values: { lrpt_fill_wide: $("fillWide").checked }, quiet: true });
$("tidyFill").onchange = () => send({ cmd: "settings", values: { tidy_min_fill: $("tidyFill").value }, quiet: true });
$("updInst").onchange = () => send({ cmd: "settings", values: { update_auto_install: $("updInst").checked }, quiet: true });
$("updDl").onchange = () => send({ cmd: "settings", values: { update_auto_download: $("updDl").checked }, quiet: true });
[["alPager", "alert_pager"], ["alEmerg", "alert_emergency"], ["alPri", "alert_priority"], ["alCap", "alert_capture"], ["alPass", "alert_pass"], ["alHealth", "alert_health"], ["alWatch", "alert_watch"]].forEach(([id, key]) =>
  ($(id).onchange = () => send({ cmd: "settings", values: { [key]: $(id).checked }, quiet: true })));
$("alTest").onclick = () => send({ cmd: "alert_test" });
$("bmSave").onclick = () => {
  const v = { bm_id: $("bmId").value, bm_callsign: $("bmCall").value, bm_host: $("bmHost").value, bm_port: $("bmPort").value,
              hotspot_modem_port: $("hsPort").value.trim().toUpperCase().replace(/^(\d+)$/, "COM$1") };
  if ($("hsPower").value) v.hotspot_rf_level = $("hsPower").value;
  v.freedmr_tgs = $("fdTgs").value;
  if ($("bmPass").value) v.bm_password = $("bmPass").value;
  send({ cmd: "settings", values: v }); $("bmPass").value = "";
  if (v.bm_password) $("bmPass").placeholder = "saved – type to change";
};
$("bmKeySave").onclick = () => {
  const v = { bm_device_id: $("bmDev").value };
  if ($("bmKey").value) v.bm_api_key = $("bmKey").value;
  send({ cmd: "settings", values: v }); $("bmKey").value = "";
  if (v.bm_api_key) $("bmKey").placeholder = "saved – type to change";
  setTimeout(() => send({ cmd: "bm_tg", action: "list" }), 400);
};
$("bmTgPick").onchange = () => { if ($("bmTgPick").value) $("bmTgNew").value = $("bmTgPick").value; $("bmTgPick").value = ""; };
$("bmTgAdd").onclick = () => {
  const tg = parseInt($("bmTgNew").value, 10);
  if (!(tg > 0)) { toast("Type a talkgroup number first", "warn"); return; }
  $("bmTgList").textContent = "Adding…"; send({ cmd: "bm_tg", action: "add", tg, slot: 0 }); $("bmTgNew").value = "";
};
$("bmTgBrowse").onclick = () => tgOpen();
$("bmTgLoad").onclick = () => { $("bmTgList").textContent = "Loading…"; send({ cmd: "bm_tg", action: "list" }); };
function renderBmTg(d) {
  const box = $("bmTgList");
  if (d.error) { box.textContent = d.error; return; }
  const row = (x, can) => `<div class="row" style="gap:8px;align-items:center"><b>TG ${x.tg}</b><span class="muted">${esc(x.name || "")}${x.slot ? " · TS" + x.slot : ""}</span>` +
    (can ? `<button class="btn sm danger" data-tg="${x.tg}" data-slot="${x.slot}">Remove</button>` : "") + "</div>";
  box.innerHTML = (d.static.length ? d.static.map((x) => row(x, true)).join("") : '<span class="muted">No static talkgroups on hotspot ' + d.id + ".</span>") +
    (d.auto ? `<div class="muted">Auto-static: TG ${d.auto} (set by keying up a radio)</div>` : "") +
    (d.dynamic.length ? `<div class="muted">Dynamic now: ${d.dynamic.map((x) => "TG " + x.tg).join(", ")}</div>` : "");
  box.querySelectorAll("button[data-tg]").forEach((b) => (b.onclick = () => {
    box.textContent = "Removing…"; send({ cmd: "bm_tg", action: "remove", tg: +b.dataset.tg, slot: +b.dataset.slot });
  }));
}
/* ----- STATIC TG panel (next to My Hotspot): switch BrandMeister talkgroups on and off, browse the full list ----- */
const TGP = { prof: null, all: null, busy: false };
function tgHeard(tg) {          // when AndySDR last decoded a call on this talkgroup (from Last heard)
  let t = 0;
  for (const r of LH.rows) if (r.kind === "group" && r.tgt === tg && r.last > t) t = r.last;
  if (!t) return "";
  const a = Date.now() / 1000 - t;
  return a < 120 ? "heard now" : a < 3600 ? `heard ${Math.round(a / 60)} min ago` : a < 86400 ? `heard ${Math.round(a / 3600)} h ago` : "";
}
function tgOpen() {
  $("tgModal").hidden = false;
  $("tgMine").textContent = "Loading…";
  send({ cmd: "bm_tg", action: "list" });
  if (!TGP.all) send({ cmd: "bm_tg", action: "all" }); else renderTgAll();
}
function tgSend(action, tg, extra = {}) { $("tgMine").style.opacity = ".5"; send(Object.assign({ cmd: "bm_tg", action, tg, slot: 0 }, extra)); }
function renderTgPlay() {          // the drop-down + PLAY NOW under MY HOTSPOT
  const d = TGP.prof, sel = $("tgPlaySel");
  if (!sel) return;
  if (!d || d.error) { if (d && d.error) $("tgPlayNow").textContent = d.error; return; }
  const all = d.static.map((x) => Object.assign({ on: true }, x)).concat((d.parked || []).map((x) => Object.assign({ on: false }, x))).sort((a, b) => a.tg - b.tg);
  const keep = sel.value;
  sel.innerHTML = all.length ? all.map((x) => `<option value="${x.tg}">TG ${x.tg} – ${esc(x.name || "")}${x.on ? " ●" : ""}</option>`).join("")
    : '<option value="">No talkgroups yet – press STATIC TG</option>';
  if (keep && all.some((x) => String(x.tg) === keep)) sel.value = keep;
  else if (d.static.length === 1) sel.value = String(d.static[0].tg);
  $("tgPlayNow").textContent = d.static.length === 1 ? `Playing TG ${d.static[0].tg} ${d.static[0].name || ""}` :
    d.static.length ? `${d.static.length} talkgroups on (● in the list)` : "No talkgroup on";
}
$("tgPlayGo").onclick = () => {
  const tg = parseInt($("tgPlaySel").value, 10);
  if (!(tg > 0)) { tgOpen(); return; }
  tgOnly(tg);
};
function renderTgPanel() {
  renderTgPlay();
  const d = TGP.prof, box = $("tgMine");
  if (!box || $("tgModal").hidden) return;
  box.style.opacity = "";
  if (!d) return;
  if (d.error) {
    $("tgHot").textContent = "· BrandMeister";
    document.querySelectorAll("#tgModal .fd-only").forEach((e) => (e.hidden = true));
    document.querySelectorAll("#tgModal .bm-only").forEach((e) => (e.hidden = false));
    $("tgAllHead").textContent = "All BrandMeister talkgroups";
    box.innerHTML = esc(d.error) + (/key|hotspot ID/i.test(d.error) ? '<br><span class="muted">Set it in SETTINGS → Decoders → BrandMeister talkgroups.</span>' : "");
    return;
  }
  const fd = d.net === "FreeDMR";
  $("tgHot").textContent = fd ? "· FreeDMR (AndySDR runs the dongle)" : "· BrandMeister hotspot " + d.id;
  document.querySelectorAll("#tgModal .fd-only").forEach((e) => (e.hidden = !fd));
  document.querySelectorAll("#tgModal .bm-only").forEach((e) => (e.hidden = fd));
  $("tgAllHead").textContent = fd ? "FreeDMR talkgroups (or type any number in the search box)" : "All BrandMeister talkgroups";
  const on = d.static.map((x) => Object.assign({ on: true }, x)), off = (d.parked || []).map((x) => Object.assign({ on: false, slot: 0 }, x));
  const rows = on.concat(off).sort((a, b) => a.tg - b.tg);
  box.innerHTML = rows.length ? rows.map((x) => {
    const h = tgHeard(x.tg);
    return `<div class="tg-row${x.on ? " on" : ""}"><label class="tg-sw" title="${x.on ? "On – click to stop hearing it" : "Off – click to hear it"}"><input type="checkbox" data-tg="${x.tg}" data-slot="${x.slot}" ${x.on ? "checked" : ""}><span>${x.on ? "ON" : "OFF"}</span></label>` +
      `<b>TG ${x.tg}</b><span>${esc(x.name || "")}</span>${h ? `<span class="pill pill-on" style="font-size:10px">${h}</span>` : ""}<span class="grow"></span>` +
      `<button class="btn sm" data-only="${x.tg}" title="Hear only this talkgroup: every other one is switched off (kept in this list)">▶ Only this</button>` +
      (x.on ? "" : `<button class="btn sm" data-forget="${x.tg}" title="Take it off this list">✕</button>`) + "</div>";
  }).join("") : '<span class="muted">No talkgroups yet – use a quick set or the list below.</span>';
  if (d.auto) box.insertAdjacentHTML("beforeend", `<div class="muted">Auto-static: TG ${d.auto} (set by keying up a radio)</div>`);
  box.querySelectorAll("input[data-tg]").forEach((c) => (c.onchange = () =>
    c.checked ? tgSend("add", +c.dataset.tg) : tgSend("remove", +c.dataset.tg, { slot: +c.dataset.slot, park: true })));
  box.querySelectorAll("button[data-forget]").forEach((b) => (b.onclick = () => tgSend("forget", +b.dataset.forget)));
  box.querySelectorAll("button[data-only]").forEach((b) => (b.onclick = () => tgOnly(+b.dataset.only)));
  const bar = `<div class="row" style="gap:6px;margin-bottom:6px"><button class="btn sm" id="tgAllOn">All on</button><button class="btn sm" id="tgAllOff">All off</button>` +
    `<span class="small muted">${on.length} on · ${off.length} off</span></div>`;
  if (rows.length) box.insertAdjacentHTML("afterbegin", bar);
  if ($("tgAllOn")) $("tgAllOn").onclick = () => { off.forEach((x, i) => setTimeout(() => tgSend("add", x.tg, { quiet: true }), i * 500)); toast(`Switching ${off.length} talkgroups on – about a minute`); };
  if ($("tgAllOff")) $("tgAllOff").onclick = () => { on.forEach((x, i) => setTimeout(() => tgSend("remove", x.tg, { slot: x.slot, park: true, quiet: true }), i * 500)); toast(`Switching ${on.length} talkgroups off – about a minute`); };
  renderTgAll();
}
function tgOnly(tg) {          // hear just this one: switch it on, park every other static talkgroup
  const d = TGP.prof; if (!d || d.error) return;
  let i = 0;
  if (!d.static.some((x) => x.tg === tg)) setTimeout(() => tgSend("add", tg, { quiet: true }), (i++) * 500);
  d.static.filter((x) => x.tg !== tg).forEach((x) => setTimeout(() => tgSend("remove", x.tg, { slot: x.slot, park: true, quiet: true }), (i++) * 500));
  toast(d.net === "FreeDMR" ? `Switching to TG ${tg} only – the FreeDMR hotspot logs in again` : `Switching to TG ${tg} only – BrandMeister applies it within a minute`);
}
function renderTgAll() {
  const box = $("tgAll");
  if (!box || $("tgModal").hidden || !TGP.all) return;
  const q = $("tgFind").value.trim().toLowerCase(), uk = $("tgUk").checked && !(TGP.prof && TGP.prof.net === "FreeDMR");
  const mine = new Set(((TGP.prof && TGP.prof.static) || []).map((x) => x.tg));
  const list = TGP.all.filter(([id, n]) => (!uk || String(id).startsWith("23")) && (!q || String(id).startsWith(q) || n.toLowerCase().includes(q)));
  box.innerHTML = list.length ? list.slice(0, 300).map(([id, n]) => {
    const h = tgHeard(id);
    return `<div class="row" style="gap:10px;align-items:center;padding:2px 0;border-bottom:1px solid var(--line)"><b style="min-width:5.5em">TG ${id}</b><span>${esc(n)}</span>` +
      `${h ? `<span class="pill pill-on" style="font-size:10px">${h}</span>` : ""}<span class="grow"></span>` +
      (mine.has(id) ? '<span class="muted">✓ on</span>' : `<button class="btn sm" data-add="${id}">＋ Add</button>`) + "</div>";
  }).join("") + (list.length > 300 ? `<div class="muted">… ${list.length - 300} more – type to narrow it down</div>` : "") : '<span class="muted">Nothing matches.</span>';
  if (/^\d{2,8}$/.test(q) && !TGP.all.some(([id]) => String(id) === q) && !mine.has(+q))
    box.insertAdjacentHTML("afterbegin", `<div class="row" style="gap:10px;align-items:center;padding:2px 0"><b style="min-width:5.5em">TG ${q}</b><span class="muted">not in the list – add it anyway</span><span class="grow"></span><button class="btn sm" data-add="${q}">＋ Add</button></div>`);
  box.querySelectorAll("button[data-add]").forEach((b) => (b.onclick = () => { b.disabled = true; tgSend("add", +b.dataset.add); }));
}
$("hotStaticTg").onclick = tgOpen;
$("bdvStart").onchange = () => send({ cmd: "settings", values: { start_bluedv: $("bdvStart").checked } });
$("bdvPathSave").onclick = () => send({ cmd: "settings", values: { bluedv_path: $("bdvPath").value } });
$("tgClose").onclick = () => { $("tgModal").hidden = true; };
$("tgRefresh").onclick = () => { send({ cmd: "bm_tg", action: "list" }); };
$("tgFind").oninput = renderTgAll;
$("tgUk").onchange = renderTgAll;
document.querySelectorAll("#tgModal [data-set]").forEach((b) => (b.onclick = () => {
  const have = new Set(((TGP.prof && TGP.prof.static) || []).map((x) => x.tg));
  b.dataset.set.split(",").map(Number).filter((t) => !have.has(t)).forEach((t, i) => setTimeout(() => tgSend("add", t, { quiet: true }), i * 700)); toast("Adding " + b.textContent);
}));
$("bmGo").onclick = () => {
  $("bmSave").click();                                   // whatever is typed in counts
  if (!$("hsPort").value.trim()) { toast("Enter the dongle's COM port first (Device Manager, USB-SERIAL CH340 – e.g. COM9)", "error"); return; }
  setTimeout(() => { $("dsdSub").value = "bm"; send({ cmd: "decoder", id: "dsd", sub: "bm" }); }, 500);
};
$("ntfyOn").onchange = () => send({ cmd: "settings", values: { ntfy_enabled: $("ntfyOn").checked } });
$("ntfySave").onclick = () => send({ cmd: "settings", values: { ntfy_topic: $("ntfyTopic").value, ntfy_server: $("ntfyServer").value } });
$("ntfyTest").onclick = () => { if (!$("ntfyOn").checked) { toast("Switch on 'Send alerts to my phone' first", "warn"); return; } send({ cmd: "alert_test" }); };

/* ----- watch list: callsigns / IDs / talkgroups to be told about (same rules as andysdr/alerts.py) ----- */
const WATCH = { list: [] };
function watchParse(e) {
  const t = String(e || "").toUpperCase().split(/\s+/).filter(Boolean).join(" ");
  if (!t) return null;
  for (const [pre, what] of [["TG", "tg"], ["ID", "id"]]) { const r = t.slice(pre.length).trim(); if (t.startsWith(pre) && /^\d+$/.test(r)) return [what, +r]; }
  if (/^\d+$/.test(t)) return ["num", +t];
  return ["call", t];
}
function watchHit(r) {
  const call = String(r.call || (typeof r.src === "string" ? r.src : "")).toUpperCase();
  const src = typeof r.src === "number" ? r.src : null;
  const tgt = typeof r.tgt === "number" && r.kind === "group" ? r.tgt : null;
  for (const e of WATCH.list) {
    const p = watchParse(e); if (!p) continue;
    const [w, v] = p;
    if (w === "call" && call && (call === v || (v.endsWith("*") && call.startsWith(v.slice(0, -1))))) return e;
    if ((w === "id" && src === v) || (w === "tg" && tgt === v) || (w === "num" && (src === v || tgt === v))) return e;
  }
  return null;
}
function watchSet(list) {
  WATCH.list = Array.isArray(list) ? list : [];
  const box = $("watchList");
  if (document.activeElement !== box) box.value = WATCH.list.join("\n");
  $("watchInfo").textContent = WATCH.list.length ? `${WATCH.list.length} on the list` : "Nothing on the list yet";
  $("watchBeep").checked = localStorage.getItem("andysdr_watch_beep") !== "0";
  if (typeof renderHeard === "function") renderHeard();
}
function watchSave(list) {
  const lines = list.map((x) => String(x).trim()).filter(Boolean);
  WATCH.list = lines;                                   // used straight away; the server tidies it and sends it back
  send({ cmd: "settings", values: { watch_list: lines }, quiet: true });
  watchSet(lines);
}
function watchBeep() {
  if (localStorage.getItem("andysdr_watch_beep") === "0") return;
  try {
    const ac = new (window.AudioContext || window.webkitAudioContext)(); const t = ac.currentTime;
    [880, 1175].forEach((f, i) => { const o = ac.createOscillator(), g = ac.createGain(); o.frequency.value = f; o.connect(g); g.connect(ac.destination);
      g.gain.setValueAtTime(0.0001, t + i * 0.16); g.gain.exponentialRampToValueAtTime(0.25, t + i * 0.16 + 0.02); g.gain.exponentialRampToValueAtTime(0.0001, t + i * 0.16 + 0.15);
      o.start(t + i * 0.16); o.stop(t + i * 0.16 + 0.17); });
    setTimeout(() => ac.close(), 800);
  } catch (e) { /* no sound available */ }
}
function watchPopup(a) {
  const t = document.createElement("div"); t.className = "toast info watch"; t.textContent = "🔔 " + a.title + " – " + a.text;
  $("toasts").appendChild(t); setTimeout(() => t.remove(), 12000);
  watchBeep();
}
$("watchSave").onclick = () => { watchSave($("watchList").value.split(/[\n,]/)); toast("Watch list saved"); };
$("watchBeep").onchange = () => localStorage.setItem("andysdr_watch_beep", $("watchBeep").checked ? "1" : "0");
$("lhTable").addEventListener("click", (e) => {
  const b = e.target.closest("button.wl[data-w]"); if (!b) return;
  const w = b.dataset.w, i = WATCH.list.findIndex((x) => x.toUpperCase() === w.toUpperCase());
  watchSave(i >= 0 ? WATCH.list.filter((_, j) => j !== i) : WATCH.list.concat(w));
  toast(i >= 0 ? `${w} taken off the watch list` : `${w} added to the watch list`);
});

/* ======================================================= check my system */
const CHK_ICON = { ok: "✅", warn: "⚠️", bad: "❌", info: "ℹ️" };
function chkShow(rep) {
  const s = rep.summary || {};
  $("chkRun").disabled = false; $("chkRun").textContent = "Check again";
  $("chkSummary").textContent = (s.bad ? `${s.bad} problem${s.bad === 1 ? "" : "s"}` : "No problems") +
    (s.warn ? ` · ${s.warn} thing${s.warn === 1 ? "" : "s"} to look at` : "") + ` · ${s.ok || 0} fine` +
    ` – checked ${new Date(rep.when * 1000).toLocaleTimeString()}`;
  const order = { bad: 0, warn: 1, info: 2, ok: 3 };
  $("chkList").innerHTML = (rep.items || []).slice().sort((a, b) => order[a.level] - order[b.level]).map((i) =>
    `<div class="chk ${esc(i.level)}"><span class="chk-i">${CHK_ICON[i.level] || ""}</span><div class="chk-b"><b>${esc(i.title)}</b>` +
    (i.detail ? `<div class="small muted">${esc(i.detail)}</div>` : "") +
    (i.fix ? `<div class="small">${esc(i.fix)}</div>` : "") +
    ((i.actions || []).length ? `<div class="chk-act">${i.actions.map((a, n) => `<button class="btn sm primary" data-act="${esc(i.id)}:${n}">${esc(a.label)}</button>`).join(" ")}</div>` : "") +
    (i.cmd ? `<div class="chk-cmd"><code>${esc(i.cmd)}</code><button class="btn sm" data-copy="${esc(i.cmd)}">Copy</button></div>` : "") +
    `</div></div>`).join("");
  $("chkList").querySelectorAll("[data-act]").forEach((b) => b.onclick = () => {
    const [id, n] = b.dataset.act.split(":"), it = (rep.items || []).find((x) => x.id === id), a = it && it.actions[+n];
    if (!a) return;
    send(a.msg); b.disabled = true; toast(a.label + " – checking again in a moment", "info");
    setTimeout(() => { $("chkRun").click(); }, 2500);
  });
  $("chkList").querySelectorAll("[data-copy]").forEach((b) => b.onclick = () => {
    const t = b.dataset.copy;
    (navigator.clipboard ? navigator.clipboard.writeText(t) : Promise.reject()).then(() => toast("Copied", "info"), () => {
      const ta = document.createElement("textarea"); ta.value = t; document.body.appendChild(ta); ta.select();
      try { document.execCommand("copy"); toast("Copied", "info"); } catch (e) { toast("Select the text and copy it", "warn"); }
      ta.remove();
    });
  });
}
$("chkRun").onclick = () => { $("chkRun").disabled = true; $("chkRun").textContent = "Checking …"; send({ cmd: "check_system" }); setTimeout(() => { $("chkRun").disabled = false; }, 30000); };
$("chkZipLocal").onclick = () => send({ cmd: "diag_save" });

/* ======================================================= ISM sensors (rtl_433) */
const ISM = { rows: [], status: { running: false }, total: 0, skew: 0, t: null, unseen: 0 };
const ISM_UNIT = { temperature_C: "°C", temperature_1_C: "°C", temperature_2_C: "°C", humidity: "%", pressure_hPa: " hPa", pressure_kPa: " kPa",
  wind_avg_km_h: " km/h", wind_max_km_h: " km/h", wind_dir_deg: "°", rain_mm: " mm", light_lux: " lux", uv: " UV", moisture: "%", power_W: " W",
  energy_kWh: " kWh", current_A: " A", voltage_V: " V", noise_dB: " dB", depth_cm: " cm", co2_ppm: " ppm", pm2_5_ug_m3: " µg/m³", pm10_ug_m3: " µg/m³" };
function ismHello(d) {
  ISM.rows = d.rows || []; ISM.total = d.total || 0; if (d.status) ISM.status = d.status;
  if (d.now) ISM.skew = d.now - Date.now() / 1000;
  renderIsm(); ismStat(); ismBadge();
}
function ismUpsert(r) {
  const i = ISM.rows.findIndex((x) => x.key === r.key);
  if (i >= 0) ISM.rows.splice(i, 1); else if ($("tab-ism").classList.contains("active") === false) ISM.unseen++;
  ISM.rows.unshift(r); ISM.total++;
  if (ISM.rows.length > 300) ISM.rows.length = 300;
  if (!ISM.t) ISM.t = setTimeout(() => { ISM.t = null; renderIsm(); ismStat(); ismBadge(); }, 300);
}
function ismBadge() { const b = $("ismBadge"); b.hidden = !ISM.rows.length; b.textContent = ISM.rows.length; }
function ismReading(k, v) {
  if (k === "battery_ok") return `<span class="ism-v ${v ? "" : "low"}" title="Battery">${v ? "🔋 OK" : "🪫 LOW"}</span>`;
  const name = k.replace(/_(C|F|kPa|hPa|km_h|mm|lux|W|kWh|A|V|dB|cm|ppm|deg|ug_m3)$/, "").replace(/_/g, " ");
  const val = typeof v === "boolean" ? (v ? "yes" : "no") : typeof v === "number" ? (Number.isInteger(v) ? v : +v.toFixed(2)) : v;
  return `<span class="ism-v"><span class="muted">${esc(name)}</span> ${esc(val)}${esc(ISM_UNIT[k] || "")}</span>`;
}
function ismAgo(t) {
  const s = Math.max(0, Date.now() / 1000 + ISM.skew - t);
  return s < 5 ? "now" : s < 90 ? Math.round(s) + " s ago" : s < 5400 ? Math.round(s / 60) + " min ago" : new Date(t * 1000).toLocaleTimeString();
}
function ismMatch(r) {
  const q = $("ismFind").value.trim().toLowerCase();
  return !q || [r.model, r.id, r.channel, Object.keys(r.values).join(" "), Object.values(r.values).join(" ")].join(" ").toLowerCase().includes(q);
}
const ISMW = { pins: {}, hist: {} };          // starred sensors (kept on the radio PC) and a little history for trends
function ismPin(key) {
  const p = { ...ISMW.pins };
  if (p[key] != null) delete p[key];
  else { const r = ISM.rows.find((x) => x.key === key); const n = prompt("Name for this sensor (e.g. Garden, Loft)", r ? r.model : ""); if (n === null) return; p[key] = n.trim() || (r ? r.model : "Sensor"); }
  ISMW.pins = p; send({ cmd: "settings", values: { ism_pins: p } }); renderIsm();
}
function ismVal(v, ...keys) { for (const k of keys) if (v[k] != null) return [k, v[k]]; return [null, null]; }
function ismCards() {
  const keys = Object.keys(ISMW.pins), now = Date.now() / 1000 + ISM.skew;
  $("ismCards").innerHTML = keys.map((key) => {
    const r = ISM.rows.find((x) => x.key === key), name = esc(ISMW.pins[key]);
    if (!r) return `<div class="ism-card old"><h4>${name}<button class="ism-pin on" onclick="ismPin('${esc(key)}')" title="Remove card">★</button></h4><div class="muted small">Not heard since AndySDR started</div></div>`;
    const v = r.values, [tk, t] = ismVal(v, "temperature_C", "temperature_F");
    const tc = t == null ? null : tk === "temperature_F" ? (t - 32) * 5 / 9 : t;
    // trend: compare with a reading 45-75 minutes old
    const h = (ISMW.hist[key] = (ISMW.hist[key] || []).filter((x) => now - x[0] < 4000));
    if (tc != null && (!h.length || now - h[h.length - 1][0] > 120)) h.push([now, tc]);
    const old = h.find((x) => now - x[0] > 2700);
    const tr = tc != null && old ? (tc - old[1] > 0.3 ? " ↑" : tc - old[1] < -0.3 ? " ↓" : " →") : "";
    const extra = [];
    const hum = ismVal(v, "humidity")[1]; if (hum != null) extra.push(`💧 ${Math.round(hum)}%`);
    const pr = ismVal(v, "pressure_hPa")[1] ?? (v.pressure_kPa != null ? v.pressure_kPa * 10 : null); if (pr != null) extra.push(`⏲ ${Math.round(pr)} hPa`);
    const [wk, w] = ismVal(v, "wind_avg_km_h", "wind_avg_m_s", "wind_avg_mi_h"); if (w != null) extra.push(`🌬 ${(+w).toFixed(1)} ${wk.endsWith("m_s") ? "m/s" : wk.endsWith("mi_h") ? "mph" : "km/h"}` + (v.wind_dir_deg != null ? ` from ${["N","NE","E","SE","S","SW","W","NW"][Math.round(v.wind_dir_deg / 45) % 8]}` : ""));
    const g = ismVal(v, "wind_max_km_h", "wind_max_m_s")[1]; if (g != null) extra.push(`gusts ${(+g).toFixed(1)}`);
    const rain = ismVal(v, "rain_mm")[1]; if (rain != null) extra.push(`🌧 ${(+rain).toFixed(1)} mm total`);
    const uv = ismVal(v, "uv", "uvi")[1]; if (uv != null) extra.push(`☀ UV ${uv}`);
    if (v.battery_ok === 0 || v.battery_ok === false) extra.push(`<span class="ism-v low">🪫 battery low</span>`);
    const stale = now - r.last > 900;
    return `<div class="ism-card${stale ? " old" : ""}"><h4>${name}<button class="ism-pin on" onclick="ismPin('${esc(key)}')" title="Remove card">★</button></h4>
      <div class="big">${tc != null ? tc.toFixed(1) + " °C" + tr : "–"}</div><div class="row2">${extra.map((x) => x.startsWith("<span") ? x : `<span>${x}</span>`).join("")}</div>
      <div class="muted small" style="margin-top:4px">${esc(r.model)} · ${ismAgo(r.last)}</div></div>`;
  }).join("") + (keys.length ? "" : `<div class="muted small">Tip: press ☆ next to a sensor to show it here as a weather card (temperature with trend, humidity, pressure, wind, rain).</div>`);
}
function renderIsm() {
  ismCards();
  const rows = ISM.rows.filter(ismMatch);
  $("ismTable").querySelector("tbody").innerHTML = rows.map((r) => {
    const live = Date.now() / 1000 + ISM.skew - r.last < 5;
    const sig = r.rssi != null ? `${r.rssi} dB${r.snr != null ? ` <span class="muted small">SNR ${r.snr}</span>` : ""}` : "";
    return `<tr class="${live ? "live" : ""}"><td><button class="ism-pin${ISMW.pins[r.key] != null ? " on" : ""}" onclick="ismPin('${esc(r.key)}')" title="Show as a weather card">${ISMW.pins[r.key] != null ? "★" : "☆"}</button></td><td class="t">${ismAgo(r.last)}</td><td><b>${esc(r.model)}</b></td><td>${esc(r.id)}</td><td>${esc(r.channel)}</td>` +
      `<td>${Object.entries(r.values).map(([k, v]) => ismReading(k, v)).join(" ")}</td><td class="small">${sig}</td><td>${r.n}</td><td class="small">${r.freq != null ? r.freq : ""}</td></tr>`;
  }).join("") || `<tr><td colspan="9" class="muted">${ISM.rows.length ? "Nothing matches the search." : "No sensors heard yet. Press ▶ 433.92 MHz – thermometers, weather stations, doorbells and remote controls appear here as they transmit."}</td></tr>`;
  const dec = (typeof decoders !== "undefined" && decoders) ? decoders.find((x) => x.id === "ism") : null;
  $("ismMissing").hidden = !(dec && !dec.ready);
}
function ismStat() {
  const st = ISM.status || {};
  $("ismStat").textContent = st.running ? `● listening on ${(st.freq / 1e6).toFixed(4)} MHz · ${ISM.rows.length} sensor${ISM.rows.length === 1 ? "" : "s"} · ${ISM.total} messages`
    : (st.msg ? "stopped – " + st.msg : `stopped${ISM.rows.length ? " · " + ISM.rows.length + " sensors kept" : ""}`);
  $("ismStart433").classList.toggle("on", !!st.running && Math.abs(st.freq - 433920000) < 1e6);
  $("ismStat").className = "adsb-stat" + (st.running ? " run" : "");
}
[["ismStart433", 433920000], ["ismStart868", 868300000], ["ismStart315", 315000000], ["ismStart915", 915000000]].forEach(([id, f]) =>
  ($(id).onclick = () => send({ cmd: "ism_start", freq: f })));
$("ismStop").onclick = () => send({ cmd: "ism_stop" });
$("ismClear").onclick = () => { if (!ISM.rows.length || confirm("Clear the sensor list?")) send({ cmd: "ism_clear" }); };
$("ismFind").oninput = renderIsm;
setInterval(() => { if (ISM.rows.length && $("tab-ism").classList.contains("active")) renderIsm(); }, 5000);

/* ======================================================= last heard (DMR / P25 / NXDN / M17) */
const LH = { rows: [], db: null, t: null };
// "now on air": while a digital voice call is going, the name line under the frequency shows the talkgroup and caller
function onAir(r) {
  if (!r || !["DMR", "P25", "NXDN", "YSF", "D-STAR", "M17"].includes(r.proto)) return;
  if (r.last && Date.now() / 1000 - r.last > 6) return;          // an old entry being refreshed, not a live call
  if (r.rx && r.rx !== (window.RXID || "lband")) return;         // heard by another receiver (e.g. the Discone): not on this view's display (21 Dec)
  const callsignMode = typeof r.src === "string";                // Fusion / D-Star / M17 carry callsigns, not IDs
  const to = callsignMode ? `${r.proto === "YSF" ? "FUSION" : r.proto}${r.tgt ? " → " + r.tgt : ""}`
    : r.kind === "private" ? `PRIVATE ${r.tgt}` : `TG ${r.tgt}${r.tgname ? " " + r.tgname : ""}`;
  const who = r.call || r.src;
  callerCard(r, to);
  ONAIR.until = Date.now() + 4000;
  const el = $("lcdTag"); el.classList.add("onair");
  lcdText(el, `${to} · ${who}${r.name ? " " + r.name : ""}`.toUpperCase());
  clearTimeout(ONAIR.t); ONAIR.t = setTimeout(() => { if (Date.now() > ONAIR.until && typeof renderLCD === "function") renderLCD(); }, 4100);
}
// BlueDV-style caller card under the frequency: CALL, NAME, CITY / COUNTRY, talkgroup, slot, time, ID
function callerCard(r, to) {
  const box = $("lcdCaller"); if (!box) return;
  callerCard.rx = r.rx || window.RXID || "lband";
  $("ccCall").textContent = String(r.call || r.src || "").toUpperCase();
  $("ccName").textContent = r.name || "";
  $("ccPlace").textContent = r.place || "";
  const meta = [to, r.slot ? "TS" + r.slot : "", r.secs != null ? r.secs + " s" : "", typeof r.src === "number" ? "ID " + r.src : "", r.enc ? "ENCRYPTED" : "", r.emerg ? "EMERGENCY" : ""];
  $("ccMeta").textContent = meta.filter(Boolean).join(" · ");
  box.hidden = false; box.classList.add("live");
  clearTimeout(callerCard.t1); clearTimeout(callerCard.t2);
  callerCard.t1 = setTimeout(() => box.classList.remove("live"), 3000);          // the dot goes out when the call stops
  callerCard.t2 = setTimeout(() => (box.hidden = true), 60000);                  // the last caller stays up for a minute
}
function lhUpsert(r) {
  r._rx = Date.now();
  try { onAir(r); } catch (e) { /* display only */ }
  const i = LH.rows.findIndex((x) => x.id === r.id);
  if (i >= 0) LH.rows[i] = r; else { LH.rows.unshift(r); if (LH.rows.length > 200) LH.rows.length = 200; }
  if (!LH.t) LH.t = setTimeout(() => { LH.t = null; renderHeard(); }, 250);
}
function lhMatch(r) {
  const q = $("lhSearch").value.trim().toLowerCase();
  return !q || [r.call, r.name, r.place, r.tgname, String(r.src), String(r.tgt)].join(" ").toLowerCase().includes(q);
}
function lhRow(r) {
  const live = Date.now() - (r._rx || 0) < 6000;
  const who = r.call ? `<a href="https://www.qrz.com/db/${encodeURIComponent(r.call)}" target="_blank" rel="noopener" title="Look up on QRZ.com (internet)"><b>${esc(r.call)}</b></a>`
    : `<span class="muted">ID ${esc(r.src)}</span>`;
  const idTxt = typeof r.src === "number" && r.call ? ` <span class="muted small">${r.src}</span>` : "";
  const to = r.proto === "M17" ? esc(r.tgt === "BROADCAST" ? "ALL" : r.tgt)
    : r.kind === "private" ? `<span class="muted">private →</span> ${esc(r.tgt)}`
    : `TG ${esc(r.tgt)}${r.tgname ? ` <span class="muted">${esc(r.tgname)}</span>` : ""}`;
  const flags = (r.emerg ? " 🚨" : "") + (r.enc ? " 🔒" : "");
  const wkey = r.call || (typeof r.src === "number" ? "ID" + r.src : String(r.src));
  const watched = WATCH.list.some((x) => x.toUpperCase() === wkey.toUpperCase()) || !!watchHit(r);
  const bell = `<button class="wl${watched ? " on" : ""}" data-w="${esc(wkey)}" title="${watched ? "On your watch list – click to remove" : "Tell me when this person is heard again (add to the watch list)"}">🔔</button>`;
  const sys = `${esc(r.proto)}${r.slot ? " · slot " + r.slot : ""}${r.cc ? " · " + esc(r.cc) : ""}`;
  return `<tr class="${live ? "live" : ""}${watched ? " watched" : ""}"><td class="t">${esc(r.t)}</td><td>${who}${idTxt}${flags} ${bell}</td>` +
    `<td>${esc(r.name)}${r.place ? ` <span class="muted small">${esc(r.place)}</span>` : ""}</td><td>${to}</td><td class="small">${sys}</td>` +
    `<td class="f" ${r.freq ? `data-f="${r.freq}"` : ""} title="Click to tune here">${r.freq ? fmtMHz(r.freq, 4) : "—"}</td><td>${live ? "● " : ""}${r.secs ?? 0} s</td></tr>`;
}
function renderHeard() {
  const rows = LH.rows.filter(lhMatch);
  $("lhTable").querySelector("tbody").innerHTML = rows.map(lhRow).join("") ||
    `<tr><td colspan="7" class="muted">${LH.rows.length ? "Nothing matches the search." :
      "Nobody heard yet. Tune a DMR, P25, NXDN or M17 signal (or press DMR / M17 under Digital voice band) and the people you hear appear here as they talk. Encrypted calls show the IDs but you will hear nothing."}</td></tr>`;
  $("lhCount").textContent = LH.rows.length ? `${LH.rows.length} heard` : "";
}
function lhDb(d) {
  LH.db = d;
  if (!d) return;
  const n = (d.count || 0).toLocaleString();
  const age = d.age_days == null ? "" : d.age_days < 1 ? "today" : Math.round(d.age_days) + " day" + (Math.round(d.age_days) === 1 ? "" : "s") + " ago";
  $("lhDb").textContent = d.state === "downloading" ? "⏳ Downloading the DMR callsign list …"
    : d.state === "ready" ? `Callsign list: ${n} people · updated ${age}` + (d.tg_count ? ` · ${d.tg_count.toLocaleString()} talkgroup names` : "")
    : d.state === "error" ? `Callsign list not downloaded yet (${d.msg || "no internet?"}) – AndySDR will try again later.`
    : d.auto ? "Callsign list not downloaded yet – AndySDR fetches it by itself shortly after start (needs the internet once)." : "Callsign list not downloaded – press Update.";
  $("lhUpdate").disabled = d.state === "downloading";
  $("lhAuto").checked = d.auto !== false;
}
$("lhSearch").oninput = renderHeard;
$("lhClear").onclick = () => { if (confirm("Clear the Last heard list?")) send({ cmd: "heard_clear" }); };
$("lhUpdate").onclick = () => send({ cmd: "dmrdb_refresh" });
$("lhAuto").onchange = () => send({ cmd: "settings", values: { dmr_db_auto: $("lhAuto").checked }, quiet: true });
$("lhTable").addEventListener("click", (e) => { const f = e.target.closest("td.f[data-f]"); if (f) send({ cmd: "tune", freq: +f.dataset.f }); });
setInterval(() => { if (LH.rows.length && $("tab-dec").classList.contains("active") && LH.rows.some((r) => Date.now() - (r._rx || 0) < 9000)) renderHeard(); }, 2000);

/* ======================================================= UK repeaters */
const REP = { st: null, rows: [], pos: null, timer: 0, bandsFilled: false };
function repAsk() {
  send({ cmd: "rep_query", text: $("repFind").value.trim(), band: $("repBand").value, mode: $("repMode").value, max_km: +$("repKm").value || 0, limit: 400 });
}
function repAskSoon() { clearTimeout(REP.timer); REP.timer = setTimeout(repAsk, 250); }
function repFillBanks() {
  if (typeof MEM === "undefined" || !MEM.banks) return;
  const pb = $("repBank").value;
  $("repBank").innerHTML = Array.from({ length: 10 }, (_, b) => `<option value="${b}">Bank ${b} – ${esc(MEM.banks[b].name)} (${Object.keys(MEM.banks[b].channels).length})</option>`).join("");
  $("repBank").value = pb || "8";
}
function repStatus() {
  const st = REP.st; if (!st) return;
  $("repStatus").textContent = st.state === "downloading" ? "Downloading the repeater list …"
    : st.state === "ready" ? `${st.count.toLocaleString()} repeaters · list ${st.age_days < 1 ? "downloaded today" : Math.round(st.age_days) + " days old"} · refreshed automatically every 2 weeks`
    : st.state === "error" ? `Could not download the list (${st.msg || "no internet?"}) – press Update list to try again.`
    : "List not downloaded yet – it downloads by itself when this tab opens (needs the internet once).";
  $("repUpdate").disabled = st.state === "downloading";
}
function repShow(d) {
  REP.st = d.status; REP.rows = d.rows || []; REP.pos = d.pos; repStatus();
  if (d.bands && (!REP.bandsFilled || $("repBand").options.length !== d.bands.length + 1)) {
    const cur = $("repBand").value;
    $("repBand").innerHTML = `<option value="">All</option>` + d.bands.map((b) => `<option>${esc(b)}</option>`).join("");
    $("repBand").value = cur; REP.bandsFilled = true;
  }
  $("repPos").textContent = d.pos ? `Your position: ${(+d.pos[0]).toFixed(3)}, ${(+d.pos[1]).toFixed(3)} – nearest first.` : "Set your position to sort by distance:";
  $("repCount").textContent = d.total > REP.rows.length ? `${REP.rows.length} of ${d.total} shown – narrow the search` : `${d.total} repeater${d.total === 1 ? "" : "s"}`;
  const tb = $("repTable").querySelector("tbody");
  if (!REP.rows.length) {
    tb.innerHTML = `<tr><td colspan="9" class="muted">${d.status.state === "downloading" ? "Downloading the repeater list …" : d.status.count ? "No repeater matches." : "No list yet."}</td></tr>`;
    return;
  }
  tb.innerHTML = REP.rows.map((r, i) => {
    const btns = r.modes.map((m) => `<button class="btn mini" data-i="${i}" data-m="${esc(m)}" title="Tune ${esc(r.call)} in ${esc(m)}">▶ ${esc(m)}</button>`).join(" ");
    const dist = r.km != null ? `${r.km < 10 ? r.km.toFixed(1) : Math.round(r.km)} km ${r.dir}` : "";
    return `<tr><td><b>${esc(r.call)}</b></td><td class="f">${r.out.toFixed(4)}</td><td>${esc(r.chan)}</td><td>${r.tone ? r.tone : ""}</td><td>${esc(r.modes.join(" · "))}</td>` +
      `<td>${esc(r.where)}${r.approx ? ' <span class="muted" title="Approximate – from the locator">~</span>' : ""}</td><td>${esc(r.loc)}</td><td>${dist}</td>` +
      `<td class="nowrap">${btns} <button class="btn mini" data-i="${i}" data-act="mem" title="Store in the memory bank chosen above">★</button></td></tr>`;
  }).join("");
}
function repTune(r, mode) {
  const hz = Math.round(r.out * 1e6);
  if (mode === "FM") { send({ cmd: "tune", freq: hz, mode: "NFM" }); return; }
  send({ cmd: "tune", freq: hz, mode: "DIG" }); send({ cmd: "stepsize", hz: 12500 });
  send({ cmd: "decoder", id: "dsd", sub: { DMR: "dmr", "D-STAR": "dstar", C4FM: "ysf" }[mode] || "auto" });
}
$("repTable").addEventListener("click", (e) => {
  const b = e.target.closest("button[data-i]"); if (!b) return;
  const r = REP.rows[+b.dataset.i]; if (!r) return;
  if (b.dataset.act === "mem") {
    const dig = r.modes.filter((m) => m !== "FM"), use = r.modes.includes("FM") ? "FM" : dig[0];
    send({ cmd: "rep_store", bank: +$("repBank").value, freq: r.out, mode: use === "FM" ? "NFM" : "DIG", name: (r.call + " " + (r.where || "")).slice(0, 16).trim(), tone: r.tone ? String(r.tone) : "", decoder: use === "FM" ? "" : "dsd" });
  } else repTune(r, b.dataset.m);
});
$("repTable").addEventListener("click", (e) => { const f = e.target.closest("td.f"); if (f) send({ cmd: "tune", freq: Math.round(parseFloat(f.textContent) * 1e6), mode: "NFM" }); });
["repFind"].forEach((id) => $(id).addEventListener("input", repAskSoon));
["repBand", "repMode", "repKm"].forEach((id) => $(id).addEventListener("change", repAsk));
$("repUpdate").onclick = () => send({ cmd: "rep_refresh" });
$("repStoreAll").onclick = () => {
  if (!REP.rows.length) return;
  send({ cmd: "rep_store_all", bank: +$("repBank").value, text: $("repFind").value.trim(), band: $("repBand").value, mode: $("repMode").value, max_km: +$("repKm").value || 0 });
};
$("repScan").onclick = () => {
  if (!REP.rows.length) { toast("No repeaters in the list to scan", "warn"); return; }
  if (!REP.pos) { toast("Set your position first so AndySDR can pick the nearest repeaters", "warn"); return; }
  const b = +$("repBank").value, bk = MEM && MEM.banks[b], n = bk ? Object.keys(bk.channels).length : 0;
  if (n && bk.name !== "NEAR REPEATERS" && !confirm(`Bank ${b} (${bk.name}) has ${n} channels. Replace them with the repeaters shown and scan?\n\nChoose an empty bank in the box on the right to keep them.`)) return;
  send({ cmd: "rep_scan", bank: b, text: $("repFind").value.trim(), band: $("repBand").value, mode: $("repMode").value, max_km: +$("repKm").value || 0 });
};
$("repPosGps").onclick = () => {
  showSettings("location", "gpsOn");
  setTimeout(() => { toast("Tick 'Use a USB GPS unit', pick the port (or Auto-find) – the repeater list then sorts by where the GPS says you are", "info"); }, 150);
};
function repSetPos(lat, lon, alt) { send({ cmd: "sat_observer", lat, lon, alt }); setTimeout(repAsk, 400); }
$("repPosSet").onclick = () => repSetPos($("repLat").value.trim().replace(",", "."), $("repLon").value.trim().replace(",", "."));
$("repPosGeo").onclick = () => {
  if (!navigator.geolocation) { toast("This browser cannot find your location – type it in", "error"); return; }
  navigator.geolocation.getCurrentPosition((p) => repSetPos(p.coords.latitude.toFixed(5), p.coords.longitude.toFixed(5), Math.round(p.coords.altitude || 30)),
    () => toast("Could not get your location – type it in", "error"), { timeout: 10000 });
};

/* ======================================================= auto-identify */
const SIG_DIGITAL = /DMR|P25|NXDN|dPMR|Digital|Pager|APRS|DTMF|TETRA/;
let sigHold = 0, sigShown = null, sigAt = 0;
function renderSignal() {
  const v3 = window.RXID === "discone", R3 = window.RX3S || {};    // the discone has its own Auto ID now (12 Dec)
  const SIG = v3 ? (R3.signal || null) : S.signal, DEC = v3 ? (R3.decoder || "") : S.decoder, FRQ = v3 ? R3.m_freq : S.freq;
  let r = SIG;
  /* a signal that drops out for a moment (squelch closing between words, a brief fade) keeps its label for a few seconds -
     the chip no longer flickers on and off - but it goes at once when the radio has been retuned */
  if (r) { sigShown = r; sigAt = FRQ; clearTimeout(sigHold); sigHold = 0; }
  else if (sigShown && sigAt === FRQ) {
    if (!sigHold) sigHold = setTimeout(() => { sigHold = 0; sigShown = null; renderSignal(); }, 5000);
    r = sigShown;
  } else sigShown = null;
  for (const id of ["sigChip", "sigNow"]) {
    const el = $(id);
    if (!r) { el.hidden = true; continue; }
    el.hidden = false;
    const dec = r.decoder && DEC === r.decoder ? " → decoding" : (r.decoder && DEC && DEC !== r.decoder ? " (your decoder kept)" : "");
    el.textContent = (r.stable === false ? "? " : "◉ ") + String(r.label).replace(/\s*\([^)]*\)/g, "") + dec;   // the technical part in brackets is in the tip: with it the chip was cut off (27 Dec)
    el.className = "sig-chip " + (r.kind === "SSTV" || r.kind === "WEFAX" ? "pic" : SIG_DIGITAL.test(r.kind) ? "dig" : "ana");
    el.title = `${r.label} · identified automatically · SNR ${r.snr ?? "?"} dB · bandwidth ${r.bw ?? "?"} kHz` + (r.baud ? ` · ${r.baud} Bd` : "");
  }
  if (SIG && r.stable !== false && !DEC) lcdText($("lcdDecode"), "ID: " + r.label);
}
$("muteDig").onchange = (e) => send({ cmd: "settings", values: { mute_digital_audio: e.target.checked }, quiet: true });
$("dsdVia").onchange = (e) => {
  send({ cmd: "settings", values: { dsd_audio_via_andysdr: e.target.checked }, quiet: true });
  if (S.decoder === "dsd") send({ cmd: "decoder", id: "dsd", sub: S.decoder_sub || "auto" });   // restart it the new way
};
$("dsdGate").onchange = (e) => send({ cmd: "settings", values: { dsd_gate: e.target.checked }, quiet: true });
for (const id of ["autoId", "autoId2"]) $(id).onchange = (e) => { send({ cmd: "auto_identify", on: e.target.checked }); $("autoId").checked = $("autoId2").checked = e.target.checked; };

/* ======================================================= scheduler */
const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
let schEdit = null;
$("schMode").innerHTML = MODES.map((m) => `<option>${m}</option>`).join("");
$("schDays").innerHTML = DAYS.map((d, i) => `<label class="day"><input type="checkbox" value="${i}">${d}</label>`).join("") +
  '<span class="muted small">(none ticked = every day)</span>';
function renderSchedule() {
  if (!SCH) return;
  $("schNow").textContent = SCH.now;
  renderSats();
  if (!$("schAction").options.length) {
    $("schAction").innerHTML = Object.entries(SCH.actions).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join("");
    $("schPreset").insertAdjacentHTML("beforeend", SCH.presets.map((p, i) => `<option value="${i}">${esc(p.name)}</option>`).join(""));
  }
  const run = SCH.running;
  $("schRunning").hidden = $("schStop").hidden = !run;
  if (run) { $("schRunning").textContent = `● Capturing: ${run.name} until ${run.until}`; $("schRunning").className = "sig-chip pic"; }
  const next = Object.fromEntries((SCH.next || []).map((n) => [n.id, n.at]));
  const clashes = SCH.conflicts || [], PRIO = ["Low", "Normal", "High"];
  const clashOf = (id) => clashes.filter((c) => c.a_id === id || c.b_id === id);
  // A timed capture that duplicates a tracked satellite is not an ordinary clash - it is doing the same job
  // blind, and winning, because it starts first and holds the radio. Say that plainly and offer the button.
  const dup = SCH.redundant || [];
  $("schClash").hidden = !clashes.length && !dup.length;
  $("schClash").innerHTML =
    (dup.length ? `<b>⚠ ${dup.length} timed capture${dup.length > 1 ? "s are" : " is"} doing a job AndySDR already does</b><ul class="small">${dup.map((x) =>
      `<li>${esc(x.text)} <button class="btn sm" data-dup="${esc(x.id)}">Switch it off</button></li>`).join("")}</ul>` : "") +
    (clashes.length ? `<b>⚠ ${clashes.length} overlapping capture${clashes.length > 1 ? "s" : ""}</b> <span class="muted small">– only one capture can run at a time, so the radio does what it says here:</span><ul class="small">${clashes.map((c) => `<li>${esc(c.text)}</li>`).join("")}</ul>` : "");
  $("schClash").querySelectorAll("button[data-dup]").forEach((b) => (b.onclick = () => {
    const j = (SCH.jobs || []).find((x) => x.id === b.dataset.dup);
    if (j) { send({ cmd: "schedule_save", job: { ...j, enabled: false } }); toast(`"${j.name}" switched off – the satellite is still tracked`); }
  }));
  $("schTable").querySelector("tbody").innerHTML = SCH.jobs.map((j) => `<tr data-id="${esc(j.id)}" class="${run && run.id === j.id ? "playing" : ""}">
    <td><input type="checkbox" data-act="en" ${j.enabled ? "checked" : ""}></td>
    <td>${esc(j.start)} ${j.date ? "on " + esc(j.date) : j.days.length ? j.days.map((d) => DAYS[d]).join(" ") : "daily"}</td>
    <td>${j.enabled && (clashOf(j.id).length || dup.some((x) => x.id === j.id)) ? `<span class="warnmark" title="${esc([...dup.filter((x) => x.id === j.id).map((x) => x.text), ...clashOf(j.id).map((c) => c.text)].join("\n"))}">⚠</span> ` : ""}${esc(j.name)}</td><td class="f" data-act="tune">${fmtMHz(j.freq, j.freq < 3e7 ? 4 : 4)}</td><td>${j.mode}</td>
    <td>${esc(SCH.actions[j.action] || j.action)}</td><td>${j.duration} min</td><td>${PRIO[j.priority == null ? 1 : j.priority]}</td><td class="muted">${j.enabled ? esc(next[j.id] || "–") : "off"}</td>
    <td><button class="btn sm" data-act="run">▶ Now</button> <button class="btn sm" data-act="edit">Edit</button> <button class="btn sm danger" data-act="del">✕</button></td></tr>`).join("") ||
    '<tr><td colspan="10" class="muted">No captures yet. Pick a station from Quick pick, set the start time and length, then Add capture.</td></tr>';
  $("schTable").querySelectorAll("tr[data-id]").forEach((tr) => {
    const j = SCH.jobs.find((x) => x.id === tr.dataset.id);
    tr.querySelector("[data-act=en]").onchange = (e) => send({ cmd: "schedule_save", job: { ...j, enabled: e.target.checked } });
    tr.querySelector("[data-act=run]").onclick = () => send({ cmd: "schedule_run", id: j.id });
    tr.querySelector("[data-act=del]").onclick = () => { if (confirm(`Delete "${j.name}"?`)) send({ cmd: "schedule_delete", id: j.id }); };
    tr.querySelector("[data-act=tune]").onclick = () => send({ cmd: "tune", freq: j.freq, mode: j.mode });
    tr.querySelector("[data-act=edit]").onclick = () => { fillSchForm(j); $("schAddBox").open = true; $("schAddBox").scrollIntoView({ behavior: "smooth", block: "center" }); };
  });
}
/* ======================================================= FT8 / FT4 */
const FT8 = { msgs: [], unseen: 0, sort: "" };
const FT8_BANDS = [["160 m", 1840000], ["80 m", 3573000], ["60 m", 5357000], ["40 m", 7074000], ["30 m", 10136000], ["20 m", 14074000], ["17 m", 18100000],
  ["15 m", 21074000], ["12 m", 24915000], ["10 m", 28074000], ["6 m", 50313000], ["6 m DX", 50323000], ["4 m", 70154000], ["2 m", 144174000]];
$("ft8Band").insertAdjacentHTML("beforeend", FT8_BANDS.map((b, i) => `<option value="${b[1]}">${b[0]} – ${(b[1] / 1e6).toFixed(3)} MHz</option>`).join(""));
function onFt8(m) {
  FT8.msgs.push(m); if (FT8.msgs.length > 300) FT8.msgs.shift();
  if (!$("tab-ft8").classList.contains("active")) { FT8.unseen++; const b = $("ft8Badge"); b.hidden = false; b.textContent = FT8.unseen; }
  renderFt8();
}
function ft8SortHead() {
  const th = $("ft8DistTh"), ar = $("ft8DistArrow"); if (!th || !ar) return;
  th.classList.toggle("on", !!FT8.sort);
  ar.textContent = FT8.sort === "far" ? "▼ furthest first" : FT8.sort === "near" ? "▲ closest first" : "⇅";
  th.setAttribute("aria-sort", FT8.sort === "far" ? "descending" : FT8.sort === "near" ? "ascending" : "none");
}
function ft8SortClick() { FT8.sort = FT8.sort === "" ? "far" : FT8.sort === "far" ? "near" : ""; renderFt8(); }
function renderFt8() {
  const run = S && (S.decoder === "ft8" || S.decoder === "wspr");
  $("ft8Stat").textContent = run ? `running · ${(S.decoder === "wspr" ? "WSPR" : (S.decoder_sub || "ft8")).toUpperCase()} · ${FT8.msgs.length} messages` : `stopped · ${FT8.msgs.length} messages kept`;
  if (!$("tab-ft8").classList.contains("active")) return;
  const cq = $("ft8Cq").checked;
  const rows = FT8.msgs.filter((m) => !cq || m.cq).slice().reverse();      // newest first
  if (FT8.sort) rows.sort((a, b) => {                                        // Distance header: furthest / closest first (no distance = last)
    const ka = a.km, kb = b.km;
    if (ka == null && kb == null) return 0; if (ka == null) return 1; if (kb == null) return -1;
    return FT8.sort === "far" ? kb - ka : ka - kb;
  });
  ft8SortHead();
  $("ft8Table").querySelector("tbody").innerHTML = rows.map((m) =>
    `<tr class="${m.cq ? "cq" : ""}"><td class="mono">${esc(m.utc || m.slot)}</td><td>${esc(m.proto || "FT8")}</td><td class="num">${m.score}</td><td class="num">${m.dt}</td>
     <td class="num">${m.hz}</td><td class="mono">${m.rf ? (m.rf / 1e6).toFixed(4) : "–"}</td><td>${esc(m.text)}</td><td class="mono ft8call" title="Click for details">${esc(m.call)}</td><td class="mono">${esc(m.grid)}</td><td>${esc(m.country || "")}</td><td class="num" title="${m.bearing != null ? "bearing " + m.bearing + "°" : ""}">${m.km != null ? m.km.toLocaleString() + " km" + (m.bearing != null ? " " + ["N","NE","E","SE","S","SW","W","NW"][Math.round(m.bearing / 45) % 8] : "") : ""}</td></tr>`).join("") ||
    `<tr><td colspan="11" class="muted">${run ? "Waiting for the end of the current time slot …" : "Not running. Pick a band and press ▶ FT8, or just tune a dial frequency such as 14.074 MHz."}</td></tr>`;
  ft8MapDraw();
  if (FT8MAP.sel) ft8Info();
}
/* ---- FT8 world map: every station heard in the last hour, from its grid square, with a line from you */
function gridLL(g) {
  g = (g || "").toUpperCase();
  if (!/^[A-R]{2}[0-9]{2}([A-X]{2})?$/.test(g)) return null;
  let lon = (g.charCodeAt(0) - 65) * 20 - 180 + +g[2] * 2, lat = (g.charCodeAt(1) - 65) * 10 - 90 + +g[3];
  if (g.length === 6) { lon += (g.charCodeAt(4) - 65) / 12 + 1 / 24; lat += (g.charCodeAt(5) - 65) / 24 + 1 / 48; } else { lon += 1; lat += 0.5; }
  return [lat, lon];
}
const FT8MAP = { tiles: new Map(), hit: [], z: null, cx: 0, cy: 0, user: false, sel: "" };
function ft8Fit(w, h) {
  const t = adsMy(75, 0), bt = adsMy(-60, 0);
  FT8MAP.z = Math.log2(Math.min(w / 256, h / (bt - t))); FT8MAP.z0 = FT8MAP.z;
  FT8MAP.cx = 128; FT8MAP.cy = (t + bt) / 2; FT8MAP.user = false;
}
function ft8MapDraw() {
  const c = $("ft8Map"); if (!c || !$("tab-ft8").classList.contains("active")) return;
  const r = c.parentElement.getBoundingClientRect(), dpr = window.devicePixelRatio || 1;
  const w = Math.max(300, Math.round(r.width)), h = Math.max(200, Math.round(r.height));
  if (c.width !== Math.round(w * dpr) || c.height !== Math.round(h * dpr)) { c.width = Math.round(w * dpr); c.height = Math.round(h * dpr); if (!FT8MAP.user) FT8MAP.z = null; }
  if (FT8MAP.z == null) ft8Fit(w, h);
  FT8MAP.w = w; FT8MAP.h = h;
  const ctx = c.getContext("2d"); ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  const z = FT8MAP.z, k = 2 ** z;
  const P = (lat, lon) => [(adsMx(lon, 0) - FT8MAP.cx) * k + w / 2, (adsMy(lat, 0) - FT8MAP.cy) * k + h / 2];
  ctx.fillStyle = "#1c2530"; ctx.fillRect(0, 0, w, h);
  const zi = Math.max(1, Math.min(10, Math.ceil(z))), n = 2 ** zi, ts = 256 * 2 ** (z - zi);
  const x0 = (0 - FT8MAP.cx) * k + w / 2, y0w = (0 - FT8MAP.cy) * k + h / 2;
  const txa = Math.max(0, Math.floor(-x0 / ts)), txb = Math.min(n - 1, Math.floor((w - x0) / ts));
  const tya = Math.max(0, Math.floor(-y0w / ts)), tyb = Math.min(n - 1, Math.floor((h - y0w) / ts));
  ctx.save(); if ("filter" in ctx) ctx.filter = "invert(1) hue-rotate(180deg) brightness(.9) saturate(.5)";
  for (let tx = txa; tx <= txb; tx++) for (let ty = tya; ty <= tyb; ty++) {
    const key = `${zi}/${tx}/${ty}`; let im = FT8MAP.tiles.get(key);
    if (!im) { im = new Image(); im.src = `https://tile.openstreetmap.org/${key}.png`; im._ok = false; im.onload = () => { im._ok = true; ft8MapDraw(); }; FT8MAP.tiles.set(key, im); if (FT8MAP.tiles.size > 600) FT8MAP.tiles.delete(FT8MAP.tiles.keys().next().value); }
    if (im._ok) ctx.drawImage(im, Math.round(x0 + tx * ts), Math.round(y0w + ty * ts), Math.ceil(ts) + 1, Math.ceil(ts) + 1);
  }
  ctx.restore();
  ctx.fillStyle = "rgba(0,0,0,.55)"; ctx.fillRect(w - 168, h - 17, 168, 17); ctx.fillStyle = "#cfd6df"; ctx.font = "10px sans-serif"; ctx.textAlign = "right"; ctx.fillText("© OpenStreetMap contributors", w - 5, h - 5);
  // stations: latest per callsign within the hour
  const grids = {}, now = Date.now() / 1000, st = new Map();
  for (const m of FT8.msgs) if (m.call && m.grid && m.grid !== "RR73") grids[m.call] = m.grid;
  for (const m of FT8.msgs) { const g = m.grid || grids[m.call]; if (!m.call || !g) continue; if (m.ts && now - m.ts > 3600) continue; st.set(m.call, { call: m.call, g, cq: m.cq, km: m.km, country: m.country }); }
  const home = adsRef(); let hx = null, hy = null;
  if (home) [hx, hy] = P(home[0], home[1]);
  // stations in the same grid square share one point: spread them round it so each can be seen and clicked
  const pts = [];
  for (const s of st.values()) { const ll = gridLL(s.g); if (ll) { const [x, y] = P(ll[0], ll[1]); pts.push({ s, x, y, ax: x, ay: y }); } }
  const groups = [];
  for (const p of pts) { const g = groups.find((q) => Math.hypot(q[0].ax - p.ax, q[0].ay - p.ay) < 6); g ? g.push(p) : groups.push([p]); }
  for (const g of groups) if (g.length > 1) {
    const rad = 9 + g.length * 1.6;
    g.forEach((p, i) => { const a = (2 * Math.PI * i) / g.length - Math.PI / 2; p.x = p.ax + rad * Math.cos(a); p.y = p.ay + rad * Math.sin(a); });
  }
  FT8MAP.hit = []; let far = null; const boxes = [];
  for (const p of pts) if (home) { ctx.strokeStyle = p.s.cq ? "rgba(90,200,255,.35)" : "rgba(160,200,160,.25)"; ctx.lineWidth = 1; ctx.beginPath(); ctx.moveTo(hx, hy); ctx.lineTo(p.ax, p.ay); ctx.stroke(); }
  for (const p of pts) {
    const s = p.s, selc = s.call === FT8MAP.sel;
    if (p.x !== p.ax) { ctx.strokeStyle = "rgba(230,237,243,.35)"; ctx.beginPath(); ctx.moveTo(p.ax, p.ay); ctx.lineTo(p.x, p.y); ctx.stroke(); }
    ctx.fillStyle = selc ? "#ffd84d" : s.cq ? "#5ac8ff" : "#9fe27a"; ctx.beginPath(); ctx.arc(p.x, p.y, selc ? 5.5 : 3.5, 0, 7); ctx.fill();
    ctx.font = "10px sans-serif"; ctx.textAlign = "left";
    const bw = ctx.measureText(s.call).width + 2, b = [p.x + 5, p.y - 13, bw, 11];
    if (selc || !boxes.some((o) => b[0] < o[0] + o[2] && o[0] < b[0] + b[2] && b[1] < o[1] + o[3] && o[1] < b[1] + b[3])) {
      boxes.push(b); ctx.fillStyle = selc ? "#ffd84d" : "#e6edf3"; ctx.fillText(s.call, p.x + 5, p.y - 4);
    }
    FT8MAP.hit.push([p.x, p.y, s]); if (s.km != null && (!far || s.km > far.km)) far = s;
  }
  if (home) { ctx.fillStyle = "#4ddb7a"; ctx.beginPath(); ctx.arc(hx, hy, 5, 0, 7); ctx.fill(); ctx.strokeStyle = "#0b0e12"; ctx.lineWidth = 1.5; ctx.stroke(); }
  $("ft8MapInfo").textContent = `${st.size} stations in the last hour` + (far ? ` · furthest ${far.call} (${far.country || "?"}) ${far.km.toLocaleString()} km` : "") + (home ? "" : " · set My position on the ADS-B tab for lines from you");
}
function ft8Zoom(dz, mx, my) {
  if (FT8MAP.z == null) return;
  const w = FT8MAP.w, h = FT8MAP.h; mx = mx == null ? w / 2 : mx; my = my == null ? h / 2 : my;
  const k = 2 ** FT8MAP.z, wx = FT8MAP.cx + (mx - w / 2) / k, wy = FT8MAP.cy + (my - h / 2) / k;
  FT8MAP.z = Math.max(FT8MAP.z0, Math.min(FT8MAP.z0 + 9, FT8MAP.z + dz)); const k2 = 2 ** FT8MAP.z;
  FT8MAP.cx = wx - (mx - w / 2) / k2; FT8MAP.cy = wy - (my - h / 2) / k2; FT8MAP.user = FT8MAP.z > FT8MAP.z0 + 0.01;
  if (!FT8MAP.user) ft8Fit(w, h);
  ft8MapDraw();
}
(() => {
  const c = $("ft8Map"); let drag = null;
  const at = (e) => { const r = c.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
  c.addEventListener("wheel", (e) => { e.preventDefault(); const [x, y] = at(e); ft8Zoom(e.deltaY < 0 ? 0.5 : -0.5, x, y); }, { passive: false });
  c.addEventListener("mousedown", (e) => { const [x, y] = at(e); drag = { x, y, cx: FT8MAP.cx, cy: FT8MAP.cy, moved: false }; c.style.cursor = "grabbing"; });
  window.addEventListener("mouseup", (e) => {
    if (!drag) return; c.style.cursor = "grab"; const d = drag; drag = null;
    if (!d.moved) { const [x, y] = at(e); const hh = FT8MAP.hit.map((p) => [Math.hypot(p[0] - x, p[1] - y), p]).filter((q) => q[0] < 9).sort((a, b) => a[0] - b[0])[0]; if (hh) ft8Select(hh[1][2].call); }
  });
  c.addEventListener("mousemove", (e) => {
    const [x, y] = at(e);
    if (drag) {
      if (Math.hypot(x - drag.x, y - drag.y) > 4) drag.moved = true;
      if (drag.moved && FT8MAP.z != null) { const k = 2 ** FT8MAP.z; FT8MAP.cx = drag.cx - (x - drag.x) / k; FT8MAP.cy = drag.cy - (y - drag.y) / k; FT8MAP.user = true; ft8MapDraw(); }
      return;
    }
    const h = FT8MAP.hit.find((p) => Math.hypot(p[0] - x, p[1] - y) < 7);
    c.title = h ? `${h[2].call} · ${h[2].g}${h[2].country ? " · " + h[2].country : ""}${h[2].km != null ? " · " + h[2].km.toLocaleString() + " km" : ""} – click for details` : "";
  });
  c.addEventListener("dblclick", (e) => { const [x, y] = at(e); ft8Zoom(1.5, x, y); });
  $("ft8ZoomIn").onclick = () => ft8Zoom(1); $("ft8ZoomOut").onclick = () => ft8Zoom(-1);
  $("ft8ZoomFit").onclick = () => { FT8MAP.z = null; ft8MapDraw(); };
  $("ft8DistTh").addEventListener("click", ft8SortClick);
  $("ft8DistTh").addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); ft8SortClick(); } });
  $("ft8Table").addEventListener("click", (e) => { const td = e.target.closest("td.ft8call"); if (td && td.textContent) ft8Select(td.textContent.trim()); });
})();
const FT8_DIR = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"];
function ft8BandOf(rf) {
  if (!rf) return "";
  const b = FT8_BANDS.filter((x) => rf >= x[1] - 500 && rf <= x[1] + 4000)[0]
    || FT8_BANDS.filter((x) => WSPR_FOR[x[1]] && rf >= WSPR_FOR[x[1]] && rf <= WSPR_FOR[x[1]] + 3000)[0];
  return b ? b[0] : (rf / 1e6).toFixed(3) + " MHz";
}
function ft8Select(call) {
  FT8MAP.sel = call; ft8Info(); ft8MapDraw();
}
function ft8Info() {
  const call = FT8MAP.sel, el = $("ft8Info"); if (!call || !el) return;
  const mine = FT8.msgs.filter((m) => m.call === call);
  const about = FT8.msgs.filter((m) => m.call !== call && (" " + m.text + " ").includes(" " + call + " "));
  if (!mine.length) { el.innerHTML = `<h3>${esc(call)}</h3><div class="muted small">No messages from this station are kept any more.</div>`; return; }
  const last = mine[mine.length - 1], first = mine[0];
  const g = [...mine].reverse().find((m) => m.grid && m.grid !== "RR73") || {};
  const bands = [...new Set(mine.map((m) => ft8BandOf(m.rf)).filter(Boolean))];
  const modes = [...new Set(mine.map((m) => m.proto || "FT8"))];
  const best = Math.max(...mine.map((m) => +m.score || 0));
  const calling = [...new Set(mine.map((m) => (m.text || "").split(/\s+/)).filter((w) => w.length >= 3 && w[0] !== "CQ" && w[0] !== call && /\d/.test(w[0]) && /[A-Z]/.test(w[0])).map((w) => w[0]))];
  const heardBy = [...new Set(about.map((m) => m.call).filter(Boolean))];
  const reps = mine.map((m) => (m.text || "").match(/\s(R?[+-]\d{2})$/)).filter(Boolean).map((x) => x[1]);
  const t = (m) => esc(m.utc || m.slot || "");
  const enc = encodeURIComponent(call.split("/")[0].length >= 3 ? call : call);
  const kv = [
    ["Country", esc(last.country || g.country || "–")],
    ["Locator", esc(g.grid || "not sent")],
    ["Distance", g.km != null ? `${g.km.toLocaleString()} km ${g.bearing != null ? FT8_DIR[Math.round(g.bearing / 45) % 8] + " (" + g.bearing + "°)" : ""}` : "–"],
    ["Heard", `${mine.length} message${mine.length > 1 ? "s" : ""} · ${t(first)} – ${t(last)} UTC`],
    ["Band / mode", `${esc(bands.join(", ") || "–")} · ${esc(modes.join(", "))}`],
    ["Best sync", String(best)],
    ["Calling CQ", mine.some((m) => m.cq) ? "yes – looking for contacts" : "no"],
    ["In contact with", calling.length ? calling.map((c) => `<a href="#" data-c="${esc(c)}">${esc(c)}</a>`).join(", ") : "–"],
    ["Reports sent", reps.length ? esc(reps.slice(-4).join(", ")) + " dB" : "–"],
    ["Answered by", heardBy.length ? heardBy.slice(0, 8).map((c) => `<a href="#" data-c="${esc(c)}">${esc(c)}</a>`).join(", ") : "–"]];
  el.innerHTML = `<h3>${esc(call)}</h3><div class="muted small">${esc(last.country || "")}${g.km != null ? " · " + g.km.toLocaleString() + " km" : ""}</div>
    <div class="kv">${kv.map(([a, b]) => `<span>${a}</span><span>${b}</span>`).join("")}</div>
    <div class="small"><b>Last messages</b></div><div class="msgs">${mine.slice(-8).reverse().map((m) => `${t(m)} ${esc(m.text)}`).join("<br>")}</div>
    <div class="small" style="margin-top:10px"><b>More about this operator</b> <span class="muted">(opens in your browser)</span><br>
      <a href="https://www.qrz.com/db/${enc}" target="_blank" rel="noopener">QRZ.com profile</a> – name, location and often their station and transceiver, if they have filled it in (free QRZ login needed)<br>
      <a href="https://pskreporter.info/pskmap.html?callsign=${enc}" target="_blank" rel="noopener">PSKReporter</a> – who else is hearing them right now</div>`;
  el.querySelectorAll("a[data-c]").forEach((a) => (a.onclick = (e) => { e.preventDefault(); ft8Select(a.dataset.c); }));
}
window.addEventListener("resize", () => ft8MapDraw());
$("ft8Cq").onchange = renderFt8;
if ($("setOpenSched")) $("setOpenSched").onclick = () => showTab("sch");
if ($("setAfterJob")) {
  $("setAfterJob").onchange = () => send({ cmd: "settings", values: { after_job: $("setAfterJob").value } });
  $("setStationsFolder").onchange = () => send({ cmd: "settings", values: { stations_folder: $("setStationsFolder").value.trim() } });
  $("setStationsFolderReset").onclick = () => { $("setStationsFolder").value = ""; send({ cmd: "settings", values: { stations_folder: "" } }); };
  $("setParkFreq").onchange = () => { const v = parseFloat($("setParkFreq").value); if (v > 0) send({ cmd: "settings", values: { park_freq: Math.round(v * 1e6) } }); };
}
$("ft8Clear").onclick = () => { FT8.msgs = []; renderFt8(); };
$("ft8Stop").onclick = () => send({ cmd: "decoder", id: "", sub: "auto" });
const ft8Go = (sub) => { const f = +$("ft8Band").value; if (f) send({ cmd: "tune", freq: sub === "ft4" ? (FT4_FOR[f] || f) : f, mode: "USB" }); setTimeout(() => send({ cmd: "decoder", id: "ft8", sub }), 400); };
const FT4_FOR = { 3573000: 3575000, 7074000: 7047500, 10136000: 10140000, 14074000: 14080000, 18100000: 18104000, 21074000: 21140000, 24915000: 24919000, 28074000: 28180000, 50313000: 50318000, 144174000: 144170000 };
$("ft8Start").onclick = () => ft8Go("ft8");
/* WSPR: each band's dial frequency, keyed by the FT8 dial in the band box */
const WSPR_FOR = { 1840000: 1836600, 3573000: 3568600, 5357000: 5364700, 7074000: 7038600, 10136000: 10138700, 14074000: 14095600,
  18100000: 18104600, 21074000: 21094600, 24915000: 24924600, 28074000: 28124600, 50313000: 50293000, 50323000: 50293000, 144174000: 144489000 };
$("ft8StartW").onclick = () => {
  const f = WSPR_FOR[+$("ft8Band").value] || 14095600;
  send({ cmd: "tune", freq: f, mode: "USB" }); setTimeout(() => send({ cmd: "decoder", id: "wspr", sub: "auto" }), 400);
};
/* ---- Propagation: stations heard per band and hour */
const PROP = { d: null, day: "" };
function propAsk() { send({ cmd: "prop", days: 7 }); }
setInterval(() => { if ($("tab-ft8").classList.contains("active")) propAsk(); }, 120000);
$("propRefresh").onclick = propAsk;
$("propDay").onchange = () => { PROP.day = $("propDay").value; PROP.user = PROP.day !== (PROP.d.days || []).slice(-1)[0]; renderProp(PROP.d); };
function renderProp(d) {
  if (!d) return; PROP.d = d;
  const days = d.days || [];
  if (!days.length) return;
  if (!PROP.user || !PROP.day || !days.includes(PROP.day)) PROP.day = days[days.length - 1];   // follow today unless an older day was picked
  $("propDay").innerHTML = days.slice().reverse().map((x) => `<option ${x === PROP.day ? "selected" : ""}>${x}</option>`).join("");
  const g = d.grid[PROP.day] || {}, hours = [...Array(24).keys()].map((h) => String(h).padStart(2, "0"));
  const used = d.bands.filter((b) => hours.some((h) => g[h] && g[h][b]));
  if (!used.length) { $("propGrid").innerHTML = `<span class="muted small">Nothing heard on ${esc(PROP.day)}.</span>`; return; }
  const max = Math.max(1, ...used.flatMap((b) => hours.map((h) => (g[h] && g[h][b] ? g[h][b].n : 0))));
  const today = new Date().toISOString().slice(0, 10), nowH = String(new Date().getUTCHours()).padStart(2, "0");
  const cell = (b, h) => {
    const c = g[h] && g[h][b];
    if (!c) return `<td class="c${PROP.day === today && h === nowH ? " now" : ""}"></td>`;
    const k = Math.log(1 + c.n) / Math.log(1 + max);                   // 0..1, log so one station still shows
    const bg = `hsl(${200 - 70 * k}, ${45 + 35 * k}%, ${16 + 34 * k}%)`;   // dark blue -> bright green
    const modes = Object.entries(c.modes || {}).map(([m, n]) => `${m} ${n}`).join(", ");
    const tip = `${b} ${h}:00–${h}:59 UTC: ${c.n} station${c.n > 1 ? "s" : ""}${c.far ? ` · furthest ${c.farcall} ${c.far.toLocaleString()} km` : ""}${modes ? ` · ${modes} decodes` : ""}`;
    return `<td class="c${PROP.day === today && h === nowH ? " now" : ""}" style="background:${bg}" title="${esc(tip)}">${c.n}</td>`;
  };
  $("propGrid").innerHTML = `<table><tr><th></th>${hours.map((h) => `<th>${h}</th>`).join("")}</tr>`
    + used.slice().reverse().map((b) => `<tr><td class="b">${b}</td>${hours.map((h) => cell(b, h)).join("")}</tr>`).join("") + "</table>";
}
$("ft8Start4").onclick = () => ft8Go("ft4");

/* ---- notes on passes: a small pencil on each pass in the report (which way the antenna pointed, what you changed) */
const passNoteHtml = (r) => `${r.user_note ? `<div class="pn-text small muted" title="Your note on this pass">📝 ${esc(r.user_note)}</div>` : ""}`
  + `<button class="pn-btn" data-pn="${esc(r.key || "")}" data-rx="${r.rx || ""}" data-note="${esc(r.user_note || "")}" title="${r.user_note ? "Change the note on this pass" : "Add a note to this pass – for example which way the antenna was pointing"}">✎</button>`;
function bindPassNotes(tbody, redraw) {
  tbody.onclick = (e) => {
    const b = e.target.closest(".pn-btn"); if (!b || !tbody.contains(b)) return;
    const wrap = document.createElement("span");
    wrap.innerHTML = `<input class="inp pn-in" maxlength="200" placeholder="e.g. antenna turned 20° east" value="${esc(b.dataset.note || "")}">`;
    const inp = wrap.firstChild;
    let done = false;
    const finish = (save) => {
      if (done) return; done = true;
      if (save) send({ cmd: "pass_note", key: b.dataset.pn, rx: b.dataset.rx, text: inp.value });
      inp.blur();                                     // so the report may be redrawn (with the new note)
      if (!save) redraw();
    };
    inp.onkeydown = (ev) => { if (ev.key === "Enter") finish(true); else if (ev.key === "Escape") finish(false); };
    inp.onblur = () => finish(true);
    b.replaceWith(inp); inp.focus(); inp.select();
  };
}

/* ---- antenna map: signal strength against where the satellite was in the sky */
function amAsk() { send({ cmd: "antenna_map", rx: $("amRx").value, n: +$("amN").value }); }
function renderAntennaMap(d) {
  const cv = $("amCv"), g = cv.getContext("2d"), W = cv.width, R = W / 2 - 22, cx = W / 2, cy = W / 2;
  const css = getComputedStyle(document.body), fg = css.getPropertyValue("--fg").trim() || "#cfd8e3", line = "rgba(150,160,175,.45)";
  g.clearRect(0, 0, W, W);
  g.strokeStyle = line; g.fillStyle = fg; g.font = "12px sans-serif"; g.textAlign = "center"; g.textBaseline = "middle";
  [0, 30, 60].forEach((el) => { g.beginPath(); g.arc(cx, cy, R * (90 - el) / 90, 0, 7); g.stroke(); });
  g.beginPath(); g.moveTo(cx - R, cy); g.lineTo(cx + R, cy); g.moveTo(cx, cy - R); g.lineTo(cx, cy + R); g.stroke();
  [["N", 0], ["E", 90], ["S", 180], ["W", 270]].forEach(([t, a]) => { const r = R + 13, x = cx + r * Math.sin(a * Math.PI / 180), y = cy - r * Math.cos(a * Math.PI / 180); g.fillText(t, x, y); });
  const pts = (d && d.points) || [];
  $("amMsg").textContent = !d || !d.passes ? "No pass with a recorded track yet – the next pass will start one." : `${d.passes} pass${d.passes === 1 ? "" : "es"}, ${pts.length} points`;
  $("amSum").innerHTML = d && d.text ? `<b>${esc(d.text)}</b>` : (d && d.passes ? "A few more passes are needed to compare directions." : "");
  if (!pts.length) return;
  const vs = pts.map((p) => p[2]).sort((a, b) => a - b), lo = vs[Math.floor(vs.length * 0.05)], hi = vs[Math.floor(vs.length * 0.95)] || lo + 1, span = Math.max(1, hi - lo);
  pts.forEach(([az, el, v]) => {
    const t = Math.max(0, Math.min(1, (v - lo) / span)), r = R * (90 - el) / 90, a = az * Math.PI / 180;
    g.fillStyle = `hsl(${Math.round(t * 120)},75%,50%)`;
    g.beginPath(); g.arc(cx + r * Math.sin(a), cy - r * Math.cos(a), 3.4, 0, 7); g.fill();
  });
}
$("amRx").onchange = amAsk; $("amN").onchange = amAsk;
$("amBox").addEventListener("toggle", () => { if ($("amBox").open) amAsk(); });

/* ---- satellite auto-capture */
const fmtLocal = (t) => new Date(t * 1000).toLocaleString([], { weekday: "short", day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
const azName = (a) => ["N", "NE", "E", "SE", "S", "SW", "W", "NW"][Math.round(a / 45) % 8];
let SAT_ALL = false, SAT_SHOW_REMOVED = false;
const SAT_OPEN = new Set();          // satellites whose Options are open
$("satMore").onclick = () => { SAT_ALL = !SAT_ALL; renderSats(); };
// Of the frames the satellite sent while it was in reach, how many arrived - and, when it could be worked out,
// the weakest signal that was still producing them. That last figure is the one worth collecting: it is the real
// threshold for this receiver and this aerial, measured rather than guessed at from whether pictures came out.
// A pass is the one time the true frequency of a signal is known in advance, so it is the one time a receiver can
// be checked against something rather than against itself.
function freqCheckHtml(r) {
  const f = r.freq_check;
  if (!f || f.verdict === "good" || f.verdict === "unsteady") return "";
  const cls = f.verdict === "oscillator" ? "warn" : "muted";
  const what = f.verdict === "oscillator"
    ? `crystal ${f.ppm > 0 ? "fast" : "slow"} by ${Math.abs(f.ppm).toFixed(1)} ppm`
    : "orbit data, not the receiver";
  return ` <span class="small ${cls}" title="${esc(`${f.median > 0 ? "+" : ""}${f.median} Hz across ${f.n} readings`)}">· ${esc(what)}</span>`;
}
function framesCell(r) {
  const f = r.rx_frames;
  if (!f || !f.frames) return '<span class="muted">–</span>';
  const pct = f.pct == null ? "" : `${Math.round(f.pct)}%`;
  const tip = `${f.frames} of the ${f.sent} frames the satellite sent while it was in reach` +
    (f.snr_lo == null ? " · not enough to tell when they arrived"
      : ` · arriving for ${f.secs} s, signal ${f.snr_lo} to ${f.snr_hi} dB (typically ${f.snr_med})`);
  const thr = f.snr_lo == null ? "" : ` <span class="muted small">to ${f.snr_lo} dB</span>`;
  return `<span title="${esc(tip)}">${pct}${thr}</span>`;
}
function renderSats() {
  const st = SCH && SCH.sats; if (!st) return;
  const busy = (id) => document.activeElement === $(id);
  if (!busy("satLat") && !busy("satLon")) { $("satLat").value = st.observer ? st.observer[0] : ""; $("satLon").value = st.observer ? st.observer[1] : ""; }
  const obsKey = JSON.stringify(st.observer || null);
  if (obsKey !== renderSats.obsKey) { renderSats.obsKey = obsKey; if ($("geoBox").open) geoAsk(); }
  $("satMsg").textContent = !st.have_sgp4 ? "Orbit maths library missing – reinstall AndySDR." : !st.observer ? "Enter your position (or use my location) to see passes." : st.busy ? "Downloading orbit data …" : st.error || "";
  renderSatRx();
  if ([...document.querySelectorAll("#satTable input")].some((e) => e === document.activeElement)) return;
  const gl = SCH.pass_log || [];
  if (!(document.activeElement && document.activeElement.classList.contains("pn-in")))      // do not redraw the report while a note is being typed
  $("satLog").querySelector("tbody").innerHTML = gl.length ? gl.map((r) => {
    const mode = { fixed: "fixed", auto: "learning" }[r.gain_mode] || "knob";
    const snr = r.snr == null ? "–" : `${r.snr} dB`;
    const good = r.images > 0 ? ' style="color:var(--ok,#4ddb7a)"' : "";
    return `<tr><td>${fmtLocal(r.start)}</td><td>${esc(r.name || r.sat)}${r.rx === "rx2" ? ' <span class="muted small" title="Recorded on the second receiver">· 2nd rx</span>' : r.rx === "rx3" ? ' <span class="muted small" title="Received on the discone">· discone</span>' : ""}${freqCheckHtml(r)}${passNoteHtml(r)}</td><td>${r.max_el == null ? "–" : Math.round(r.max_el) + "°"}</td>
      <td>${r.gain == null ? "AGC" : r.gain} <span class="muted small">${mode}</span></td>
      <td title="${r.samples ? r.samples + " readings" : "no signal readings"}${r.score != null ? " · distance-corrected " + r.score + " dB" : ""}">${snr}</td>
      <td${good}>${esc(r.result)}${r.stopped ? ' <span class="muted small">(cut short)</span>' : ""}</td>
      <td>${framesCell(r)}</td>
      <td title="${r.fill == null ? "No measurement for this pass" : "Scan lines with data, from the first to the last line of the picture" + (r.fill_n ? ` · ${r.fill_good} of the ${r.fill_n} pictures measured are at least half filled in` : "") + (r.merged_fill != null ? " · " + r.merged_fill + "% after merging both receivers" : "")}">${r.fill == null ? "–" : r.fill + "%"}${r.fill_n ? ` <span class="muted small">${r.fill_good}/${r.fill_n} good</span>` : ""}${r.merged_fill != null ? ` <span class="muted small">→ ${r.merged_fill}% merged</span>` : ""}</td></tr>`;
  }).join("") : `<tr><td colspan="8" class="muted">Nothing yet – each pass AndySDR records leaves a line here.</td></tr>`;
  bindPassNotes($("satLog").querySelector("tbody"), renderSats);
  const nextPass = (id) => st.passes.find((p) => p.sat === id && !p.geo);
  const removed = st.sats.filter((x) => x.hidden);
  $("satTable").innerHTML = st.sats.filter((x) => !(x.kind === "geo" && st.observer && x.el != null && !x.visible))   // satellites that never rise at your position are not listed
    .filter((x) => SAT_SHOW_REMOVED || !x.hidden).map((x) => {
    const fr = x.freqs.length > 1 ? `<select data-k="freq" title="Frequency">${x.freqs.map((f) => `<option value="${f}" ${f === x.freq ? "selected" : ""}>${(f / 1e6).toFixed(3)} MHz</option>`).join("")}</select>` : `<span class="mono">${(x.freqs[0] / 1e6).toFixed(3)} MHz</span>`;
    let note = esc(x.note);
    if (x.kind === "geo" && st.observer && x.el != null) note = (x.visible ? `<b style="color:var(--ok,#4ddb7a)">Above your horizon (${x.el}°).</b> ` : x.above_horizon ? `<b>Only ${x.el}° up – too low to track.</b> ` : `<b style="color:var(--warn,#ffb020)">Below your horizon from here (${x.el}°) – nothing to receive.</b> `) + note;
    const geo = x.kind === "geo";
    const np = nextPass(x.id);
    const next = !x.enabled ? "off" : geo ? (x.visible ? "continuous" : "") : np ? `next ${fmtLocal(np.aos)} · ${np.max_el}°` : (st.observer ? "no pass in the next 4 days" : "set your position");
    const open = SAT_OPEN.has(x.id);
    const days = (x.days || []).length ? ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"].filter((n, i) => x.days.includes(i)).join(" ") : "every day";
    if (x.hidden) return `<div class="sat" data-id="${x.id}"><div class="sat-main">
        <span class="muted"><b>${esc(x.name)}</b> – removed</span><span></span><span></span>
        <button class="btn sm" data-restore title="Put this satellite back in the list">↩ Put back</button></div></div>`;
    return `<div class="sat ${x.enabled ? "on" : ""}" data-id="${x.id}">
      <div class="sat-main">
        <label class="sat-rec"><input type="checkbox" data-k="enabled" ${x.enabled ? "checked" : ""}> <b>${esc(x.name)}</b></label>
        <span class="sat-freq">${fr}</span>
        <span class="sat-next ${x.enabled ? "" : "muted"}">${esc(next)}</span>
        ${!geo && x.action === "lrpt" && SCH.satrx && SCH.satrx.enabled ? `<label class="sat-both small" title="Tick: the main radio and the second receiver both record every pass of this satellite and the pictures are merged afterwards. Untick: the second receiver records it alone."><input type="checkbox" data-k="both" ${(x.both == null ? !!SCH.satrx.both : x.both) ? "checked" : ""}> Both receivers</label>` : ""}
        <button class="btn sm sat-opt" data-opt title="Doppler tracking, minimum elevation, days and dates">${open ? "▾" : "▸"} Options</button>
        <button class="btn sm" data-remove title="Take this satellite off the list (you can put it back with 'Show removed' below)">✕ Remove</button>
      </div>
      <div class="sat-detail" ${open ? "" : "hidden"}>
        <div class="sat-grid">
          ${geo ? "" : `<label class="small" title="Retune every 2 s to follow the Doppler shift"><input type="checkbox" data-k="track" ${x.track ? "checked" : ""}> Follow Doppler</label>`}
          <label class="small">Minimum elevation <input class="inp" data-k="min_el" type="number" min="0" max="80" value="${x.min_el}" style="width:4.5em">°</label>
          ${geo ? "" : `<div class="satdays small"><span class="muted">Days:</span>${["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"].map((n, i) => `<label><input type="checkbox" data-day="${i}" ${(x.days || []).includes(i) ? "checked" : ""}>${n}</label>`).join("")}</div>`}
          ${geo ? "" : `<div class="small"><span class="muted">Only between</span> <input class="inp" data-k="from" type="date" value="${esc(x.from)}"> – <input class="inp" data-k="to" type="date" value="${esc(x.to)}"></div>`}
        </div>
        ${geo ? "" : x.action === "lrpt" && SCH.satrx && SCH.satrx.enabled ? `<div class="sat-gain small muted">RF gain on passes: set in <b>Second receiver</b> above (used while it is plugged in; if it is not, the RF GAIN settings below apply to the main radio).</div>` : ""}
        ${geo || (x.action === "lrpt" && SCH.satrx && SCH.satrx.enabled) ? "" : (() => {
          const gm = x.gain_mode || "knob", gb = x.gain_best, rg = x.gain_range || [0, 100];
          return `<div class="sat-gain small"><span class="muted">RF gain on passes:</span>
            <select data-k="gain_mode" title="Which RF gain to use while recording this satellite">
              <option value="knob" ${gm === "knob" ? "selected" : ""}>Use the RF GAIN knob</option>
              <option value="fixed" ${gm === "fixed" ? "selected" : ""}>Fixed value</option>
              <option value="auto" ${gm === "auto" ? "selected" : ""}>Learn the best</option></select>
            ${gm === "fixed" ? `<input class="inp" data-k="gain" type="number" min="${rg[0]}" max="${rg[1]}" step="1" value="${x.gain == null ? "" : x.gain}" style="width:5em" placeholder="gain">` : ""}
            <span class="muted">${gb ? `Best so far: ${gb[0]} (score ${gb[1]} dB, ${gb[2]} pass${gb[2] === 1 ? "" : "es"})` : "No measured passes yet"}</span>
            ${gb && !(gm === "fixed" && x.gain === gb[0]) ? `<button class="btn sm" data-usebest="${gb[0]}">Use ${gb[0]}</button>` : ""}</div>`;
        })()}
        <div class="small muted" style="margin-top:6px">Orbit data: ${x.tle_age_h == null ? "not downloaded" : x.tle_age_h + " h old"}${geo ? "" : " · recording on: " + days}</div>
        <div class="small sat-note">${note}</div>
      </div>
    </div>`;
  }).join("") + (removed.length ? `<div class="small" style="margin-top:8px"><button class="btn sm" id="satShowRemoved">${SAT_SHOW_REMOVED ? "Hide removed" : `Show removed (${removed.length})`}</button></div>` : "");
  if ($("satShowRemoved")) $("satShowRemoved").onclick = () => { SAT_SHOW_REMOVED = !SAT_SHOW_REMOVED; renderSats(); };
  $("satTable").querySelectorAll(".sat [data-remove]").forEach((el) => {
    el.onclick = () => send({ cmd: "sat_cfg", id: el.closest(".sat").dataset.id, hidden: true, enabled: false });
  });
  $("satTable").querySelectorAll(".sat [data-restore]").forEach((el) => {
    el.onclick = () => send({ cmd: "sat_cfg", id: el.closest(".sat").dataset.id, hidden: false });
  });
  $("satTable").querySelectorAll(".sat [data-opt]").forEach((el) => {
    el.onclick = () => {
      const box = el.closest(".sat"), d = box.querySelector(".sat-detail"), id = box.dataset.id;
      d.hidden = !d.hidden;
      if (d.hidden) SAT_OPEN.delete(id); else SAT_OPEN.add(id);
      el.textContent = (d.hidden ? "▸" : "▾") + " Options";
    };
  });
  $("satTable").querySelectorAll(".sat [data-usebest]").forEach((el) => {
    el.onclick = () => send({ cmd: "sat_cfg", id: el.closest(".sat").dataset.id, gain_mode: "fixed", gain: +el.dataset.usebest });
  });
  $("satTable").querySelectorAll(".sat [data-day]").forEach((el) => {
    el.onchange = () => {
      const box = el.closest(".sat");
      send({ cmd: "sat_cfg", id: box.dataset.id, days: [...box.querySelectorAll("[data-day]:checked")].map((c) => +c.dataset.day) });
    };
  });
  $("satTable").querySelectorAll(".sat [data-k]").forEach((el) => {
    el.onchange = () => {
      const k = el.dataset.k, id = el.closest(".sat").dataset.id;
      send({ cmd: "sat_cfg", id, [k]: el.type === "checkbox" ? el.checked : el.value });
    };
  });
  const dayName = (t) => new Date(t * 1000).toLocaleDateString([], { weekday: "long", day: "2-digit", month: "short" });
  const hm = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  let lastDay = "", rows = "";
  const SHOW = 8, more = !SAT_ALL && st.passes.length > SHOW;
  $("satMore").hidden = st.passes.length <= SHOW;
  $("satMore").textContent = SAT_ALL ? "Show fewer" : `Show all ${st.passes.length} passes`;
  $("satPosHint").hidden = !!st.observer;                                  // no position yet: say where to set it
  for (const p of (more ? st.passes.slice(0, SHOW) : st.passes)) {
    const d = p.geo ? "Now" : dayName(p.aos);
    if (d !== lastDay) { lastDay = d; rows += `<tr class="dayrow"><td colspan="7"><b>${esc(d)}</b></td></tr>`; }
    rows += `<tr><td>${esc(p.name)}</td><td>${p.geo ? "now (continuous)" : hm(p.aos)}</td><td>${hm(p.los)}</td>
      <td>${p.max_el}°</td><td>${p.geo ? "–" : azName(p.az)}</td><td>${(p.freq / 1e6).toFixed(3)}${p.track ? " ± Doppler" : ""}</td>
      <td>${p.state === "recording" ? '<b style="color:var(--ok,#4ddb7a)">● recording</b>' : "scheduled"}</td></tr>`;
  }
  $("satPasses").querySelector("tbody").innerHTML = rows ||
    `<tr><td colspan="7" class="muted">${st.observer ? "Tick Record on a satellite above – every pass for the next 4 days appears here, grouped by day, and is recorded automatically." : "Set your position first."}</td></tr>`;
}
function renderSatRx() {
  const x = SCH && SCH.satrx, el = $("satRx"); if (!x || !el) return;
  const state = !x.enabled ? "off" : x.busy ? `recording${x.snr != null ? " · signal " + x.snr + " dB" : ""}` : x.ready ? "ready" : "not found";
  $("satRxSum").textContent = "· " + state;
  if (el.contains(document.activeElement) && document.activeElement.tagName !== "BUTTON") return;
  const dv = x.devices || [];
  el.innerHTML = `
    <div class="row wrapline"><label><input type="checkbox" data-sk="enabled" ${x.enabled ? "checked" : ""}> <b>Use a second receiver for Meteor-M passes (137 MHz)</b></label></div>
    <div class="row wrapline">
      <label>Receiver <select data-sk="device"><option value="">Automatic (first free RTL-SDR)</option>
        ${dv.map((d) => `<option value="${esc(d.key)}" ${d.key === x.device ? "selected" : ""}>${esc(d.label)}</option>`).join("")}
        ${x.device && !dv.some((d) => d.key === x.device) ? `<option value="${esc(x.device)}" selected>${esc(x.device)} (not plugged in)</option>` : ""}</select></label>
      <button class="btn sm" data-sact="refresh" title="Look for dongles again">⟳ Find</button>
      <button class="btn sm" data-sact="check" title="Open the receiver for a moment and check it works">Check it</button>
    </div>
    <div class="row wrapline">
      <label>RF gain <input class="inp" data-sk="gain" type="number" min="${x.gain_min}" max="${x.gain_max}" step="1" value="${x.gain}" style="width:5em"> dB</label>
      <label>on passes <select data-sk="gain_mode"><option value="fixed" ${x.gain_mode === "fixed" ? "selected" : ""}>Use this gain</option>
        <option value="auto" ${x.gain_mode === "auto" ? "selected" : ""}>Learn the best (starts here)</option></select></label>
      <label title="Powers an LNA through the coax. Leave off unless your antenna amplifier needs it."><input type="checkbox" data-sk="bias" ${x.bias ? "checked" : ""}> Bias-T</label>
      <label title="Frequency correction in parts per million. The Nooelec has a TCXO – normally leave at 0.">PPM <input class="inp" data-sk="ppm" type="number" min="-200" max="200" step="1" value="${x.ppm}" style="width:4.5em"></label>
    </div>
    <div class="small ${x.enabled && !x.ready && !x.busy ? "" : "muted"}">${
      !x.enabled ? "Off – Meteor passes use the main receiver."
      : x.busy ? `Recording a pass on <b>${esc(x.using)}</b>.`
      : x.ready ? `Ready: <b>${esc(x.using)}</b>. Meteor-M N2-3 / N2-4 passes are recorded on it; the main receiver stays free${x.main_is_rtl ? "" : " for listening"}.`
      : !x.driver ? "The RTL-SDR driver was not found – see Help."
      : x.error ? esc(x.error) + " – Meteor passes use the main receiver until it works."
      : dv.length ? "The chosen receiver is not plugged in – Meteor passes use the main receiver."
      : "No spare RTL-SDR dongle found (one the main receiver is using cannot be shared) – Meteor passes use the main receiver."}</div>`;
  el.querySelectorAll("[data-sk]").forEach((c) => {
    c.onchange = () => send({ cmd: "satrx_cfg", [c.dataset.sk]: c.type === "checkbox" ? c.checked : c.value });
  });
  el.querySelectorAll("[data-sact]").forEach((b) => {
    b.onclick = () => send({ cmd: b.dataset.sact === "check" ? "satrx_check" : "satrx_refresh" });
  });
}
/* ---- where to point a fixed (geostationary) antenna */
function geoAsk() {
  const v = $("geoLon").value.trim().replace(",", ".");
  send({ cmd: "geo_look", lon: v === "" ? null : v });
}
function renderGeo(d) {
  const tb = $("geoTable").querySelector("tbody");
  if (!d || d.error) {
    tb.innerHTML = `<tr><td colspan="5" class="muted">${esc((d && d.error) || "No answer")}</td></tr>`;
    $("geoSum").textContent = ""; $("geoMsg").textContent = ""; return;
  }
  const rows = d.rows || [];
  const inm = rows.find((r) => r.id === "alphasat" && r.visible);
  $("geoSum").textContent = inm ? `· Inmarsat (Alphasat): ${Math.round(inm.az)}° ${inm.compass}, ${Math.round(inm.el)}° up` : "";
  tb.innerHTML = rows.map((r) => r.visible
    ? `<tr><td>${esc(r.name)}<div class="muted small">${r.lon >= 0 ? r.lon + "° E" : -r.lon + "° W"}</div></td>
        <td><b>${Math.round(r.az)}°</b> ${esc(r.compass)}</td><td><b>${Math.round(r.el)}°</b></td>
        <td>${Math.round(r.tilt)}° up from flat</td><td>${esc(r.band)}${r.note ? `<div class="muted small">${esc(r.note)}</div>` : ""}</td></tr>`
    : `<tr class="muted"><td>${esc(r.name)}<div class="small">${r.lon >= 0 ? r.lon + "° E" : -r.lon + "° W"}</div></td>
        <td colspan="3">Below your horizon (${Math.round(r.el)}°) - cannot be received from here</td><td>${esc(r.band)}</td></tr>`).join("");
  $("geoMsg").textContent = "Bearings are from TRUE north (a compass reads magnetic north, a degree or two different in the UK). Height is measured up from a flat horizon: aim the face of the patch at that bearing and height, with a clear view - trees and buildings in that direction weaken the signal most. Satellite slots are fixed to about 0.1°, but operators move satellites, so check one is still in use.";
}
$("geoGo").onclick = geoAsk;
$("geoLon").onkeydown = (e) => { if (e.key === "Enter") geoAsk(); };
$("geoBox").addEventListener("toggle", () => { if ($("geoBox").open) geoAsk(); });

$("satPosSet").onclick = () => send({ cmd: "sat_observer", lat: $("satLat").value.trim().replace(",", "."), lon: $("satLon").value.trim().replace(",", ".") });
$("satPosGps").onclick = () => {
  if (!navigator.geolocation) { toast("This browser has no location service", "warn"); return; }
  navigator.geolocation.getCurrentPosition((p) => send({ cmd: "sat_observer", lat: p.coords.latitude.toFixed(5), lon: p.coords.longitude.toFixed(5), alt: Math.round(p.coords.altitude || 30) }),
    () => toast("Could not get your location – type it in instead", "warn"), { timeout: 10000 });
};
/* ----- USB GPS unit ----- */
let GPSPORTS = [];
function renderGps(g) {
  if (g.ports) GPSPORTS = g.ports;
  const sel = $("gpsPort");
  if (document.activeElement !== sel) {
    const keep = g.cfg_port || "auto";
    sel.innerHTML = '<option value="auto">Auto-find</option>' + GPSPORTS.map((p) => `<option value="${p.port}">${p.port} – ${p.desc}${p.likely ? " ★" : ""}</option>`).join("");
    if (keep !== "auto" && !GPSPORTS.some((p) => p.port === keep)) sel.insertAdjacentHTML("beforeend", `<option value="${keep}">${keep} (not plugged in)</option>`);
    sel.value = keep;
  }
  if (document.activeElement !== $("gpsBaud")) $("gpsBaud").value = String(g.cfg_baud || 0);
  if (document.activeElement !== $("gpsHours")) $("gpsHours").value = String(g.cfg_hours ?? 24);
  $("gpsOn").checked = !!g.enabled;
  const chip = $("gpsChip");
  const map = { off: ["GPS off", "ana"], searching: ["Looking for GPS…", "ana"], no_fix: [`No fix yet · ${g.sats || 0} satellites`, "ana"], fix: [`Fix · ${g.sats || 0} satellites`, "dig"], error: ["GPS problem", "ana"], no_port: ["No GPS found", "ana"], no_data: ["No GPS data", "ana"], waiting: [`Position set · next check ${g.next_check ? new Date(g.next_check * 1000).toLocaleString([], { dateStyle: "short", timeStyle: "short" }) : ""}`, "dig"] };
  const [txt, cls] = map[g.status] || map.off;
  chip.textContent = txt; chip.className = "sig-chip " + cls;
  let msg = "";
  if (g.status === "fix") msg = `${g.lat.toFixed(5)}, ${g.lon.toFixed(5)}${g.alt != null ? " · " + Math.round(g.alt) + " m" : ""} on ${g.port}`;
  else if (g.status === "waiting") msg = `${g.lat != null ? g.lat.toFixed(5) + ", " + g.lon.toFixed(5) : ""}${g.alt != null ? " · " + Math.round(g.alt) + " m" : ""} – the unit is released between checks`;
  else if (g.status === "no_fix") msg = "Put the unit near a window or outside – the first fix can take a few minutes.";
  else if (g.error) msg = g.error;
  $("gpsMsg").textContent = msg;
}
const gpsSend = () => send({ cmd: "gps_set", enabled: $("gpsOn").checked, port: $("gpsPort").value, baud: Number($("gpsBaud").value), hours: Number($("gpsHours").value) });
$("gpsOn").onchange = gpsSend; $("gpsPort").onchange = gpsSend; $("gpsBaud").onchange = gpsSend; $("gpsHours").onchange = gpsSend;
$("gpsScan").onclick = () => send({ cmd: "gps_ports" });
$("satRefresh").onclick = () => send({ cmd: "sat_refresh" });
function fillSchForm(j) {
  schEdit = j ? j.id : null;
  $("schName").value = j ? j.name : ""; $("schFreq").value = j ? (j.freq / 1e6).toString() : "";
  $("schMode").value = j ? j.mode : "USB"; $("schAction").value = j ? j.action : "wefax";
  $("schStart").value = j ? j.start : "12:00"; $("schDur").value = j ? j.duration : 20; $("schDate").value = j ? j.date : "";
  $("schPrio").value = j && j.priority != null ? j.priority : 1;
  $("schDays").querySelectorAll("input").forEach((c) => (c.checked = !!(j && j.days.includes(+c.value))));
  $("schAdd").textContent = j ? "Save changes" : "Add capture";
}
$("schPreset").onchange = () => {
  const p = SCH && SCH.presets[+$("schPreset").value]; if (!p) return;
  $("schName").value = p.name; $("schFreq").value = (p.freq / 1e6).toString(); $("schMode").value = p.mode; $("schAction").value = p.action;
};
$("schAdd").onclick = () => {
  const f = parseFloat($("schFreq").value);
  if (!(f > 0)) { toast("Enter the frequency in MHz", "warn"); return; }
  const job = { id: schEdit || undefined, name: $("schName").value || `${f} MHz`, freq: Math.round(f * 1e6), mode: $("schMode").value,
    action: $("schAction").value, start: $("schStart").value || "12:00", duration: +$("schDur").value || 10, date: $("schDate").value,
    priority: +$("schPrio").value,
    days: [...$("schDays").querySelectorAll("input:checked")].map((c) => +c.value), enabled: true };
  send({ cmd: "schedule_save", job }); fillSchForm(null); $("schPreset").value = "";
  toast(`Capture saved: ${job.name} at ${job.start}`);
};
$("schClear").onclick = () => fillSchForm(null);
$("schStop").onclick = () => send({ cmd: "schedule_stop" });


/* ======================================================= MeshCore messaging */
let MESH = null, MESHMSG = [], meshConv = "ch:0", meshBle = [];
const meshSeen = JSON.parse((() => { try { return localStorage.getItem("andysdr_mesh_seen") || "{}"; } catch (e) { return "{}"; } })());
function meshSaveSeen() { try { localStorage.setItem("andysdr_mesh_seen", JSON.stringify(meshSeen)); } catch (e) {} }
function meshRead(conv) { meshSeen[conv] = Math.floor(Date.now() / 1000) + 1; meshSaveSeen(); }
function meshUnread(conv) { const t = meshSeen[conv] || 0; return MESHMSG.filter((m) => m.conv === conv && m.dir === "in" && m.rx > t).length; }
function meshTabOpen() { return $("tab-mesh").classList.contains("active"); }
function ago(t) {
  if (!t) return "";
  const s = Date.now() / 1000 - t;
  if (s < 90) return "now"; if (s < 3600) return Math.round(s / 60) + "m"; if (s < 86400) return Math.round(s / 3600) + "h";
  return Math.round(s / 86400) + "d";
}
function meshConvName(conv) {
  if (!MESH) return conv;
  if (conv.startsWith("ch:")) { const c = MESH.channels.find((x) => "ch:" + x.idx === conv); return c ? c.name : "Channel " + conv.slice(3); }
  const k = conv.slice(2); const c = MESH.contacts.find((x) => x.key === k || x.key.startsWith(k));
  return c ? c.name : k.slice(0, 12);
}
function renderMesh() {
  if (!MESH) return;
  const st = MESH.status;
  $("meshDot").className = "mesh-dot " + st;
  $("meshStatus").textContent = { connected: "Connected", connecting: "Connecting…", error: "Problem", disconnected: "Not connected" }[st] || st;
  const n = MESH.node || {};
  $("meshNode").textContent = st === "connected"
    ? [n.name, n.model, n.fw && "fw " + n.fw, n.battery_mv && (n.battery_mv / 1000).toFixed(2) + " V"].filter(Boolean).join(" · ") : "";
  $("meshRadio").textContent = n.freq ? `Radio ${n.freq} MHz · BW ${n.bw} kHz · SF${n.sf} · CR${n.cr} · ${n.tx_power} dBm` : "";
  if (document.activeElement !== $("meshName")) $("meshName").value = n.name || "";
  const err = MESH.error || "";
  $("meshErr").hidden = !err; $("meshErr").textContent = err;
  // connection form
  const conn = MESH.conn || {};
  if (!$("meshKind").dataset.touched && conn.kind) $("meshKind").value = conn.kind;
  const ports = MESH.ports || [];
  const cur = $("meshPort").value || conn.target || "";
  $("meshPort").innerHTML = ports.length
    ? ports.map((p) => `<option value="${esc(p.port)}" ${p.port === cur ? "selected" : ""}>${esc(p.port)} – ${esc(p.desc)}${p.likely ? " ★" : ""}</option>`).join("")
    : `<option value="">no COM ports found</option>`;
  if (!$("meshTarget").dataset.touched && conn.kind !== "serial") $("meshTarget").value = conn.target || "";
  meshKindUI();
  renderMeshList();
  renderMeshMsgs();
}
function meshKindUI() {
  const k = $("meshKind").value;
  $("meshPort").hidden = k !== "serial";
  $("meshTarget").hidden = k === "serial";
  $("meshTarget").placeholder = k === "tcp" ? "192.168.1.50:5000" : "Bluetooth address (blank = first found)";
  $("meshPin").hidden = $("meshBleScan").hidden = k !== "ble";
}
function renderMeshList() {
  if (!MESH) return;
  const chans = MESH.channels.length ? MESH.channels : [{ idx: 0, name: "Public" }];
  $("meshChans").innerHTML = chans.map((c) => {
    const conv = "ch:" + c.idx, u = meshUnread(conv);
    return `<div data-conv="${conv}" class="${conv === meshConv ? "on" : ""}"><span class="ic">#</span><span class="nm">${esc(c.name)}</span>` +
      (u ? `<span class="unread">${u}</span>` : "") +
      (c.idx ? `<button class="btn sm" data-leave="${c.idx}" title="Leave channel">✕</button>` : "") + `</div>`;
  }).join("");
  const q = $("meshFind").value.trim().toLowerCase();
  const ic = { chat: "👤", repeater: "📶", room: "🏠", sensor: "🌡" };
  const list = MESH.contacts.filter((c) => !q || c.name.toLowerCase().includes(q));
  $("meshContacts").innerHTML = list.length ? list.map((c) => {
    const conv = "c:" + c.key, u = meshUnread(conv);
    const hops = c.hops < 0 ? "flood" : c.hops + " hop" + (c.hops === 1 ? "" : "s");
    return `<div data-conv="${conv}" class="${conv === meshConv ? "on" : ""}" title="${esc(c.type)} · ${esc(c.key.slice(0, 16))}… · ${hops}">` +
      `<span class="ic">${ic[c.type] || "•"}</span><span class="nm">${esc(c.name)}</span>` +
      (u ? `<span class="unread">${u}</span>` : `<span class="meta">${ago(c.last_advert)}</span>`) + `</div>`;
  }).join("") : `<div class="mesh-empty">${MESH.status === "connected" ? "No contacts yet – nodes appear when they advertise." : "Connect a MeshCore board to see nodes."}</div>`;
  const total = MESHMSG.filter((m) => m.dir === "in" && m.rx > (meshSeen[m.conv] || 0)).length;
  $("meshBadge").hidden = !total; $("meshBadge").textContent = total;
}
function meshMsgHtml(m, prevDay) {
  const d = new Date((m.ts || m.rx) * 1000);
  const day = d.toLocaleDateString();
  let h = day !== prevDay ? `<div class="mesh-day">${esc(day)}</div>` : "";
  const isCh = m.conv.startsWith("ch:");
  const who = m.dir === "in" && isCh ? `<div class="who">${esc(m.from)}</div>` : "";
  const bits = [d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })];
  if (m.dir === "in") { if (m.hops != null && m.hops >= 0 && m.hops < 255) bits.push(m.hops + " hop" + (m.hops === 1 ? "" : "s")); if (m.snr != null) bits.push("SNR " + m.snr); }
  else bits.push({ sending: "sending…", sent: isCh ? "sent" : "sent ✓", delivered: "delivered ✓✓" }[m.status] || m.status || "");
  const bad = String(m.status || "").startsWith("failed");
  return h + `<div class="mesh-msg ${m.dir}" data-id="${esc(m.id)}">${who}<div>${esc(m.text)}</div><div class="ft ${bad ? "bad" : ""}">${esc(bits.join(" · "))}</div></div>`;
}
function renderMeshMsgs() {
  if (!MESH) return;
  $("meshConvName").textContent = (meshConv.startsWith("ch:") ? "# " : "") + meshConvName(meshConv);
  const c = !meshConv.startsWith("ch:") && MESH.contacts.find((x) => "c:" + x.key === meshConv);
  $("meshConvInfo").textContent = c ? `${c.type} · heard ${ago(c.last_advert)} ago` + (c.lat ? ` · ${c.lat.toFixed(3)}, ${c.lon.toFixed(3)}` : "") : "";
  const box = $("meshMsgs");
  const atEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
  const msgs = MESHMSG.filter((m) => m.conv === meshConv);
  let prev = "", html = "";
  for (const m of msgs) { html += meshMsgHtml(m, prev); prev = new Date((m.ts || m.rx) * 1000).toLocaleDateString(); }
  box.innerHTML = html || `<div class="mesh-empty">No messages here yet.</div>`;
  if (atEnd) box.scrollTop = 1e9;
}
function meshAddMsg(m) {
  const i = MESHMSG.findIndex((x) => x.id === m.id);
  if (i >= 0) MESHMSG[i] = m; else MESHMSG.push(m);
  if (MESHMSG.length > 3000) MESHMSG = MESHMSG.slice(-2500);
  if (m.conv === meshConv && meshTabOpen()) meshRead(meshConv);
  if (m.dir === "in" && i < 0 && !(m.conv === meshConv && meshTabOpen())) toast(`💬 ${meshConvName(m.conv)}: ${m.from ? m.from + ": " : ""}${m.text}`.slice(0, 140));
  renderMeshList(); renderMeshMsgs();
}
function meshBleFound(list) {
  meshBle = list || [];
  if (!meshBle.length) { toast("No MeshCore boards found over Bluetooth – is the board on and not connected to a phone?", "error"); return; }
  $("meshTarget").value = meshBle[0].address; $("meshTarget").dataset.touched = "1";
  toast("Found " + meshBle.map((d) => `${d.name} (${d.address})`).join(", "));
}
$("meshKind").onchange = () => { $("meshKind").dataset.touched = "1"; meshKindUI(); };
$("meshTarget").oninput = () => ($("meshTarget").dataset.touched = "1");
$("meshConnect").onclick = () => {
  const kind = $("meshKind").value;
  const target = kind === "serial" ? $("meshPort").value : $("meshTarget").value.trim();
  send({ cmd: "mesh_connect", kind, target, pin: $("meshPin").value.trim() });
};
$("meshDisconnect").onclick = () => send({ cmd: "mesh_disconnect" });
$("meshBleScan").onclick = () => { toast("Searching for MeshCore boards over Bluetooth…"); send({ cmd: "mesh_ble_scan" }); };
$("meshRefresh").onclick = () => send({ cmd: "mesh_refresh" });
$("meshAdvert").onclick = () => send({ cmd: "mesh_advert", flood: true });
$("meshNameSet").onclick = () => send({ cmd: "mesh_name", name: $("meshName").value.trim() });
$("meshUk").onclick = () => {
  const p = (MESH && MESH.uk_preset) || { freq: 869.618, bw: 62.5, sf: 8, cr: 8 };
  if (confirm(`Set the board's radio to ${p.freq} MHz, BW ${p.bw} kHz, SF${p.sf}, CR${p.cr} (UK/EU narrow)?\nAll nodes you talk to must use the same settings.`))
    send({ cmd: "mesh_radio", ...p });
};
$("meshTune").onclick = () => {
  const f = (MESH && MESH.node && MESH.node.freq) || 869.618;
  send({ cmd: "tune", freq: Math.round(f * 1e6), mode: "WFM" });
  toast(`SDR tuned to ${f} MHz – LoRa packets show as short wide bursts on the waterfall (the SDR cannot read them; the board does)`);
};

/* ======================================================= MeshCore with just the SDR (receive only) */
let MSDR = null, msdrView = "nodes";
function onMeshSdr(d) { MSDR = d; renderMeshSdr(); }
const msdrAgo = (t) => { const s = Math.max(0, (Date.now() / 1000) - t); return s < 90 ? Math.round(s) + " s" : s < 5400 ? Math.round(s / 60) + " min" : s < 172800 ? (s / 3600).toFixed(1) + " h" : Math.round(s / 86400) + " d"; };
const msdrTime = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
function renderMeshSdr() {
  if (!MSDR || !$("msdrCard")) return;
  const c = MSDR.cfg, st = MSDR.stats, typing = ["msdrFreq", "msdrBw", "msdrSf"].some((i) => document.activeElement === $(i));
  if (!typing) { $("msdrFreq").value = (c.freq / 1e6).toFixed(3); $("msdrBw").value = (c.bw / 1e3).toString(); $("msdrSf").value = c.sf; }
  $("msdrStart").hidden = MSDR.running; $("msdrStop").hidden = !MSDR.running;
  const mins = st.started ? Math.max(0, (MSDR.now - st.started) / 60) : 0;
  $("msdrStat").textContent = MSDR.running
    ? `Listening on the ${MSDR.discone ? "discone" : "RSP2"} · ${st.frames} MeshCore${MSDR.discone ? ` + ${st.meshtastic || 0} Meshtastic` : ""} packets${st.weak ? ` · ${st.weak} too weak to read` : ""}${st.bad_crc ? ", " + st.bad_crc + " damaged" : ""} · ${MSDR.nodes.length} nodes · ${mins < 1 ? "<1" : Math.round(mins)} min` + (st.frames === 0 && !st.meshtastic && !st.weak && mins > 2 ? " · nothing heard yet – check the antenna, frequency and SF" : "")
    : `Stopped · ${MSDR.nodes.length} nodes known`;
  $("msdrChans").innerHTML = MSDR.channels.map((x) => {
    const u = (MSDR.user_channels || []).find((s) => s === x.name);
    return ` <span class="chip">${esc(x.name)}${u ? ` <a href="#" data-chan-del="${esc(u)}" title="Remove">✕</a>` : ""}</span>`;
  }).join("");
  document.querySelectorAll("[data-msdr]").forEach((b) => b.classList.toggle("on", b.dataset.msdr === msdrView));
  $("msdrNodesW").hidden = msdrView !== "nodes"; $("msdrMsgsW").hidden = msdrView !== "msgs"; $("msdrPktsW").hidden = msdrView !== "pkts";
  if (!$("tab-mesh").classList.contains("active")) return;
  const q = $("msdrFind").value.trim().toLowerCase(), ty = $("msdrType").value;
  const nodes = MSDR.nodes.filter((n) => (!ty || n.type === ty) && (!q || `${n.name} ${n.type} ${n.pubkey}`.toLowerCase().includes(q)));
  const icon = { repeater: "🗼", "room server": "🏠", chat: "💬", sensor: "🌡" };
  $("msdrNodes").querySelector("tbody").innerHTML = nodes.map((n) => `<tr>
    <td>${icon[n.type] || ""} <b>${esc(n.name || "(no name)")}</b></td><td>${esc(n.type)}</td>
    <td>${n.lat != null ? `<a target="_blank" rel="noopener" href="https://www.openstreetmap.org/?mlat=${n.lat}&mlon=${n.lon}#map=14/${n.lat}/${n.lon}">${n.lat.toFixed(4)}, ${n.lon.toFixed(4)}</a>` : '<span class="muted">–</span>'}</td>
    <td class="num">${n.hops}</td><td class="num">${n.snr}</td><td>${msdrAgo(n.last)} ago</td><td class="num">${n.count}×</td><td class="mono small">${esc(n.pubkey.slice(0, 12))}…</td></tr>`).join("") ||
    `<tr><td colspan="8" class="muted">${MSDR.running ? "Listening … nodes appear when they send an advert (repeaters and rooms do this every few hours, so it can take a while)." : "Press ▶ Start listening."}</td></tr>`;
  $("msdrMsgs").querySelector("tbody").innerHTML = MSDR.messages.slice().reverse().map((m) => `<tr><td>${msdrTime(m.t)}</td><td>${esc(m.channel)}</td><td>${esc(m.sender || "?")}</td><td>${esc(m.text)}</td><td class="num">${m.hops}</td><td class="num">${m.snr}</td></tr>`).join("") ||
    `<tr><td colspan="6" class="muted">No readable channel messages yet. Public-channel and any #hashtag channels you add are decrypted.</td></tr>`;
  $("msdrPkts").querySelector("tbody").innerHTML = MSDR.packets.slice().reverse().map((p) => `<tr><td>${msdrTime(p.t)}</td><td>${esc(p.type)}</td><td>${esc(p.route)}</td><td class="small">${p.via.length ? esc(p.via.join(" → ")) : "–"}</td><td class="num">${p.len || "–"}</td><td class="num">${p.snr ?? "–"}</td><td>${esc(p.text)}</td></tr>`).join("") ||
    `<tr><td colspan="7" class="muted">Nothing heard yet.</td></tr>`;
}
$("msdrStart").onclick = () => send({ cmd: "meshsdr_start", rx: $("msdrRx").value, freq: Math.round(parseFloat($("msdrFreq").value) * 1e6), bw: Math.round(parseFloat($("msdrBw").value) * 1e3), sf: +$("msdrSf").value });
$("msdrStop").onclick = () => send({ cmd: "meshsdr_stop" });
$("msdrUk").onclick = () => { $("msdrFreq").value = "869.618"; $("msdrBw").value = "62.5"; $("msdrSf").value = "8"; toast("UK/EU narrow settings filled in – press Start listening"); };
$("msdrClear").onclick = () => { if (confirm("Forget all nodes, messages and the packet log?")) send({ cmd: "meshsdr_clear" }); };
$("msdrChanAdd").onclick = () => { const v = $("msdrChanIn").value.trim(); if (v) { send({ cmd: "meshsdr_channel_add", spec: v }); $("msdrChanIn").value = ""; } };
$("msdrChans").onclick = (e) => { const a = e.target.closest("[data-chan-del]"); if (a) { e.preventDefault(); send({ cmd: "meshsdr_channel_remove", spec: a.dataset.chanDel }); } };
document.querySelectorAll("[data-msdr]").forEach((b) => (b.onclick = () => { msdrView = b.dataset.msdr; renderMeshSdr(); }));
$("msdrFind").oninput = renderMeshSdr; $("msdrType").onchange = renderMeshSdr;
$("msdrCsv").onclick = () => {
  if (!MSDR) return;
  const rows = [["name", "type", "lat", "lon", "hops", "snr", "heard_count", "last_heard", "public_key"]].concat(MSDR.nodes.map((n) => [n.name, n.type, n.lat ?? "", n.lon ?? "", n.hops, n.snr, n.count, new Date(n.last * 1000).toISOString(), n.pubkey]));
  const csv = rows.map((r) => r.map((x) => `"${String(x).replace(/"/g, '""')}"`).join(",")).join("\r\n");
  saveFile("meshcore_nodes.csv", "\ufeff" + csv);
};
setInterval(() => { if (MSDR && MSDR.running) renderMeshSdr(); }, 5000);
document.querySelector('[data-tab="mesh"]').addEventListener("click", () => setTimeout(renderMeshSdr, 0));

$("meshFind").oninput = renderMeshList;
$("meshChans").onclick = (e) => {
  const lv = e.target.closest("[data-leave]");
  if (lv) { e.stopPropagation(); if (confirm("Leave this channel?")) send({ cmd: "mesh_channel_remove", idx: +lv.dataset.leave }); return; }
  const r = e.target.closest("[data-conv]"); if (r) meshOpen(r.dataset.conv);
};
$("meshContacts").onclick = (e) => { const r = e.target.closest("[data-conv]"); if (r) meshOpen(r.dataset.conv); };
function meshOpen(conv) { meshConv = conv; meshRead(conv); renderMeshList(); renderMeshMsgs(); $("meshMsgs").scrollTop = 1e9; $("meshText").focus(); }
$("meshChAdd").onclick = () => {
  const name = prompt("Channel to join:\n• a public hashtag channel, e.g. #uk or #london\n• or a private channel name (you'll be asked for its key)");
  if (!name) return;
  let secret = "";
  if (!name.trim().startsWith("#")) {
    secret = (prompt("32 hex-digit secret key for '" + name + "' (from whoever shared the channel):") || "").replace(/\s/g, "");
    if (!/^[0-9a-fA-F]{32}$/.test(secret)) { toast("That key isn't 32 hex digits", "error"); return; }
  }
  const used = new Set((MESH && MESH.channels || []).map((c) => c.idx));
  let idx = 1; while (used.has(idx)) idx++;
  send({ cmd: "mesh_channel_add", idx, name: name.trim(), secret });
};
$("meshClearConv").onclick = () => { if (confirm(`Delete the history of ${meshConvName(meshConv)} from AndySDR?`)) send({ cmd: "mesh_clear", conv: meshConv }); };
$("meshText").oninput = () => ($("meshCount").textContent = `${$("meshText").value.length}/160`);
$("meshForm").onsubmit = (e) => {
  e.preventDefault();
  const t = $("meshText").value.trim(); if (!t) return;
  send({ cmd: "mesh_send", conv: meshConv, text: t });
  $("meshText").value = ""; $("meshCount").textContent = "0/160";
};
setInterval(() => { if (MESH && meshTabOpen()) renderMeshList(); }, 30000);

/* ======================================================= help */
const HELP = {
  conn: ["Connection light", "Green CONNECTED means this screen is talking to the AndySDR receiver (on this PC or across the network). If it shows OFFLINE, AndySDR is not running or the network is down – it reconnects by itself."],
  settings: ["⚙ SETTINGS", "Opens the Settings page: every setting in one place, grouped under labelled headings (Receivers, Audio & squelch, Scanner, Decoders, Display, Location & GPS, Remote access, Alerts, Sharing & logging, Updates & system). Pick a group on the left, or type in the search box to find a setting by any word. Press Esc or Close to go back to the radio."],
  theme: ["Colours (Settings › Display)", "Changes the colours: Modern dark or light, Blue dark or light, Soft dark (warm amber) or Soft light (cream and green). The layout and the controls are identical in every style – only the colours change. Each computer remembers its own choice."],
  help: ["HELP", "Opens this guide. Tick 'Explain mode' and then click any knob, key or panel to get a description of just that control. Press Esc to leave Explain mode."],
  volume: ["VOLUME knob", "Loudness on THIS computer only (each remote listener has their own). Drag up/down, use the mouse wheel, or click it and use the arrow keys. AndySDR always starts at 15%. Double-click resets to 50%."],
  squelch: ["SQUELCH knob", "Mutes the hiss when nobody is transmitting. Turn it up until the noise just disappears – the little raised bar on the S-meter shows where it is set, and the knob and slider use the same scale as that bar: the travel runs from just below the receiver's own noise to about 50 dB above it, so every part of the turn is useful (double-click puts it a quarter of the way up). OPEN (fully left) = always hear everything. Scanning and searching need squelch set above the noise so they know when a channel is quiet."],
  gain: ["RF GAIN knob", "Receiver amplification. The AGC button under the knob switches the receiver's automatic gain on or off – turn it off to set the gain yourself with the knob; for digital voice (DMR, P25, TETRA) manual gain set just below overload usually decodes best. Too little = weak signals lost; too much = overload, false signals and a raised noise floor. Start in the middle, watch the waterfall, and turn down if you see lots of 'ghost' signals. For SDRplay receivers 0-100% controls the LNA state and IF gain together. Turning it switches AGC off; tick Hardware AGC in the Receiver tab to make it automatic. If a strong signal will not decode until you turn the gain down, tick Ease RF gain down on strong signals (Receiver tab): the knob becomes the most gain, and AndySDR lowers it a step at a time while a signal is too strong, starting again from the knob each time you change frequency. ADS-B keeps a gain of its own: starting ADS-B switches to the gain you last used for aircraft (the receiver's highest the first time), and stopping it puts your normal gain back."],
  stepsl: ["STEP slider", "How far the frequency moves each time you use the arrows (▲ ▼), the mouse wheel or click on the spectrum. Slide it left for small steps (100 Hz and 500 Hz suit SSB, CW and AM on the HF bands) and right for big ones (100 kHz for FM broadcast). In between: 6.25 kHz (PMR446), 8.33 kHz (airband), 12.5 kHz (PMR, amateur and business radio) and 25 kHz (marine). Each receiver remembers its own step, so the discone can keep 12.5 kHz while the HF receiver keeps 100 Hz. The STEP key under the display does the same one notch at a time, and the figure on the display shows the same step."],
  power: ["AUDIO / MUTED", "Switches sound on this computer on and off. It reads AUDIO ON (green light) while sound is playing, and MUTED with a slow red glow when there is no sound - press it to switch between the two (the MUTE button in the quick buttons does exactly the same, so the two always agree). Muting is instant and also stops the radio sending sound to this screen. AndySDR remembers it: if the sound was on, it comes back on by itself after a restart or an update, at 15% volume. (In an ordinary web browser you may still have to press it once.) If the key says AUDIO ON but a line under it says 'Quiet: APRS decoder is on', that decoder is keeping the sound off so you do not hear the coded noise; press Turn off to stop the decoder and hear the channel. 'No sound here' means what you are looking at is data and never has sound, such as L-band STD-C or ADS-B."],
  lcd: ["Display", "Top row: status flags – SCAN, SRCH (search), HOLD (stopped on a signal), MAN (manual), PRI (priority on), DLY (resume delay), L/O (channel locked out), AGC, REC (recording), DEC (decoder running). Second row: banks 0-9, lit if the bank will be scanned, underlined = bank in use. CH = channel number (bank × 100 + channel). Then the frequency in MHz, mode, channel name and step size. S-meter shows signal strength in dBFS."],
  k_scan: ["SCAN", "Scans all memory channels in the lit banks, skipping locked-out channels. On the discone view it scans the channels above 30 MHz (the RSP2 is HF only) and SCAN again stops it. AndySDR uses the spectrum to skip silent channels instantly, so scanning is very fast. It stops on activity, waits the resume delay after the transmission ends, then carries on. ▲/▼ change scan direction or skip the current channel."],
  k_skip: ["SKIP ▸ next channel", "While scanning or searching: leaves the channel (or frequency) the scanner is stopped on – or still waiting on – and carries straight on to the next one. Nothing is locked out, so you hear it again next time round; use L/O or SKIP 10 MIN / 1 HOUR / TODAY if you never want it. While searching, a skipped signal is ignored for 20 seconds so the search moves on to other signals. Not scanning? It tells you to press SCAN or SRCH first. Keyboard: N."],
  k_man: ["MAN", "Manual: stops scanning/searching and stays on the current frequency. Type a channel number then MAN to jump to that memory channel (e.g. 1 2 MAN = channel 012)."],
  k_srch: ["SRCH", "Searches a frequency range for ANY live transmission (not just stored ones), using the range in the Live Activity / Search tab. Every signal found is logged in the activity list with how often it was heard. 'Stop on signal' listens to each one; 'Sweep & log only' keeps sweeping to map a band."],
  k_pgm: ["PGM", "Program (store) the current frequency and mode into memory. Type a channel number then PGM to store in that exact channel (e.g. 2 0 5 PGM = bank 2 channel 05), or just press PGM to use the next free channel in the bank selected in the Memory tab."],
  k_lo: ["L/O", "Lockout. On a memory channel: scanning skips it (press again to unlock). While searching: that frequency is ignored for the rest of the session – handy for constant carriers and birdies."],
  k_pri: ["PRI", "Priority. Recall a memory channel and press PRI – AndySDR checks it every 2 seconds and jumps to it when it becomes active (if it is within the received bandwidth). Press PRI again to turn priority off."],
  k_mode: ["MODE", "Cycles the demodulator: NFM (12.5 kHz FM), FM (25 kHz), AM (airband), WFM (broadcast), USB/LSB (HF voice, WEFAX), CW (Morse), DIG (12.5 kHz digital: DMR, P25, NXDN, dPMR, M17, pagers) and DIG25 (25 kHz: TETRA, Meteor-M satellites)."],
  k_step: ["STEP", "Cycles the tuning step used by ▲/▼, the mouse wheel and click-to-tune: 100 Hz up to 100 kHz. UK common steps: 12.5 kHz (PMR/amateur), 6.25 kHz (PMR446, narrow), 8.33 kHz (airband), 25 kHz (marine), 100 kHz (FM broadcast)."],
  k_bank: ["BANK", "Choose which banks are scanned: press BANK then a digit 0-9 to switch that bank in or out (the bank number on the LCD lights up when included). Right-clicking a bank button in the Memory tab does the same."],
  k_dly: ["DLY", "Delay on/off for the current memory channel. With delay on, the scanner waits (default 2 s) after a transmission ends so you catch the reply."],
  k_rec: ["REC", "Records what you hear to a WAV file in %APPDATA%\\AndySDR\\recordings. Press again to stop."],
  k_dec: ["DEC", "Opens the Decoders tab to pick a decoder for digital voice, pagers, weather fax or satellite images."],
  k_typefreq: ["Type a frequency", "Click the big frequency on the display, type the frequency in MHz (for example 153.025 or 8.04) and press Enter or GO. On a keyboard you can also just start typing digits and press Enter."],
  k_arrows: ["▲ ▼", "Step up/down by the STEP size. While scanning or searching they set the direction / skip to the next channel. The keyboard arrow keys (and 0-9, S, M, P, L, N) do the same only while the mouse pointer is over the radio or the spectrum - anywhere else they scroll the page as normal."],
  tm: ["Time machine", "AndySDR keeps every call it heard in the last 24 hours (up to about 300 MB), newest first. Analogue calls are cut at the pauses; digital voice (DMR, P25, NXDN, Fusion, D-Star, and your FreeDMR hotspot) is saved by DSD-FME one call per file, with the talkgroup and caller. Press ▶ to hear a call again, 💾 to keep it for good in Recordings. Older calls are deleted by themselves."],
  scanwant: ["Stop only for", "Tick the kinds of signal you want and the discone's search and memory SCAN pass over everything else. At each signal it listens silently for 2 to 5 seconds while Auto ID works out what it is, so a busy band is searched more slowly. DMR and P25 can look alike at first, so the voice decoder then confirms which it is. A signal of another kind is left alone for a minute. A weak signal that cannot be recognised is passed over too. Nothing ticked = stop on anything. Auto ID must be on, and it does not work in WFM."],
  search: ["Search and band survey", "Pick a range (or a UK quick range), a step and a mode. Stop on signal halts on each station so you can listen. Band survey sweeps the range again and again without stopping – leave it running for an hour or overnight – and when you press Stop it shows a report of every frequency that was active: how often (as a share of all sweeps), how strong, first and last heard and its busiest hour, with the band-plan name. The report is also saved as a spreadsheet (data folder > surveys). 📋 Survey report shows it so far without stopping. Band survey timer: Run for stops it by itself after that long (with its report); Start at a set time plans it – e.g. 02:00 for 1 hour, once or every day, for baselines – and it is kept even if AndySDR restarts. A satellite pass that needs the receiver pauses it. Tap a frequency to tune to it, Store to put it in the memory bank shown on the radio."],
  hist: ["Message history", "Everything AndySDR decodes – digital voice callers, pager messages, aircraft text, MeshCore messages, sensors, radiosondes, FT8, DTMF / selcall, MPT1327 calls, FM station names, meteor pings, NAVTEX and Inmarsat-C safety messages – kept for 90 days in one searchable list. Type a callsign, capcode, aircraft registration, talkgroup or any words (all of them must match), pick a type and a period, then Search. ⬇ Spreadsheet saves the results (up to 5000) as a CSV file."],
  layout: ["Layout", "Control room puts the radio on the left, a big spectrum in the middle and seven panels around it (memory, decoder log, pictures, scheduler, recordings with instant replay, live activity, pager messages) so you can see everything at once. Each panel has a drop-down to choose what it shows – every tab is available – and a ⤢ button to make it full size. Classic is the original tabbed page; Auto uses Control room on big screens only."],
  k_mon: ["MON (monitor)", "Opens the squelch on the receiver you are viewing so you hear the background hiss – handy for checking the aerial, the gain or a weak signal. Press again to go back to your own squelch setting. The key lights green while it is on."],
  scopeside: ["Zoom / Max / Min sliders", "The three sliders on the right of the spectrum and waterfall, like SDR++. Zoom magnifies around the tuned frequency (top = most). Max is the top of the level scale: slide it down to make signals brighter and the trace taller. Min is the bottom: slide it up to hide the background noise. AUTO sets Max and Min from the noise floor by itself; your own settings are remembered after a restart. Double-click a signal on the spectrum or waterfall to tune to its exact centre."],
  hsfind: ["Hotspot dongle finder", "Windows gives the BlueDV / MMDVM hotspot dongle a new COM number when it goes in another USB socket. Find the dongle checks every COM port and shows which one the dongle answers on (with its firmware name), or which port another program such as BlueDV already has open. Use saves that port for AndySDR's own FreeDMR hotspot; set the same port in BlueDV's Setup."],
  zoom: ["Zoom", "Magnify the spectrum. On a touch screen stretch two fingers apart to zoom in and pinch to zoom out; on a laptop touchpad do the same pinch gesture; with a mouse hold Ctrl and scroll. When zoomed in, scroll the wheel (or two-finger swipe on the touchpad) up/down to slide the view left/right, or drag it. Click a signal to tune it. Follow keeps the view centred on the frequency you are tuned to; Fit shows everything. ⌖ Centre moves the tuning onto the middle of the nearest signal: click close to one, then press it (it listens for about a second). Shift+scroll still steps the tuning frequency."],
  health: ["Station health", "AndySDR watches its own receivers and tells you (on screen, the tablet app and ntfy) when something goes wrong: a receiver's background noise during a satellite pass jumps 10 dB or more above its usual at the same gain (a loose or wet aerial plug, a damaged lead, a new noise source – a loose SMA once raised it 25-40 dB), the main receiver overloads more than 100 times in 10 minutes, or ADS-B runs for half an hour in the day without hearing one aircraft. Switch it under Settings > Alerts."],
  sigtones: ["Tones under and in FM", "On NFM the display shows the CTCSS tone (CT 94.8) or the DCS code (DCS 023N) a station sends under its voice. Every inverted DCS code is the same signal as another normal one (023I is 047N), so the normal one is shown, as radio programming software lists them. DTMF key tones (0-9 * # A-D) and five-tone selcall (ZVEI-1, CCIR) are read from the audio by themselves, shown as a message and kept in HISTORY. No decoder needs choosing."],
  rds: ["RDS – FM station names", "On WFM (FM broadcast) the display shows the station name, its programme type and the scrolling radio text that the station sends on its 57 kHz RDS subcarrier, e.g. BBC R2 · Pop music · Now playing... Hover over it for the whole text and the PI code. Each new station heard is kept in HISTORY. The RSP2's FM notch (Device settings) weakens broadcast FM, so switch it off if a station shows no name."],
  navtex: ["NAVTEX", "Ships' weather forecasts, gale warnings and navigation warnings sent as text from coast stations (Niton, Cullercoats, Portpatrick and others round Europe). Tune 517.0 kHz USB for 518 kHz (English), 489.0 kHz USB for 490 kHz (local language) or 4208.5 kHz USB for 4209.5 kHz, using the HF antenna. AndySDR finds the two tones itself, so the dial does not need to be exact. The display shows what it is receiving; each finished message (ZCZC to NNNN) goes into HISTORY with its station letter, subject (A navigation warning, B weather warning, D search and rescue, E forecast) and full text. Each station sends in its own time slot every 4 hours, and night-time reception is best. The NAVTEX tab has a button for each channel and lists every message it has read. The MEMORY page has an Add NAVTEX channels button. While the daily HF survey is running, a signal on one of the three channels makes AndySDR stop sweeping, tune that channel, read the messages and then carry on with the survey; untick the box on the NAVTEX tab to stop that. It never does this while you are using the radio or a satellite pass is being recorded."],
  meteors: ["Meteor scatter", "The French GRAVES space-surveillance radar transmits on 143.050 MHz. From the UK it is normally silent, but a meteor burning up leaves an ionised trail that reflects it for a moment: a ping or whistle near 1 kHz. Tune 143.049 MHz USB (or use the scheduler preset) and AndySDR counts every ping – the display shows pings this hour and today, each ping goes into HISTORY, and a spreadsheet per day is kept in the meteors folder. Counts are highest around dawn and in meteor showers (Geminids about 13-14 December, Quadrantids early January, Perseids mid August). The 137 MHz V-dipole is close enough in frequency to work well too."],
  mpt: ["MPT1327 trunking", "MPT1327 is the UK trunked radio system still used by some taxi firms, utilities and councils (around 176.5-184.5 and 201.5-207.5 MHz, also 162.5 and 420-440 MHz). Its control channel is a continuous burbling data signal; tune it in NFM and the display shows MPT1327 control. Calls being set up appear as a message (e.g. 12/2001 calling 12/1234, channel 345) and in HISTORY. Addresses are PREFIX/IDENT. Following calls onto their traffic channel needs the system's channel plan and is not done yet."],
  scope: ["Spectrum & waterfall", "Live picture of the radio band around you. The top graph shows signal strength across the received bandwidth; the waterfall below shows history – transmissions appear as bright streaks. Click anywhere to tune there; pinch or Ctrl+scroll to zoom (see Zoom). Drag an edge of the red shading to make the filter wider or narrower (zoom in first if it is too thin to grab; not on WFM). Peak draws a violet line at the strongest level seen, so short bursts stay visible; Clear starts it again. The red line and shading show the channel you are listening to. 'Range' and 'Top' set the display contrast."],
  banks: ["Memory banks", "10 banks × 100 channels = 1000 memories. Click a bank to view it, right-click to include/exclude it from scanning. In the table: click a frequency or ▶ to listen, click the name to rename, change mode/decoder in the drop-downs, tick L/O to lock out, PRI to make it the priority channel, ✕ to delete."],
  aprs: ["APRS", "Radio amateurs send short packets with their position, weather, messages and events on 144.800 MHz (all of Europe). The map shows who has been heard in the last day; your own callsign is in gold. Two ways to receive them: a Radtel RT-950 Pro handheld over Bluetooth, which leaves every dongle free, or Listen on the discone. A station marked direct was heard without a repeater in between. AndySDR only listens: it never sends. Every packet also goes into a daily file in the aprs folder of the data folder."],
  rt950: ["RT-950 Pro handheld", "The Radtel RT-950 Pro has a packet modem inside. AndySDR connects to it over Bluetooth and reads every APRS packet the radio hears. On the radio: tune one side to 144.800 MHz, switch Bluetooth on, and in the APRS menu switch APRS and KISS TNC on. It needs firmware 0.28 or newer, and must be within about 10 metres of the PC that AndySDR runs on. Only one device can be connected at a time, so close the phone app first. AndySDR does not change anything in the radio and does not transmit through it."],
  ais: ["AIS ships", "AIS is the radio beacon every large ship and many boats carry (VHF 161.975 and 162.025 MHz). Choose the receiver (RSP2 if the discone is plugged into it, or the discone's own dongle) and press Start AIS: it tunes to both AIS channels, and each ship that is heard appears on the map and in the table with its name, type, speed, course and position. A ship reports where it is every few seconds to a few minutes, so give it a minute or two. Range is about line of sight - near the coast or a river, 20-40 miles for ships, less indoors. Stop ends it (the discone dongle goes back to what it was doing before; the RSP2 stays where it is). Ships only appear if you can hear them: no ships means no AIS signal reached the aerial, not a fault."],
  aisopts: ["AIS filters", "Show: pick one kind of vessel (moving, cargo, tankers, passenger and so on). Hide older than: drop ships not heard for that long. Trails draws each ship's recent track. Names writes the ship name on the map. Only with position hides ships that have not yet sent a position. Find searches name, MMSI (the ship's nine-digit radio number), call sign and destination. Export CSV saves the table as a spreadsheet file."],
  aismap: ["AIS map", "Your own position (set in the ADS-B tab) is marked. Ships are coloured by type and point the way they are heading. Drag to move the map, wheel or the + / − buttons to zoom, Fit zooms to all ships. Click a ship to see its details underneath. The map picture needs internet; without it you still get the ships on a plain grid."],
  aistable: ["AIS table", "One row per ship. Click a column heading to sort (click again to reverse). Click a row to highlight the ship on the map. Faded rows have not been heard for several minutes. Distance and bearing are from your position."],
  canvas: ["CANVAS", "A small satellite of the University of Colorado that measures how lightning's radio waves reach space. It sends short packets at 9600 baud on 437.250 MHz. AndySDR checks every packet with its check sum, so what you see is what the satellite sent. The cards show what the newest one says: sunlight or shadow, battery, which way it points, how fast it turns, temperature, and whether its lightning instrument is on. Press a line below for all its readings and the packet itself. The order of the readings comes from the team's own decoder at SatNOGS. It gives most numbers without a unit; AndySDR adds one only where it could be proved, and shows the rest as sent. Tick Record every pass and the discone receives it by itself; it waits while you are tuning the discone, and ISS pictures come first. High passes do best. Readings CSV has one line per packet with every reading, older packets too; Packets CSV has the packets as they came."],
  space: ["Space data", "Readings from AO-73 (FUNcube-1), a 10 cm satellite built by AMSAT-UK, on 145.935 MHz. The cards show its newest frame: battery, solar power, temperatures, and whether it is in sunlight or in the Earth's shadow. The curves are its last trips round the Earth, one reading a minute; the shaded parts are the dark side. The black and silver metal bars are its science experiment: they warm and cool at different speeds because of their surface. Tick Record every pass and the discone receives it by itself; it waits while you are tuning the discone, and ISS pictures come first. Both CSV files keep growing with every pass."],
  zomb: ["Zombie satellites", "Old satellites that were declared dead years ago, yet their transmitters still switch on - usually when sunlight lights their solar panels. The list shows which are above your horizon, when the next one rises, and the Doppler-corrected frequency to tune. Pick the receiver in Listen with (RSP2 if the discone is plugged into it), then press a ▶ frequency button during a pass: it tunes there and follows the Doppler shift by itself for up to 25 minutes (Stop listening ends it sooner; tuning the RSP2 yourself also ends it). A bare carrier is heard as a whistle in USB. Most of them send only a steady carrier - a whistle that glides down in pitch as the satellite passes - so it is easy to miss; use the 137 MHz dipole aerial if you can. AndySDR also watches the spectrum and logs a possible carrier when a steady signal at least 6 dB above the noise sits within 2.5 kHz of where the orbit says it should be. Needs your position set (and, for the discone dongle, switched on in DISCONE DETAILS), and an internet connection for the first orbit download. AO-7 is by far the easiest: its Mode B beacon is on 145.972 MHz."],
  zombpos: ["Zombie satellites: my position", "Type your latitude and longitude as decimals (e.g. 51.5074 and -0.1278; west of Greenwich and south of the equator are negative) and press Set. It is shared with the satellite scheduler and ADS-B, so you only need to do it once."],
  rtty: ["RTTY", "Radio teletype: text sent as two alternating tones. The German weather service (DWD) sends sea forecasts and weather reports this way on 4583, 7646 and 10100.8 kHz (USB). Tune one (the HF weather button on the MEMORY page adds them) and press Start RTTY. Lines appear with the time and frequency, newest at the bottom. A dot (·) marks a character that could not be read; garbled letters mean a weak signal. Save text keeps everything shown as a .txt file; Clear empties the list."],
  decfilter: ["Show (decoder log)", "Every receiver writes into this one log. The box picks whose lines to show: the receiver on screen (follows the RX box at the top), all of them, or one receiver. Hidden lines are not lost, they come back when you change the choice."],
  hfwx: ["HF weather", "One click adds 12 weather channels to a bank: DWD (German weather service) weather fax on 3855, 7880 and 13882.5 kHz, DWD text forecasts by RTTY on 4583, 7646 and 10100.8 kHz, and VOLMET aviation weather read out by voice - Shannon on 3413, 5505, 8957 and 13264 kHz, RAF on 5450 and 11253 kHz. All are upper sideband (the dial for fax and RTTY sits 1.9 kHz below the listed frequency). Press the channel's PLAY button: fax and RTTY start their decoder by themselves (fax pictures go to WEATHER IMAGES), VOLMET is just listened to. Lower frequencies (3-5 MHz) work at night, higher ones (10-14 MHz) by day. Frequencies already in memory are skipped, so pressing it twice adds nothing new; a bank you have already filled keeps its name."],
  import: ["RadioReference UK import", "On radioreference.com open a UK county/agency database page and use its CSV download (premium) – or select the frequency table on the page, copy it and save it as a .txt file. Choose the file, pick the bank, and Import. AndySDR recognises Frequency, Alpha Tag, Description, Mode, Tag and Tone columns, converts FMN/AM/DMR/P25/NXDN/TETRA modes, and attaches the right decoder. Talkgroup lists (Decimal/Alpha Tag) are stored as talkgroups. Only the chosen bank is filled (100 channels) unless you raise 'using … bank(s)', which carries on into the following empty banks - banks you already use are never touched. The bank then shows the database file name, the file's date and when it was imported."],
  decoders: ["Decoders", "Pick what to decode on the current frequency. Digital voice uses DSD-FME (choose DMR, P25, NXDN, dPMR, YSF, M17, D-STAR or Auto; if a DMR or dPMR signal shows sync but only garbage, try the Inverted entry). AndySDR also centres the signal for the decoder automatically so a dongle's tuning error doesn't break decoding; pagers use multimon-ng (POCSAG & FLEX); WEFAX, SSTV and ADS-B aircraft tracking (1090 MHz, see the ADS-B tab) are built in; Meteor-M LRPT records the satellite pass and hands it to SatDump. Decoded text appears in the log and on the LCD bottom line; pager messages are also listed in the PAGER MESSAGES tab. Memory channels can start their decoder automatically."],
  biaspanel: ["Bias-T panel", "Shows whether the bias-T (antenna power) is on and can reach your antenna (RSP2: Antenna B only), the receiver noise floor over the last two minutes, and receiver overloads. No SDR can measure the current it supplies, so a drop in noise floor is used to spot lost power. 'Run power check' switches bias-T off for 6 s then on for 8 s and tells you how many dB the powered antenna or LNA adds - if there is no change, nothing is being powered. Do not run it during a scheduled capture."],
  receiver: ["Receiver", "Choose which SDR to use: every SoapySDR device (RTL-SDR/Nooelec, SDRplay RSP1A/RSP2/RSP2pro/RSPdx/RSPduo, Airspy, HackRF, LimeSDR, Pluto…), rtl_tcp servers on other machines, or the Simulator for practice. Sample rate sets how wide the waterfall is. Antenna picks the input (RSP2: Antenna A, B or Hi-Z). Device switches (bias-T, notch filters, direct sampling) appear underneath automatically."],
  capture: ["📌 Capture (save an unknown signal)", "Shown while you view the discone. When a signal will not decode, or Auto ID cannot name it, press Capture. AndySDR saves the 10 seconds before you pressed and the 20 seconds after: the raw radio data (IQ), the sound and a picture of the spectrum and waterfall, with what Auto ID guessed and which decoder was running. Find them in the UNKNOWN SIGNALS tab (under PICTURES & AUDIO): play the sound, name it, add notes, download the IQ for Inspectrum / URH / SDR#, or press Open to tune back to the frequency. Each capture takes about 60 MB. Tune the discone to the signal first, with the sound playing on the screen."],
  autoid: ["Auto ID (automatic signal identification)", "When ticked, AndySDR analyses whatever you are listening to and shows what it is next to the VFO: DMR (it spots the 30 ms TDMA bursts), P25, NXDN, dPMR, pagers (POCSAG/FLEX), APRS, DTMF, SSTV, WEFAX, TETRA, TETRAPOL or analogue voice (with any CTCSS tone). It then switches to the right mode and starts the matching decoder by itself, and stops it again when the channel goes back to voice. SSTV pictures are caught from their very first line. A decoder you pick yourself, or one stored on a memory channel, is never overridden. It also picks the right analogue mode: it tells FM, AM and upper/lower sideband apart from the signal itself and switches to NFM, AM, USB or LSB (after two readings in a row, so one odd second changes nothing). It only does that when the evidence is clear - a carrier with nobody talking is left alone - and never over a mode you chose by hand with the MODE buttons until you tune somewhere else. WFM (broadcast) and CW are never changed. Untick to turn it off."],
  morsebox: ["Morse code decoder", "Press the MORSE key (DECODE row) to open this box. AndySDR switches to CW mode and reads Morse from the audio: it finds the pitch of the tone by itself, follows the sending speed (about 5-50 WPM) and prints the letters on the ticker tape, newest on the right; the box underneath keeps everything decoded. SPEED, TONE and SIGNAL show what it hears and the green light flashes with the keying. Click a popular frequency to tune it – most activity is near the QRP spots (7.030, 14.060 MHz), the IARU beacons (14.100, 28.200 MHz) and aviation NDB beacons (190-530 kHz). Weak or very fast signals decode with mistakes (shown as ¿); a clean tone with the signal 15 dB or more above the noise works best. SENT BY says how the Morse is being sent, from its timing (needs about 30 clear dots and dashes): Machine (computer, beacon or memory keyer – everything exactly in step), Operator (paddle) – an electronic keyer with hand-timed spacing, Operator (bug) or Operator (straight key). STATIONS HEARD lists each callsign that follows DE, with its country from the callsign and whatever the station itself sent: Op (name), QTH, Rig, Pwr, Ant, the RST it gave and its locator (then distance and bearing from you); nothing is looked up on the internet. On the IARU / NCDXF beacon frequencies (14.100, 18.110, 21.150, 24.930, 28.200 MHz) BEACON NOW names the beacon whose 10-second turn it is and the next one. ✕ hides the box but decoding carries on; ■ Stop ends it."],
  ft8map: ["FT8 world map", "Every station heard in the last hour that has sent its grid square, drawn where it is, with a line from you (your position: ADS-B tab). Blue = calling CQ, green = in a contact. The buttons at the top right of the map are labelled: ＋ Zoom in, － Zoom out and ⤢ Whole world (the mouse wheel also zooms, drag moves the map, double-click zooms in there). Stations in the same grid square are spread round it on short lines so each can be clicked. Click a station, or a callsign in the list, and the panel on the right shows everything heard from it: country, locator, distance and bearing, bands and modes, who it is in contact with, reports, its last messages, and links to its QRZ.com profile (name, location, often its transceiver) and PSKReporter. In the list below the map, click the Distance heading to put the furthest stations first, click it again for the closest first, and a third time to go back to newest first. To keep FT8 running whenever the radio is idle, choose “listens to FT8” under Settings → Scheduler → When idle: the band then follows the time of day (10-17 m around midday, 20 m afternoon and evening, 40/80 m at night) and moves on after 15 minutes if a band is quiet. The map comes from OpenStreetMap, so it needs the internet; the dots work without."],
  ft8tab: ["FT8 / FT4", "Weak-signal amateur digital modes. Pick a band and press ▶ FT8 (or ▶ FT4): AndySDR tunes USB to the dial frequency and decodes every 15 s UTC slot (FT4: 7.5 s). It also starts by itself when you tune or scan onto an FT8/FT4 channel from the band plan and something is on the air. The PC clock must be accurate. CQ only hides everything except stations calling CQ. From/Grid are read from the message; Country comes from the callsign prefix and Distance (with compass direction) from the grid square and My position (set on the ADS-B tab). A station that sent its grid earlier keeps its distance on later messages. ▶ WSPR tunes the chosen band's WSPR frequency (e.g. 14.0956 MHz) and decodes the beacons every 2 minutes (on the even UTC minute): each spot shows the station, its locator, its power in dBm (often milliwatts) and the signal-to-noise ratio, in the same list and on the same map."],
  prop: ["Propagation", "How many different stations were heard on each band in each UTC hour, from FT8, FT4 and WSPR – the ionosphere at a glance. The high bands (10–17 m) light up around midday, 20 m in the afternoon and evening, 40 and 80 m after dark. Hover a square for the number of stations, the furthest one and the decodes per mode; the current hour has a coloured outline. Pick an earlier day (14 are kept). It fills itself whenever FT8 or WSPR runs – choose Settings → Scheduler → When idle → listens to FT8 and the idle radio hops bands by the time of day, alternating FT8 and WSPR on open bands."],
  wfsize: ["Spectrum / waterfall size", "Each box has its own handle. Drag the small bar between the spectrum and the waterfall to make the spectrum taller or shorter, and the small bar under the waterfall to size the waterfall (double-click either bar to reset both). The Waterfall menu picks a fixed waterfall height – Small, Medium, Large or Huge – and Auto fills the space that is left. Once you size a box the panel grows with it and the page scrolls. Reset size puts both back to normal. Your choice is remembered."],
  acars: ["Aircraft text (ACARS)", "ACARS is the airlines' text messaging with aircraft: position and weather reports, flight times (out, off, on, in), maintenance data and short messages. In the UK it is on AM channels around 131 MHz – 131.525, 131.725 and 131.825 are the busiest. Press ▶ Start ACARS (or the ACARS key) and tune one; AndySDR switches to AM and lists what it reads: aircraft registration, flight number, the two-letter label and the message. Click any message to open its details: the aircraft (type, owner and a photo), the flight's route from and to, the airports the message mentions and what that kind of message is – looked up online (only the registration, flight number and airport codes are sent). Click a frequency button to tune it. A block with a damaged character is repaired when it can be, otherwise it is dropped, so a weak signal gives fewer messages rather than wrong ones. Link tests and acknowledgements have no text – tick Hide link tests to hide them. Messages are saved to a CSV file each day, and Export CSV saves the list. ▶ Start VDL2 does the same job for the newer digital link on 136 MHz (UK: 136.975 MHz is the busiest, then 136.725 to 136.925): it reads the 25 kHz wide data signal and lists the ACARS messages inside it, marked VDL2 next to the aircraft. Pick a VDL2 frequency button, wait for a burst – the line at the top counts bursts and frames. VDL2 needs a reasonably strong signal (a short airband or wideband VHF antenna and a clear view); the receiver is set to the 25 kHz digital mode automatically."],
  stdc: ["Inmarsat-C (STD-C) ships' safety messages", "The same L-band antenna as AERO also receives Inmarsat-C: the Enhanced Group Call (EGC / SafetyNET) broadcasts every ship's terminal listens to - weather warnings and forecasts, navigation warnings, search and rescue, piracy reports. Pick 'STD-C ships' safety (EGC)' in the rate box (or press the 1537.100 button, a channel listeners report for Alphasat 25°E - check the waterfall for a hump about 2 kHz wide, the channel can move), then ▶ Start. SatDump's Inmarsat-C decoder does the work; each message appears in the decoder log and in HISTORY as Inmarsat-C with its priority, service and area."],
  aero: ["Inmarsat AERO (aircraft messages by satellite)", "Aircraft far from land (and many airliners everywhere) send their ACARS text through Inmarsat satellites on 1545 MHz. From the UK the satellite is Alphasat at 25°E, low in the south-east sky (see Where to point an L-band antenna). AndySDR reads the continuous signal the satellite sends down to the aircraft - the ground station's side of the conversation - using SatDump's Inmarsat decoder, and lists the messages here marked AERO. You need an L-band antenna: an active patch (RHCP, 1525-1660 MHz) with its LNA powered through bias-T. On the RSP2 use Antenna B and switch the bias-T on; a discone or any DC-grounded antenna must NOT be on bias-T. Steps: 1) point the patch at the satellite and tilt it as the calculator says; 2) press a channel button (or click a narrow carrier on the waterfall near 1545-1547 MHz - the channels move, so look for a thin vertical line, about 1 kHz wide for 600 and 1200 bit/s and 10 kHz wide for 10500); 3) press ▶ Start AERO. AUTO RATE tries 1200, 600 and 10500 bit/s for about a minute each until the decoder locks; if you know the rate, pick it. 4) If the status says 'Carrier found ... Hz from the cursor', press ⌖ Centre on carrier: AndySDR measures where the carrier is to within a few Hz and moves the tuning onto it. The LED is green when the decoder is locked (LOCKED), amber when a carrier is there but nothing has locked yet. While locked, watch the bit-error rate: below 0.22 is good. To fine-tune the antenna, turn and tilt the patch slowly a few degrees at a time, wait ten seconds after each move, and keep the position with the lowest error rate and highest SNR (rotating the patch also finds the best polarisation). Voice calls are not decoded. Only the forward (satellite to aircraft) channel is received. Receiving the messages is for your own interest: do not pass on what you read, and see the Ofcom guidance on the Wireless Telegraphy Act before you leave it running."],
  hunt: ["Weather balloon hunter", "The scheduler job 'Weather balloons: find & track' looks for radiosondes by itself. Every minute it asks SondeHub (the amateur balloon-tracking network, internet needed) which balloons are in the air within 350 km of My position, and tries their frequencies first - so it does not need to see the signal on the waterfall. It also sweeps 400-406 MHz for any it does not know about. Once frames decode it tracks the balloon and nudges the RF gain to where the most frames come in. The display shows what it is doing; new balloons from SondeHub appear as messages."],
  sondemap: ["Balloon map", "Every weather balloon in the air within 350 km (from SondeHub, refreshed each minute) and every one AndySDR has decoded itself (green ring, with its track), with a dashed line from you. The list beside it gives each balloon's frequency, distance and direction, height and whether it is still climbing or falling, plus the weather it is measuring - temperature, humidity, pressure and the wind it is drifting with. Click a balloon in the list to tune it and start the decoder. The map comes from OpenStreetMap (internet)."],
  sonde: ["Weather balloons (radiosondes)", "A radiosonde is the small box a weather balloon carries up to 30 km. It sends its GPS position every second on 400.15–406 MHz. The Met Office launches from about 11:00 and 23:00 UTC at several UK sites. Tune one (use SRCH, or watch the waterfall for a signal about 10 kHz wide) and press ▶ Start sonde decoder: AndySDR switches to narrow FM, 16 kHz wide, and lists every balloon it hears with serial, position, height, speed, climb, heading and satellites, plus the distance and bearing from you when My position is set (ADS-B tab, or a USB GPS unit). Click the position to see it on a map (internet needed). Only Vaisala RS41 sondes are read; other makes (DFM, M10, iMet) are ignored."],
  gps: ["USB GPS unit", "Plug in a USB GPS unit (a GPS 'puck' or dongle that appears as a COM port), tick the box and AndySDR fills in My position by itself – for satellite passes and the ADS-B distance and bearing. Leave Port on Auto-find, or pick the unit from the list (★ marks likely GPS units). The chip shows Fix and the number of satellites once it has a position; the first fix can take a few minutes, and it works best near a window or outdoors. By default it checks once a day (then lets go of the unit); the Check menu can make it every hour, or all the time so it follows you if you move. While this is ticked it replaces any position you typed in."],
  phonelayout: ["Phone layout", "On a phone (or a small tablet held upright or sideways) AndySDR switches to a layout made for thumbs. Four buttons along the bottom: RADIO (the display, then big Down and Up buttons that repeat when held with a STEP slider right under them, so you tune and watch the frequency on the same screen; further down Scan / Search / Skip, and Volume, Squelch and RF gain sliders), MEMORY (your channels as cards – tap the frequency to tune it and jump back to the radio), WEATHER (Pictures, and Passes and schedule) and MORE (every other screen, plus the Phone / Full layout choice). The spectrum options are tucked behind one button so the waterfall gets the room. Tablets and PCs keep the full layout; if a phone is showing the full layout by choice, the Phone layout button brings the phone one back."],
  rx2: ["2nd Receiver screen", "Everything about the Nooelec (the second receiver) in one place. The big banner says in plain words what it is doing: SWITCHED OFF, READY (waiting for the next pass, with a countdown), RECORDING (a pass is being received right now), LIVE VIEW (a test you started) or PROBLEM (with what to do). Under it: which dongle it is, the next pass, the signal right now, and how the last pass went. 'Check it' opens the dongle for a moment to prove it works; Settings jumps to the gain and device settings in the Scheduler. The same status also shows as a thin strip under the tabs on every screen."],
  rx2live: ["Live view and signal meter", "While a pass is being recorded this shows the Nooelec's own spectrum (the trace) and waterfall (the scrolling picture) around the satellite frequency. The red box is where the signal should be. The bar and number are how far the signal stands above the background noise: under 1.5 dB nothing, 3-5 weak, 5-8 good, over 8 strong. 'Best so far' keeps the highest reading so you can compare antenna directions - press 'Reset best' between tries. To aim the antenna without waiting for a satellite, choose the aircraft (ACARS) frequency and press Watch live: it records nothing and a real pass always takes over. Pick how long to watch (90 seconds up to an hour, or until you stop it), and tick Tone to hear a note that rises as the signal gets stronger, so you can turn the antenna without looking at the screen. Planes only transmit now and then, so wait for a few bursts at each heading before you compare. A V-dipole is not very directional, so being a few degrees out hardly matters. USE BOTH RECEIVERS: Meteor's signal spins as it travels, and a straight antenna loses it for a moment each time the spin turns away - that is what leaves black bands across a picture. Two aerials pointing different ways rarely lose it at the same moment, so with this ticked the main radio records the pass as well and the frames each receiver heard are put together afterwards into one fuller set of pictures. The main radio stops scanning while the satellite is overhead, and each pass uses about twice the disk space until the pictures are made."],
  rxstrip: ["Receiver status strip", "Shows both receivers on every screen: the main one (for example the RSP2 Pro) and what it is doing - tuned to a frequency, scanning, searching or recording - and the second one (the Nooelec) with its state: switched off, ready with a countdown to the next pass, recording or a problem. Click the second one to open its screen."],
  mempages: ["Memory pages", "The saved stations are shown a page at a time so a long list is easy to handle. Use Prev / Next or tap a page number; 'Show … per page' changes how many are on a page (it is remembered on this device). The list jumps to the page of the station that is playing."],
  satrx: ["Second receiver (137 MHz Meteor)", "Lets a cheap RTL-SDR dongle – for example a Nooelec NESDR SMArt v5 on its own 137 MHz antenna – record the Meteor-M N2-3 / N2-4 pictures while the main receiver (the RSP2 Pro) stays free for listening, scanning and decoding. Plug the dongle in, tick 'Use a second receiver' and press 'Check it' (it opens the dongle for a moment and says what it found). The dongle is opened only while a pass is being recorded and let go of afterwards. RF gain is its own setting: 'Use this gain' always uses the number you type; 'Learn the best' starts there and tries a little lower and higher on successive passes, keeping what gives the strongest signal (see the Pass report, where passes recorded on it are marked '2nd rx'). Bias-T powers an antenna amplifier through the coax – leave it off unless you have one that needs it. If the dongle is missing, is the same one the main receiver uses, or will not open, Meteor passes simply go to the main receiver as before. It records only the 137 MHz Meteors; ISS, Metop and GOES stay on the main receiver. If both Meteors are overhead together, the second receiver takes one and the main receiver the other."],
  geolook: ["Where to point an L-band antenna", "For satellites that stay in one place in the sky (Inmarsat, Elektro-L, Meteosat, GOES) this works out where to aim a fixed antenna from My position. Aim = the compass bearing (from TRUE north - a compass reads magnetic north, within a degree or two in the UK). Height = how many degrees above a flat horizon. Tilt = how far to lean a flat patch antenna back from lying flat so its face looks at the satellite. Satellites below your horizon are marked as such. Type any longitude in the box (degrees east, west is negative) to work out one that is not listed. A clear view towards the satellite matters most - trees and buildings in that direction weaken the signal. Iridium satellites move across the whole sky, so for those point the patch straight up. Operators do move satellites between slots, so treat the list as a starting point."],
  passreport: ["Pass report", "One line for every satellite pass AndySDR records: when, the highest the satellite climbed, the RF gain used, how far its signal stood above the noise (Signal, in dB – bigger is better) and what came out (pictures, or none). Meteor pictures are made a few minutes after the pass ends, so the newest line says 'processing' for a while. Use it to find the RF gain that works best: open a satellite's Options and choose RF gain on passes – 'Use the RF GAIN knob' (default), 'Fixed value', or 'Learn the best'. Learn the best tries a little lower and a little higher than its best gain on successive passes, compares the signal (corrected for distance, so low and high passes can be compared) and keeps the winner, re-checking now and then in case things change; passes below 20° do not count. The Use button copies the best gain found so far into a fixed value. The hardware AGC, if you turn it on, overrides all of this. The same lines are in the diagnostics zip (satellite-passes.jsonl). Fill is how much of the picture is filled in: the share of scan lines that hold data, from the first to the last line (the low start and end of a pass are not counted). A fuller picture means fewer black bands; if both receivers recorded the pass, the figure after merging is shown too. The small figure beside it (for example 6/8 good) is how many of the pictures measured are at least half filled in - the median alone can look respectable when only two or three pictures are actually worth keeping. Frames is the more useful column of the two. Every Meteor frame carries a number that counts up whether or not you hear it, so AndySDR can tell how many of the frames the satellite sent while it was in reach actually arrived: 61% means you missed four frames in ten. Those frame numbers are also a clock, so the run of frames can be laid over the signal trace from the same pass, and the figure beside the percentage - 'to 2.7 dB' - is the weakest signal that was still producing frames. That is the real threshold for this receiver and this aerial, measured on the day rather than guessed at from whether pictures came out, and it is the number to watch when you change an aerial, add a filter or move a lead. It is left blank when too few frames arrived to place them in time, or when they arrived too steadily to tell one moment from another - no figure is better than an invented one."],
  antennamap: ["Antenna map", "A picture of where in the sky your antenna hears the satellite well and badly. The centre is straight overhead, the outer ring the horizon, north at the top. Each dot is a moment during a recorded pass, coloured green (strong) to red (weak) after allowing for the satellite being further away when it is low. Red on one side means the antenna is weak that way – turn or tilt it and watch the map over the next few passes. It needs a few passes recorded with this version before it has anything to show."],
  satauto: ["Satellite auto-capture", "Tick Record on a satellite and AndySDR predicts every pass over your position for the next 4 days (listed day by day) (set it with My position or 📍), tunes at acquisition of signal, follows the Doppler shift if Follow Doppler is ticked (open a satellite's Options button for that, minimum elevation, days, dates and RF gain), runs the right decoder and stops when the satellite sets – then puts the radio back as it was. ISS SSTV listens on 437.550 MHz FM with the discone and comes before everything else, so for a pass the discone leaves what it is doing and goes back afterwards; Meteor-M N2-3 and N2-4 are LRPT on 137.900 MHz (switch to 137.100 if the satellite moves); GOES-19/18 are 1694.1 MHz HRIT from geostationary orbit – AndySDR says honestly when the satellite is below your horizon. Tick the days of the week you want (none ticked = every day) – you never type a time, AndySDR starts each capture only when the satellite is actually above your horizon. Minimum elevation hides low, weak passes. Orbit data (TLEs) is downloaded from CelesTrak and refreshed automatically. A capture you add by hand takes priority over the satellites, except over SSTV pictures, which come first. Only satellites you can actually receive from your position are listed (the GOES satellites over the Americas are hidden in the UK). NOAA 15, 18 and 19 (classic 137 MHz APT) were retired in 2025. From the UK the weather pictures you can receive are Meteor-M N2-3 / N2-4 (137 MHz LRPT – a simple turnstile or V-dipole antenna and an LNA are enough) and Metop-B / Metop-C (1701.3 MHz AHRPT – needs a dish, an L-band LNA and the 6 or 10 MS/s sample rate). Meteor-M rows have a Both receivers tick box (when the second receiver is switched on): ticked, the RSP2 and the Nooelec both record every pass of that satellite and the frames are merged afterwards; unticked, the Nooelec records it alone. Until you tick or untick it, a satellite follows the setting on the Receiver 2 screen."],
  sched: ["Scheduler", "Captures that run by themselves at set times – ideal for weather fax charts, ISS SSTV events and Meteor-M satellite passes. Pick a station from Quick pick (or type a frequency), choose what to do (WEFAX, SSTV, LRPT, record…), the start time on this PC's clock and how long, and either tick days of the week or pick a single date. At the start time AndySDR stops scanning, tunes, runs the decoder; at the end it saves the pictures and puts the radio back exactly as it was. Only one capture can run at a time: if two overlap, the one with the higher Priority takes over the radio (satellite passes count as High) and an interrupted capture carries on afterwards if time is left; overlaps are flagged with ⚠ and listed above the table. ▶ Now runs one straight away. AndySDR must be running (it can run as a server in the background). If a timed capture is set to the same frequency and job as a satellite AndySDR already tracks, it says so and offers to switch it off. That is not an ordinary clash: the timer cannot follow the satellite, it holds the radio whether or not anything is overhead, and because it usually starts first it takes the pass away from the tracking that would have done it properly - a daily capture on 137.900 once left four minutes of a ten-minute Meteor pass. Switching it off loses nothing."],
  bppick: ["Plan › Band › Section", "Drill down through the UK band plan: pick a Plan (amateur, aviation, marine, PMR…), then a Band in it, then a Section (sub-band or key frequency). Tune goes there in the right mode and step; Search section loads it into the Live Activity search; 'Add key frequencies to bank' stores every key frequency in that band (e.g. marine Ch 16/70/AIS, airband 121.5/123.1) into the memory bank you choose. Clicking a coloured strip on the spectrum or a band name in the list also selects it here. Tap the coloured plan buttons underneath to show or hide each plan on the spectrum."],
  lbandlog: ["L-band activity log", "Every carrier the L-band scan has seen, newest first: its frequency, the kind of signal (ship data, aircraft data, AERO-H or a voice/call channel), the strongest level seen, how long it has been active and when it was last heard. Lock follows one carrier as it drifts and keeps its entry updated; a voice/call channel is shown as active but never decoded. The log is kept on this computer; Clear log empties it."],
  lay2: ["Screen layout", "Wide puts every control - frequency display, signal meter, knobs, keys and quick buttons - in one panel down the left that stays put, and gives the rest of the screen to the spectrum and a tall waterfall; the knobs and keys are bigger. Classic is the earlier arrangement with the radio across the top. On a narrow window or a phone the Classic arrangement is used automatically. Each computer remembers its own choice."],
  wfpal: ["Waterfall colour", "'SDR++ (classic)' is the same colours as SDR++: dark blue noise, then light blue, white, yellow and red as signals get stronger. The colours the waterfall is painted in, weakest to strongest signal. 'Match the style' follows the colour style you picked; or choose Blue, Ice, Emerald, Purple, Magma, Rainbow or Grey. Each computer remembers its own choice. The waterfall keeps recording while the window is moved, covered or minimised and fills in what you missed when you come back."],
  bandplan: ["Band plan size", "Shows the UK band plan as coloured strips across the top of the spectrum and in the band map above it. Off hides it; Small shows main allocations only; Medium adds sub-bands (e.g. 2 m FM simplex) and markers for key frequencies (Ch 16, 121.5, APRS…); Large makes the strips bigger and names the key frequencies. Each computer remembers its own choice."],
  vfo: ["VFO bar", "The VFO is the frequency you are tuned to. This bar shows it, which UK band and sub-band it is in, and – if the band normally uses a different mode or step – a 'Use' button that sets them for you. The red line and red VFO flag on the spectrum mark the same frequency. They move as soon as you do; the radio catches up a moment later. To tune one number at a time, scroll over it on the display, or click its top half (up) or bottom half (down). Click MHz to type a frequency."],
  bandmap: ["Band map", "The whole radio spectrum the receiver can tune (e.g. RSP2 Pro: 1 kHz to 2 GHz) on one strip, split into named zones (FM broadcast, Airband, 70 cm …) so you can read where you are – each zone is stretched to the same kind of width, so it is not one even scale. Coloured by who uses it (see the legend in the UK BAND PLAN tab). The red needle is your VFO and the white box is the part the spectrum display is showing. Hover to see a band's name; click a band to jump there in the right mode and step."],
  bptab: ["UK band plan list", "Every UK allocation, amateur sub-band and key frequency the receiver can tune (e.g. RSP2 Pro: 1 kHz to 2 GHz). Type a name or a frequency (e.g. 156.8) to find it, pick a category or click the coloured legend, untick sub-bands for the big picture. Tune goes straight there in the right mode; Search loads the band into the Live Activity search so you can find everything active in it. 'Where am I?' lists the bands your VFO is in."],
  mesh: ["MeshCore messaging", "Text chat over the MeshCore LoRa mesh. Your SDRs can only receive, so AndySDR sends and receives through a MeshCore companion board (Heltec V3/V4, RAK4631, T-Deck, T-Beam, Xiao…) flashed with Companion firmware from flasher.meshcore.co.uk – USB Serial firmware for a cable, Bluetooth or Wi-Fi firmware otherwise. Plug it in, pick its COM port (★ = looks like a radio board) and press Connect; AndySDR reconnects by itself next time. Channels on the left: Public and any #hashtag channel anyone can join (+ Join, e.g. #uk), or private channels with a shared key. Contacts are nodes heard advertising – click one for a private, end-to-end encrypted message (✓ = sent, ✓✓ = delivered). Send advert announces you to nearby nodes. UK users normally use the UK/EU narrow preset (869.618 MHz, 62.5 kHz, SF8, CR8) – licence-exempt, the board keeps to the power and duty-cycle limits. Watch on SDR tunes your receiver to the mesh frequency so you can see the packets on the waterfall. Messages are kept in %APPDATA%\\AndySDR\\meshcore_messages.jsonl and work from remote PCs and phones too."],
  adsb: ["ADS-B aircraft (1090 MHz)", "Tracks aircraft that broadcast ADS-B (nearly every airliner and many smaller aircraft). Press ▶ Start ADS-B: AndySDR tunes to 1090 MHz, centres the receiver exactly on it and decodes the aircraft messages itself – no other program is needed. The table shows callsign, hex address (ICAO), airline and country (from the callsign/address), altitude, speed, heading, climb rate, squawk, distance from you and how long ago it was heard; click a heading to sort. The map shows each aircraft as a plane pointing the way it is flying, coloured by height (yellow-green = low, green = middle, blue = high) with a trail behind it. Squawks 7500, 7600 and 7700 flash red and pop up a warning. You need a receiver running at 2 MS/s or more (any SDRplay RSP, RTL-SDR, Airspy, HackRF) and an antenna that works at 1090 MHz – a short 6.9 cm whip or a proper 1090 MHz collinear, as high and clear of buildings as you can get it. Use the RSP's Antenna A/B (50 Ω) socket, not Hi-Z. Turn RF GAIN up fairly high; if you see lots of messages but few aircraft, turn it down a little. Press Stop (or tune somewhere else) to go back to normal scanning. With the Simulator receiver you get ten practice aircraft."],
  adsbopts: ["ADS-B options", "Receiver: which radio listens for aircraft - the discone's own dongle, the RSP2 (a 1090 MHz aerial on one of its inputs), or the ADS-B dongle (a spare RTL-SDR with its own 1090 MHz aerial, chosen under Settings > Receivers > Fifth receiver; then the RSP2 stays free for HF and the discone does VDL2). My position: type your latitude/longitude (decimal degrees, e.g. 51.5074 and -0.1278) or press 📍 Use my location. With it set the map shows range rings, the table shows each aircraft's distance, and positions come out faster and more reliably. Units: aviation (feet, knots, nautical miles) or metric. Street map downloads OpenStreetMap tiles from the internet (the radar-style map works offline). Trails and Labels switch the track lines and text on the map; 'Only with position' hides aircraft that have not sent a position yet; Find dims the others on the map."],
  adsbmap: ["ADS-B map", "Drag to move, mouse wheel or +/− to zoom, double-click to zoom in on a spot, ⌖ Fit to show everything. Click an aircraft for its details; click it again (or ✕) to let go. Rings are 'distance from you' (set My position first)."],
  topstatus: ["Status strip", "A live read-out across the top of the radio: LOCAL and UTC clocks (UTC is what weather-fax and satellite schedules use), the receiver in use (RX), what the scanner is doing (STATE – turns amber while scanning, searching or holding), the running decoder, and how many screens are connected (LINKS). NEXT PASS appears when a satellite is ticked Record in the SCHEDULER: it counts down to the next pass (name, time to go, highest point) and shows ● while one is being recorded; click it to open the scheduler."],
  leds: ["Indicator lights", "RX (green) – a signal is open on the squelch and you are hearing it. SCAN (amber) – scanning or searching; it flashes while sweeping and stays lit when stopped on a signal. DEC (blue) – a decoder is running. REC (red) – recording to a WAV file. LINK (green) – this screen is connected to the radio."],
  qbw: ["Bandwidth (WIDTH)", "How wide the receive filter is for the current mode. On the L-band receiver (Receiver 4) it is an extra channel filter in front of the STD-C decoder: Default leaves it off, 5-50 kHz narrows it around the carrier (the red box on the spectrum shows it). STD-C itself needs about 3 kHz, so keep it wider than that. Narrower cuts out neighbouring signals and noise; wider lets the whole signal through. The list shows the usual widths for the mode. AUTO follows the ★ suggestion, which AndySDR works out from the decoder that is running, what Auto ID has measured or recognised, and the channel spacing of the band you are tuned to (the reason is shown underneath). Pick a width yourself and it is remembered for that mode; pick Auto again, or press ★, to go back to the suggestion. Broadcast FM (WFM) is always 200 kHz. The red band on the spectrum and the FILTER read-out at the top show the width in use."],
  qmode: ["Mode buttons", "One click to choose how the signal is demodulated – no need to press MODE repeatedly. NFM/FM for most two-way radio, AM for airband, WFM for FM broadcast, USB/LSB for HF voice and weather fax, CW for Morse, DIG and DIG25 for digital signals (DIG25 is the wider one for TETRA and satellites). The current mode is lit."],
  qband: ["Band buttons", "Jump straight to a popular UK band with the right mode and tuning step already set: AIR (121.500 MHz), MARINE (channel 16), PMR446, 2M, 70CM, CB, FM BC, PAGER and weather SATS. Then step with ▲ ▼, press SCAN, or use SRCH to find what is active. The button for the band you are in stays lit."],
  qdec: ["Decoder buttons", "Start a decoder with one click: DMR, P25, NXDN, dPMR, M17 (digital voice), TETRA and TETRAPOL (network, call and message signalling), PAGER (POCSAG/FLEX), APRS (also DTMF/ZVEI/EAS), WEFAX, SSTV, LRPT (Meteor-M) and ADS-B (aircraft). AUTO (Auto ID) lets AndySDR identify signals and pick the decoder itself. OFF stops the decoder. A dimmed button means its program is not installed yet – see the DECODERS tab."],
  alerts: ["Alerts for the AndySDR Remote app", "Choose what the Android app may notify you about: a page for a capcode you starred, an aircraft squawking 7500 / 7600 / 7700, activity on the priority channel, or a scheduled capture starting. In the app, switch on Alerts on the connect screen. Send a test alert shows a notice on the tablet within a few seconds. The alerts are collected on this PC and fetched by the app over your own network."],
  checksys: ["Check my system", "Press Check my system and AndySDR looks over the things that most often go wrong, then lists them with the worst first: is a real receiver open (or only the simulator), is the SDRplay driver installed and its service running (RSP receivers), is the receiver being overloaded by strong signals, are the decoder programs installed, can other devices get through the Windows Firewall, is the remote password strong, is there disk space, is AndySDR up to date, are the satellite settings complete. Each problem says what it means and what to do; where a command is needed it is shown in a box with a Copy button (paste it into a Command Prompt run as Administrator). Nothing is changed by the check. Save diagnostics (zip) puts the result, the recent log files and your settings (the password is removed) in one zip – send it to whoever is helping you."],
  repeaters: ["UK repeaters", "The RSGB's list of UK amateur repeaters (about a thousand: 2 m, 70 cm, 4 m, 6 m and more; FM, DMR, D-STAR and Fusion). The PC downloads it by itself from ukrepeater.net the first time you open this tab and then every two weeks (or press Update list); if the internet is down the old list is kept. LISTEN MHZ is what the repeater transmits – the frequency AndySDR tunes. TONE is the CTCSS tone a radio needs to open the repeater if you transmit with your own radio (AndySDR only listens). Set MY POSITION (type it, press Use my location, or tick USB GPS in the Scheduler page – a plugged-in GPS unit sets it automatically) and the list sorts nearest first with the distance and compass direction; WITHIN limits it to a distance. The ▶ buttons tune the repeater in that mode – FM sets narrow FM, DMR / D-STAR / C4FM tune digital and start that decoder. ★ stores it in the memory bank chosen at the top right, with its tone; SCAN THESE puts the nearest 100 repeaters currently shown into the chosen memory bank (renamed NEAR REPEATERS; it replaces what was in that bank, after asking) and starts the scanner on just that bank, so AndySDR hops between your local repeaters and stops on any that are in use – set SQUELCH up first, and try Within 50 km with Mode FM. Press SCAN on the main panel afterwards to go back to scanning all your banks. STORE SHOWN IN BANK stores everything currently listed (up to 100, nearest first – try Within 50 km and Mode FM). Click a frequency to tune it. A ~ after the town means the keeper asked for privacy, so the position is only approximate. Tablet and phone show the same list through the PC."],
  ismcards: ["Weather cards", "Press ☆ next to any sensor in the list to show it as a card at the top of this tab, under a name you choose (Garden, Loft …). The card shows the temperature in large type with a trend arrow (↑ ↓ → compared with about an hour ago), plus humidity, pressure, wind speed and direction, gusts, rain and UV when the sensor sends them, and warns of a low battery. A card fades if the sensor has not been heard for 15 minutes. Starred sensors are kept on the radio PC, so every screen shows the same cards. Press ★ to remove a card."],
  ism: ["ISM sensors (rtl_433)", "Listens for the little wireless sensors around you using the free rtl_433 program on the receiver you already have open: garden and home weather stations, thermometers, fridge and pool sensors, tyre-pressure sensors (TPMS), doorbells, remote controls, energy monitors and smart meters – several hundred kinds. Press ▶ 433.92 MHz (the UK / Europe band) – or 868.3, 315 or 915 MHz – and each sensor is listed with its latest readings, signal strength and how often it has been heard. Many only send every 30–60 seconds, so wait a few minutes. Your receiver needs a sample rate of 250 kS/s or more (the usual 2.4 MS/s is fine) and a decent antenna for the band: a 17 cm whip for 433 MHz, 8.6 cm for 868 MHz. Tuning more than 1 MHz away stops it. Export CSV saves the table as a spreadsheet; sensors are also listed in the DECODERS log as they are heard. rtl_433 is downloaded with the other decoders (DECODERS tab, Download missing decoders)."],
  ismtable: ["Sensor list", "One row per sensor (device model + ID + channel), most recently heard at the top. Readings are whatever that sensor sends: temperature, humidity, pressure, wind, rain, battery and so on. Signal is the strength rtl_433 measured. A green dot row means it was heard in the last few seconds. Neighbours' sensors appear too. The list is kept in memory until you press Clear or restart AndySDR."],
  repmarks: ["Repeaters on the spectrum", "Turns on a blue tick and callsign on the spectrum for every UK repeater output in view (from the same RSGB list as the REPEATERS tab). Hover one to see its place, frequency, modes and CTCSS tone; click it to tune straight to it (FM in NFM, digital repeaters in DIG with DSD-FME). The drop-down limits it to repeaters within that distance of the position you set in the Scheduler or REPEATERS tab – choose all to see everything. Zoom in on a band like 2 m or 70 cm to see the callsigns. The marks sit on the band-plan strip, so Band plan must not be Off. The list downloads by itself the first time (needs the internet once)."],
  watchlist: ["Watch list", "Type the callsigns, radio IDs and talkgroups you want to be told about, one per line. M7FEP is one callsign; G4* is every callsign starting G4; 2356184 is a radio ID or a talkgroup with that number; TG235 means talkgroup 235 only. The moment one of them is heard on DMR, P25, NXDN or M17 you get a pop-up and a short beep on every screen that has AndySDR open, and the Android app sends a notification. The same person is only announced again after three minutes. Click the 🔔 beside anybody in Last heard to add or remove them. Turn the beep off with the Beep on this screen box."],
  lastheard: ["Last heard", "Every DMR, P25, NXDN or M17 transmission AndySDR decodes becomes one row: the time, who was talking (callsign and name from the RadioID list, or just the ID if they are not registered), the talkgroup it was sent to (or the person for a private call), the system (DMR slot, colour code, P25 NAC, M17 channel access number), the frequency and how long they talked. Newest is at the top; a dot marks a call in progress. Export CSV saves the whole list as a spreadsheet. Click a frequency to tune to it, a callsign to look it up on QRZ.com. 🔒 means encrypted – the IDs show but the speech cannot be decoded; 🚨 is an emergency call. The callsign list is downloaded by the PC itself from RadioID.net the first time, then refreshed every four weeks (or press Update callsign list now); if the internet is down the old list is kept. Talkgroup names come from the BrandMeister list and from any talkgroups you imported from RadioReference. The tablet and phone show the same list through the PC, so they need no download of their own. M17 stations send their callsign in the signal, so they are shown even without the list."],
  qjump: ["Tune / Digital / Tools pages", "The three buttons under the display switch the group of quick buttons below them, so nothing has to be scrolled. TUNE: mode, filter width and band. DIGITAL: your hotspot, the digital voice bands (DMR, P25, M17, TETRA) and the decoder buttons. TOOLS: notch filters, skip / lock-out, audio switches and the pictures, replay and recordings buttons. AndySDR remembers the page you used last. ⚙ CUSTOMISE hides the buttons you will never use: press it, tap any button to hide it, then press DONE; SHOW HIDDEN brings them all back. The list is kept on the radio PC, so the PC, the tablet and the phone all show the same buttons."],
  qhot: ["My hotspot", "Your saved hotspot (e.g. BlueDV with an MMDVM dongle). Press the big button to tune to it, switch to digital mode and start the decoder in one go – the callsigns and talkgroups your hotspot passes appear in the decoder list and under the frequency. The box beside it picks the network and mode. The BlueDV choices (all modes, BrandMeister DMR, Fusion, D-Star) open BlueDV and AndySDR hears what it sends over the air – a single mode locks on a little faster than ‘all modes’. FreeDMR closes BlueDV and AndySDR runs the dongle itself, playing the calls straight from the internet; set its talkgroups in Settings > Decoders. Hotspot off closes BlueDV (and AndySDR's own FreeDMR hotspot) so the dongle stops transmitting next to your receivers – from any screen, also remotely – and BlueDV is not started with AndySDR until you pick another choice. BlueDV cannot play the voice on the PC itself without an AMBE3000 stick, so AndySDR is what you hear it through. EDIT lets you change the name, frequency (MHz), colour code, timeslot and talkgroup; SAVE keeps them for next time. Keep RF GAIN low when the hotspot is close to the receiver."],
  qdigi: ["Digital voice band", "Pick DMR, dPMR, P25, M17, NXDN or TETRA (Airwave) from the list: AndySDR tunes to the bottom of that band, sets the mode and step for it and starts the matching decoder. SEARCH BAND then sweeps the whole band and stops on any activity so the decoder can lock on (SKIP moves on to the next one). TETRA and TETRAPOL show signalling only; encrypted voice cannot be decoded."],
  qnotch: ["Notch filters", "Cut an annoying steady whistle or carrier out of what you hear (it does not touch what the decoders receive). NOTCH is one filter you aim yourself: switch it on, then drag the slider until the whistle disappears – the pitch shows in Hz; NARROW removes only that pitch, WIDE also takes a little around it. AUTO listens for steady whistles, heterodynes and carriers in the audio and notches them by itself (up to three, released a couple of seconds after the whistle goes); speech passes through. Both work in every mode. The Hz are the pitch of the audio, not the radio frequency – to get rid of a carrier that is a different signal, move the receiver or narrow the WIDTH. The radio's own FM / DAB broadcast notches are separate switches under Device settings (RSP2 / RSPdx etc.)."],
  qlock: ["Skip / lock out", "Stops the scanner dwelling on something you don't want to hear. While it is stopped on a transmission (or searching) press SKIP and it carries straight on to the next channel – nothing is locked out, so it is visited again next time round. SKIP 10 MIN also carries straight on, but then ignores that channel for ten minutes; it is scanned again when the time is up (or when AndySDR is restarted). LOCK OUT is the permanent version (the L/O key): a memory channel stays locked out until you untick L/O in the MEMORY tab. UNSKIP clears all temporary skips and search lockouts at once – the number shows how many are being ignored and hovering lists them. Keyboard: N = skip to the next channel, I = skip for 10 minutes."],
  replay: ["Instant replay", "AndySDR keeps the last two minutes of everything you heard (silences left out). Press ⏪ REPLAY under the display, or Replay here, to hear the last 15 s, 30 s, 60 s or 2 minutes again – handy when the scanner passes a conversation you wanted. Keep as recording saves it as a normal sound file in the list below. Only what came through the speaker is remembered, so turn SQUELCH up just enough to hear stations, not noise."],
  qfiles: ["Files buttons", "IMAGES – shows the WEATHER IMAGES tab: every received picture (WEFAX charts, SSTV, satellite images) with the satellite or station name, frequency and time, and a Download button that saves it to the device you are using. RECORDINGS – shows the RECORDINGS tab: your sound recordings with Play and Download buttons. Both work the same on the radio PC and on remote PCs, tablets and phones."],
  meshsdr: ["MeshCore with just the SDR", "Receive-only MeshCore using your SDR – no LoRa board. Press Start listening (UK/EU narrow is 869.618 MHz, 62.5 kHz, SF8). NODES lists every repeater, room server, companion and sensor heard advertising, with its position (click it for a map). MESSAGES shows channel messages for the Public channel and any #hashtag channel you add (or a 32-digit key). PACKET LOG lists everything heard including encrypted direct messages (which cannot be read) and damaged frames. Needs a decent 869 MHz antenna; the SDR must run at 250 kS/s or more."],
  qtog: ["Audio & step buttons", "AGC – automatic RF gain. MUTE – silences this screen without touching the VOLUME knob. MONITOR – holds the squelch open so you can hear the background noise and set up the antenna or gain; press again to return to your squelch setting. STEP − / STEP + – smaller or larger tuning step (shown on the LCD)."],
  rx2panel: ["Receiver 2", "The second receiver, kept on screen whether or not it is doing anything, so you can see both radios at once. It is named after the actual hardware rather than a number. The coloured dot says what it is doing: grey off, green awake and waiting, blue a live view you started, red recording a pass. NEXT is the pass it is waiting for and how high it will climb, or the frequency while it is working. SIGNAL is how far the satellite stands above the noise right now, RF GAIN what the dongle is amplifying by, and ELEVATION how high the satellite is as it crosses. The trace and waterfall below only move while the dongle is open - the rest of the time it is asleep to leave the USB alone. 'Open its page' goes to the full Receiver 2 screen, with the live view, the gain test and the pictures from each pass."],
  brandmeister: ["BrandMeister talkgroups", "Changes which talkgroups BrandMeister sends to your hotspot (BlueDV with its dongle, Pi-Star, openSPOT and so on) without opening the BrandMeister website. Once only: in BrandMeister SelfCare open your profile, Security, API Keys, press Add and copy the key (keep it private). Type the hotspot ID that SelfCare lists under My Devices, paste the key and press Save: your static talkgroups appear. Pick or type a talkgroup and press Add, or press Remove next to one. BrandMeister applies a change within about a minute. To hear a talkgroup on AndySDR, tune to your hotspot's frequency in DIG with the DMR decoder."],
  trunking: ["Trunking – following a trunked system", "On a trunked system the conversation is not on the frequency you are listening to. One frequency, the control channel, carries a steady stream of signalling, and when somebody presses the key the system says in effect 'this call is on channel 17 for the next half minute'. A scanner that sits on the control channel hears nothing but data; one that sits on a voice channel hears one call in ten. To follow a conversation you have to move to the channel each call is given and come back afterwards, within a fraction of a second. Leave the radio on the control channel, choose one of the Trunked sub-modes, and AndySDR does that for you: the decoder reads the grants and asks AndySDR to retune, and AndySDR obliges. Where the call lands inside the slice of spectrum the receiver is already capturing, nothing is retuned at all - the radio simply listens to a different part of what it already has, which takes no time and misses nothing. That is where a wide receiver earns its keep: an RSP2 at 7.2 MS/s can hold a whole trunked site at once. A narrower receiver still works, it just has to move its hardware, which takes a moment and can clip the start of a call. Most DMR systems need a channel map, because the control channel talks in channel numbers rather than frequencies: put one line per channel in the Channel map box, the number first and then the frequency (451200000 and 451.2 both work). Without it the control channel is still decoded and you will see the grants go by, but AndySDR cannot know where to go. P25 systems usually need no map, because they broadcast the frequencies themselves. The talkgroup list is optional and only puts names to numbers in the log. The panel shows how many calls have been followed and where the last one was, which is the quickest way to tell whether a map is right. One caution: while trunking is on, anything that can reach the tuning port can retune the radio, so it only listens to this machine and only runs while a trunked sub-mode is selected."],
  gaincal: ["Find the best RF gain", "There is no single right RF gain: it depends on the aerial, the band and what else is on the air, so AndySDR can measure it. Press Find the best gain and it turns the gain up step by step, watching the noise floor. While the receiver's own noise is the louder of the two the floor barely moves; once the aerial's noise is the louder it follows the gain one dB for one dB. The bend between them is the answer, and the gain chosen is just above it – the point where you are hearing the aerial rather than the receiver, and the receiver is costing you under half a decibel. More gain than that improves nothing and only loses headroom before strong signals start to distort. The test takes about 15 seconds, needs the radio to stay on one frequency, and will not run while a scheduled capture is going or while scanning. If the receiver reports it is being overloaded part way up, the test stops below that point and says so. There is often a second bend near the top, where the floor stops following the gain again: that is not the aerial going quiet, it is the front end starting to compress, and it is common when there is a preamplifier at the mast. The test spots it and tells you the gain not to go above, because past that point every dB costs you the strong signals and buys nothing. If the receiver stops sending samples part way through - another program has it open, or the lead has been knocked - the test gives up, puts the gain back where it was and says so on screen, rather than leaving the radio deaf at whatever gain it was trying. If the noise floor barely moves at all, either the aerial is very quiet or nothing is reaching the receiver – worth checking the lead. Each answer is remembered against the band and the receiver it was measured on, and the list underneath lets you put any of them back with one press. Run it again whenever you change the aerial, and once per band: the right gain at 137 MHz with a satellite aerial is nothing like the right gain next to a broadcast FM transmitter. Squelch is a level, so it only means anything against a particular gain: when the test changes the gain it moves the squelch by the same amount, and the same signals go on opening it. 'Ease RF gain down on strong signals' still works on top of this – this sets the resting gain, that one backs off from it when something loud appears."],
  updates: ["Updates", "AndySDR looks for a newer version on its GitHub releases page when it starts and every 12 hours. When one is found a pop-up shows what is new and asks what to do: Download & install, Remind me later, or Skip this version. With 'Install updates by themselves' ticked (the normal setting) you do not have to press anything: AndySDR downloads the new version, checks it against GitHub's SHA-256, waits until nothing is recording, no satellite pass is due within 10 minutes and nobody has touched the radio for 5 minutes, then installs it and starts again where it was. Each version is tried once; if that does not work, or Windows would ask for permission, it waits for your press. Without the tick AndySDR asks before it installs. 'Check for updates now' looks straight away, even for a version you skipped. Tick 'Download new versions in the background' to have the file ready so installing takes seconds. If AndySDR was installed with the Setup program the installer runs quietly in the background; a portable (unzipped) copy copies the new files over the old ones; a copy run from Python source just opens the releases page. Your settings, memories and pictures in %APPDATA%\\AndySDR are never touched. Updating restarts the radio PC's program, so remote screens reconnect by themselves a few seconds later. 'Start AndySDR when I sign in to Windows' adds AndySDR to the list of programs Windows starts at sign-in, so a restart in the night (a Windows update, a power cut) does not leave the program closed and the morning's satellite passes unrecorded. It is a per-user setting, needs no administrator rights, and unticking it removes the entry again. It only appears in the installed AndySDR, and the PC has to reach the sign-in - a PC sitting at the lock screen with nobody signed in does not start it."],
  adsbshare: ["Share aircraft feed", "Tick to let other programs on your network use AndySDR as an ADS-B receiver: SBS/BaseStation messages on TCP port 30003 and raw AVR (*8D…;) on port 30002. Point Virtual Radar Server, tar1090/readsb, PlanePlotter or a flight-tracking-site feeder at this PC and those ports. The second box turns the daily CSV position log on or off."],
  adsbtable: ["Aircraft list", "One row per aircraft heard in the last two minutes (faded = not heard for 30 s). Click a column title to sort, click a row to highlight it on the map. Callsign and airline come from the aircraft's own identification message, so a new aircraft may show only its hex address for a few seconds. Share the live feed with other programs (Virtual Radar Server, tar1090, PlanePlotter …) from REMOTE & SETTINGS; a dump1090-style aircraft.json is at /api/aircraft.json?token=<password>."],
  pager: ["Pager messages", "Every POCSAG and FLEX page decoded by the pager decoder appears here as a row, newest at the top: time, frequency, protocol and speed, capcode (the pager's address, with the POCSAG function number), your name for it, the type (Alpha text, Numeric or Tone only) and the message. Click ☆ to highlight a capcode – its rows are coloured and a notice pops up whenever it is paged. Click + name to give a capcode a name, click a capcode to show only that one, click a frequency to tune there. Search and the filters narrow the list. Export CSV saves the list; every message is also logged to a CSV file per day in %APPDATA%\\AndySDR\\pager. The same page repeated within a minute is shown once. The tab shows a count of new messages while you are on another tab."],
  remote: ["Remote control", "AndySDR is also a server: any PC, laptop, tablet or phone on your home network can open the address shown and control the radio with full audio and waterfall. Enter the password shown here. Windows may ask to allow AndySDR through the firewall – choose 'Private networks'. Do not forward the port to the internet."],
};

function openHelp() {
  const ctl = (keys) => `<dl>${keys.map((k) => `<dt>${HELP[k][0]}</dt><dd>${HELP[k][1]}</dd>`).join("")}</dl>`;
  $("helpBody").innerHTML = `
  <h3>QUICK START</h3>
  <ol>
    <li>Plug in your SDR, open <b>⚙ SETTINGS › Receivers</b>, pick it and press <b>Use this receiver</b>.</li>
    <li>Press <b>AUDIO ON/OFF</b> once so this computer can play sound.</li>
    <li>Click the big frequency on the display and type one (for example <code>145.5</code>), or click a signal on the waterfall.</li>
    <li>Turn <b>SQUELCH</b> up until the hiss stops, set <b>RF GAIN</b> so the noise floor is low and signals stand out.</li>
    <li>Store channels with <b>PGM</b> or import from RadioReference in the <b>MEMORY</b> tab, then press <b>SCAN</b>.</li>
    <li>Press <b>SRCH</b> to hunt for live transmissions across a band.</li>
  </ol>
  <h3>COLOUR CODE</h3>
  <p>Buttons that mean the same thing share a colour: <b style="color:var(--c-rec)">red</b> = recording or stop (REC, decoder OFF), <b style="color:var(--c-lock)">purple</b> = lock out or ignore (L/O, SKIP 10 MIN, LOCK OUT, UNSKIP), <b style="color:var(--c-go)">green</b> = scanning or searching (SCAN, SRCH). A tinted button is ready; a solid one is switched on. The audio key glows slowly <b style="color:var(--c-rec)">red</b> and reads MUTED whenever there is no sound.</p>
  <h3>KNOBS &amp; DISPLAY</h3>${ctl(["volume", "squelch", "gain", "power", "leds", "lcd", "topstatus"])}
  <h3>QUICK BUTTONS (under the display)</h3>${ctl(["qmode", "qbw", "qband", "qhot", "qdigi", "qdec", "qnotch", "qlock", "qtog", "qfiles", "replay"])}
  <h3>FUNCTION KEYS</h3>${ctl(["k_skip", "k_scan", "k_man", "k_srch", "k_pgm", "k_lo", "k_pri", "k_mode", "k_step", "k_bank", "k_dly", "k_rec", "k_dec", "k_arrows", "k_typefreq"])}
  <p class="small">Keyboard: digits and <code>.</code> type, <code>Enter</code> tunes, <code>↑ ↓</code> step, <code>S</code> scan, <code>M</code> manual, <code>P</code> program, <code>L</code> lockout, <code>I</code> skip 10 min, <code>H</code> help, <code>Esc</code> clear. Click the big frequency to type one with the mouse or on a touch screen.</p>
  <h3>SCREENS</h3>${ctl(["scope", "zoom", "vfo", "autoid", "bandmap", "bandplan", "bptab", "bppick", "sched", "satauto", "satrx", "passreport", "antennamap", "phonelayout", "gps", "acars", "sonde", "ft8tab", "morsebox", "banks", "import", "search", "decoders", "pager", "adsb", "adsbopts", "adsbmap", "adsbtable", "adsbshare", "settings", "updates", "receiver", "remote", "theme", "conn", "trunking"])}
  <h3>DECODER PROGRAMS</h3>
  <p>AndySDR has WEFAX and SSTV built in (SSTV: Martin, Scottie, Robot and PD modes – ISS 437.550 NFM (older events 145.800), 2 m 144.500 NFM, 20 m 14.230 USB). DSD-FME, multimon-ng and SatDump now come bundled in the <code>decoders</code> folder next to <code>AndySDR.exe</code>. If one shows ✖ in <b>⚙ SETTINGS › Decoders</b>, press <b>⬇ Download missing decoders</b> and AndySDR fetches it from GitHub into <code>%APPDATA%\\AndySDR\\decoders</code>. You can also unzip your own copy into either folder (any sub-folder is fine – AndySDR finds the .exe):</p>
  <dl><dt>DSD-FME</dt><dd>github.com/lwvmobile/dsd-fme – DMR, P25 1/2, NXDN, dPMR, YSF, M17. AndySDR feeds it like SDR++'s network sink (TCP 127.0.0.1:7355, 48 kHz); DSD-FME plays decoded voice on your speakers itself (AndySDR starts the PulseAudio sound server that comes with it).</dd>
  <dt>multimon-ng</dt><dd>github.com/EliasOenal/multimon-ng – POCSAG 512/1200/2400, FLEX, APRS, DTMF, ZVEI, EAS.</dd>
  <dt>SatDump</dt><dd>satdump.org – Meteor-M N2-3 / N2-4 LRPT (137.9 or 137.1 MHz, 72k). Use DIG25 mode, start the LRPT decoder as the satellite rises, stop it when it sets – pictures appear in WEATHER IMAGES. SatDump needs the Microsoft Visual C++ 2015-2022 x64 runtime (the AndySDR installer adds it).</dd>
  <dt>TETRA</dt><dd>AndySDR demodulates the 25 kHz π/4-DQPSK carrier itself and hands the symbols to the osmo-tetra decoder (tetra-rx, bundled). Tune to the exact centre of a TETRA carrier in DIG25 mode (the control channel is the strongest, always-on one), start TETRA from the DECODE buttons or let Auto ID do it. The log shows the network (MCC/MNC and colour code) as soon as it locks, then cell broadcasts, call set-up and text messages. If it says 'no sync yet' it tells you the symbol quality and frequency error: re-centre the frequency, check the gain (AGC off, just below overload works best) and that you are on a TETRA downlink. Encrypted networks (including UK Airwave) show signalling only – AndySDR does not and must not decode encrypted speech.</dd>
  <dt>TETRAPOL</dt><dd>The French-designed police/gendarmerie system (GMSK, 8000 bit/s, 12.5 kHz channels, 20 ms frames) used in France, Spain, Switzerland, the Czech Republic, Slovakia, Hungary and others – <b>not in the UK</b>, so you will only find it abroad. AndySDR demodulates the channel itself and hands the bits to Tetrapol-kit (tetrapol_dump). Tune to the exact centre of a control channel in DIG mode, then press TETRAPOL or let Auto ID do it: it recognises the frame-sync pattern that repeats every 20 ms and also copes with a mirrored spectrum by itself. The log then shows the cell (country code, network, location area), neighbour cells and call set-up messages. There is no free Tetrapol speech decoder and most networks encrypt, so this is signalling only. If it says 'no frame sync yet' re-centre the frequency and check the gain.</dd></dl>
  <h3>RECEIVERS</h3>
  <dl><dt>SDRplay (RSP2pro etc.)</dt><dd>Install SDRplay's API 3.x for Windows from sdrplay.com first – AndySDR talks to the RSP through it.</dd>
  <dt>RTL-SDR / Nooelec</dt><dd>Install the WinUSB driver once with Zadig (select "Bulk-In, Interface 0").</dd>
  <dt>Airspy / HackRF / others</dt><dd>Use the manufacturer's Windows driver; AndySDR finds them through SoapySDR.</dd>
  <dt>Weather fax</dt><dd>UK Met Office (Northwood) HF fax: 2618.5, 4610, 8040, 11086.5 kHz – use USB mode, start the WEFAX decoder; charts appear in WEATHER IMAGES. Needs an HF-capable receiver (RSP2pro is ideal, or an RTL-SDR in direct-sampling mode).</dd></dl>
  <h3>LEGAL (UK)</h3>
  <p>Under the Wireless Telegraphy Act 2006 you may listen to broadcast, amateur and CB transmissions, but it is an offence to listen to other transmissions you are not authorised to receive or to pass on anything you hear. Encrypted signals cannot be decoded by AndySDR. Check the law where you live.</p>`;
  $("helpModal").hidden = false;
}
let explainOn = false;
function setExplain(on) {
  explainOn = on; $("explainMode").checked = on;
  document.body.classList.toggle("explain-mode", on);
  if (!on) $("explainTip").hidden = true;
  if (on) { $("helpModal").hidden = true; toast("Explain mode: click any control. Esc to finish."); }
}
$("helpBtn").onclick = () => { if (explainOn) setExplain(false); else openHelp(); };
$("helpClose").onclick = () => ($("helpModal").hidden = true);
$("explainMode").onchange = (e) => setExplain(e.target.checked);
$("helpModal").addEventListener("click", (e) => { if (e.target === $("helpModal")) $("helpModal").hidden = true; });
document.addEventListener("click", (e) => {
  if (!explainOn) return;
  const el = e.target.closest("[data-help]");
  if (!el || el.id === "helpBtn") return;
  e.preventDefault(); e.stopPropagation();
  const h = HELP[el.dataset.help]; if (!h) return;
  const tip = $("explainTip");
  tip.innerHTML = `<b>${h[0]}</b>${h[1]}`;
  tip.hidden = false;
  const r = el.getBoundingClientRect();
  tip.style.left = Math.min(window.innerWidth - 360, Math.max(10, r.left)) + "px";
  tip.style.top = (r.bottom + 8 + tip.offsetHeight > window.innerHeight ? Math.max(10, r.top - tip.offsetHeight - 8) : r.bottom + 8) + "px";
}, true);
document.querySelectorAll("[data-help]").forEach((el) => { const h = HELP[el.dataset.help]; if (h && !el.title) el.title = h[0] + " – " + h[1].split(". ")[0] + "."; });

setBpSize(bpSize, false);
renderLCD();
connect();
setTimeout(crAuto, 0);

/* pinch / Ctrl+wheel must zoom the SPECTRUM, never the whole browser window */
window.addEventListener("wheel", (e) => { if (e.ctrlKey) e.preventDefault(); }, { passive: false });
["gesturestart", "gesturechange", "gestureend"].forEach((g) => document.addEventListener(g, (e) => e.preventDefault()));
window.addEventListener("keydown", (e) => { if ((e.ctrlKey || e.metaKey) && ["+", "=", "-", "_", "0"].includes(e.key)) { e.preventDefault(); if (typeof setZoom === "function" && spec) { if (e.key === "0") $("zoomFit").click(); else (e.key === "-" || e.key === "_" ? $("zoomOut") : $("zoomIn")).click(); } } });

/* ======================================================= Morse code decoder box */
const MORSE_FREQS = [
  ["80 m CW QRP", 3560000, "Low-power calling area"], ["40 m CW QRP", 7030000, "Busiest QRP spot"], ["40 m CW", 7020000, "Everyday CW activity"],
  ["30 m CW", 10116000, "CW only band (10.106–10.130)"], ["20 m CW QRP", 14060000, "Busiest QRP spot"], ["20 m CW", 14030000, "Everyday CW activity"],
  ["15 m CW QRP", 21060000, "QRP calling"], ["10 m CW QRP", 28060000, "QRP calling"],
  ["20 m beacons", 14100000, "IARU / NCDXF beacons send callsigns in Morse"], ["17 m beacons", 18110000, "IARU / NCDXF beacons"],
  ["15 m beacons", 21150000, "IARU / NCDXF beacons"], ["12 m beacons", 24930000, "IARU / NCDXF beacons"], ["10 m beacons", 28200000, "IARU / NCDXF beacons"],
  ["6 m CW calling", 50090000, "Morse calling frequency"], ["4 m CW (UK)", 70090000, "UK 70 MHz CW"], ["2 m CW calling", 144050000, "Morse calling frequency"],
  ["70 cm CW calling", 432050000, "Morse calling frequency"],
  ["NDB beacons", 375000, "Aviation non-directional beacons (190–530 kHz) repeat their ID in Morse"],
];
let MORSE_TXT = "";
const MORSE_ST = {};
/* IARU / NCDXF beacons: 18 stations take turns, 10 s each, on 5 bands; a 3-minute cycle from 00:00 UTC, and each one moves up a band every 10 s */
const NCDXF_F = [14100000, 18110000, 21150000, 24930000, 28200000];
const NCDXF = [["4U1UN", "United Nations, New York"], ["VE8AT", "Canada"], ["W6WX", "USA (California)"], ["KH6RS", "Hawaii"], ["ZL6B", "New Zealand"],
  ["VK6RBP", "Australia"], ["JA2IGY", "Japan"], ["RR9O", "Russia (Siberia)"], ["VR2B", "Hong Kong"], ["4S7B", "Sri Lanka"], ["ZS6DN", "South Africa"],
  ["5Z4B", "Kenya"], ["4X6TU", "Israel"], ["OH2B", "Finland"], ["CS3B", "Madeira"], ["LU4AA", "Argentina"], ["OA4B", "Peru"], ["YV5B", "Venezuela"]];
function ncdxfNow(freq) {
  const band = NCDXF_F.findIndex((f) => Math.abs(f - freq) < 1500);
  if (band < 0) return null;
  const t = (Date.now() / 1000) % 180, slot = Math.floor(t / 10), left = Math.ceil(10 - (t % 10));
  const at = (k) => NCDXF[((slot + k - band) % 18 + 18) % 18];
  return { now: at(0), next: at(1), left };
}
function morseBeacon() {
  const el = $("mBeacon"), b = S.freq ? ncdxfNow(S.freq) : null;
  el.hidden = !b;
  if (b) el.innerHTML = `<span class="muted">BEACON NOW</span> <b>${b.now[0]}</b> ${b.now[1]} <span class="muted small">· next ${b.next[0]} (${b.next[1]}) in ${b.left} s · machine-sent: callsign, then four 1-second dashes at 100 W, 10 W, 1 W and 0.1 W</span>`;
}
setInterval(() => { if (!$("morseBox").hidden) morseBeacon(); }, 1000);
function esc1(t) { return String(t == null ? "" : t).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])); }
function renderMorseStations() {
  const list = Object.values(MORSE_ST).sort((a, b) => b.last - a.last).slice(0, 30);
  if (!list.length) return;
  const f = (k, lab, st) => st[k] ? ` · <span class="muted">${lab}</span> ${esc1(st[k])}` : "";
  $("mStations").innerHTML = list.map((st) => {
    const where = [st.country, st.km != null ? `${st.km} km ${st.bearing}°` : ""].filter(Boolean).join(" · ");
    const fist = st.fist ? ` · <span class="muted">sent by</span> ${esc1(st.fist.label)}` : "";
    const when = new Date(st.last * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    return `<div class="morse-st" data-f="${st.freq || ""}" title="Click to tune ${st.freq ? (st.freq / 1e6).toFixed(4) + " MHz" : ""}"><b>${esc1(st.call)}</b> <span class="muted">${esc1(where)} · ${when}${st.freq ? " · " + (st.freq / 1e6).toFixed(3) + " MHz" : ""}</span><br>`
      + (st.rig ? `<span class="muted">Transceiver</span> <b>${esc1(st.rig)}</b> · ` : "")
      + `${f("op", "Op", st).slice(3)}${f("qth", "QTH", st)}${f("pwr", "Pwr", st)}${f("ant", "Ant", st)}${f("rst", "gave RST", st)}${f("grid", "Loc", st)}${f("wx", "WX", st)}${fist}</div>`;
  }).join("");
}
$("mStations").onclick = (e) => { const d = e.target.closest(".morse-st"); if (d && +d.dataset.f) send({ cmd: "tune", freq: +d.dataset.f, mode: "CW" }); };
const morseOpen = (start) => {
  showTab("morse");
  $("morseBox").hidden = false;
  if (start) morseStart();
  renderMorse();
};
function morseStart() {
  if (S.mode !== "CW") send({ cmd: "mode", mode: "CW" });
  setTimeout(() => send({ cmd: "decoder", id: "morse", sub: "auto" }), 200);
}
function renderMorse() {
  const t = MORSE_TXT.slice(-3000);
  $("mPage").textContent = t; $("mPage").scrollTop = $("mPage").scrollHeight;
  $("mTape").textContent = t.slice(-26).replace(/\n/g, " ");
  $("mFreq").textContent = S.freq ? (S.freq / 1e6).toFixed(S.freq < 1e6 ? 4 : 3) + " MHz" : "--";
  $("mFreqs").querySelectorAll("button").forEach((b) => b.classList.toggle("on", Math.abs(+b.dataset.f - (S.freq || 0)) < 600));
  $("mStart").disabled = S.decoder === "morse";
  morseBeacon();
}
function morseStatus(st) {
  $("mWpm").textContent = st.ok ? Math.round(st.wpm) : "--";
  $("mTone").textContent = st.ok ? st.tone : "--";
  $("mSnr").textContent = Math.round(st.snr);
  $("mKey").classList.toggle("on", !!st.key && st.ok);
  const fi = st.fist;
  $("mFist").innerHTML = fi ? `<span class="muted">SENT BY</span> <b class="${fi.kind === "machine" ? "machine" : "op"}">${esc1(fi.label)}</b><span class="muted small">${esc1(fi.detail)} · dash ${fi.ratio}× dot · timing spread ${fi.jitter}%</span>`
    : `<span class="muted">SENT BY</span> <b>listening…</b><span class="muted small">needs about 30 clear dots and dashes</span>`;
}
function onMorse(d) {
  if (d.text) { MORSE_TXT = (MORSE_TXT + d.text).slice(-4000); if (!$("morseBox").hidden) renderMorse(); }
  if (d.status) { morseStatus(d.status); }
  if (d.station) { MORSE_ST[d.station.call] = d.station; renderMorseStations(); }
}
$("mFreqs").innerHTML = MORSE_FREQS.map((f) => `<button data-f="${f[1]}" title="${f[2]}"><b>${(f[1] / 1e6).toFixed(f[1] < 1e6 ? 3 : 3)} MHz</b>${f[0]}</button>`).join("");
$("mFreqs").onclick = (e) => {
  const b = e.target.closest("button"); if (!b) return;
  send({ cmd: "tune", freq: +b.dataset.f, mode: "CW" });
  if (S.decoder !== "morse") setTimeout(morseStart, 150);
};
$("mClose").onclick = () => { $("morseBox").hidden = true; };
$("mStart").onclick = morseStart;
$("mStop").onclick = () => send({ cmd: "decoder", id: "" });
$("mClear").onclick = () => { MORSE_TXT = ""; renderMorse(); };
$("mCopy").onclick = () => { try { navigator.clipboard.writeText(MORSE_TXT); } catch (e) { /* ignore */ } };

/* ----- Time machine: recent calls to play again ----- */
const TM = { calls: [], playing: null, timer: null };
function tmUrl(id) { return `/api/tm.wav?id=${encodeURIComponent(id)}&token=${encodeURIComponent(token)}&t=${Date.now()}`; }
function renderTm(calls) {
  TM.calls = calls;
  const box = $("tmList"); if (!box) return;
  if (!calls.length) { box.innerHTML = '<span class="muted">Nothing yet – calls appear here as you hear them (analogue, and digital voice decoded by DSD-FME).</span>'; return; }
  const day = new Date().toDateString();
  box.innerHTML = calls.map((c, i) => {
    const d = new Date(c.t * 1000), when = (d.toDateString() === day ? "" : d.toLocaleDateString([], { day: "numeric", month: "short" }) + " ") + d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
    const where = c.freq ? (c.freq / 1e6).toFixed(4) : "";
    const who = c.kind === "digital" ? [c.to && ("to " + c.to), c.who && ("from " + c.who)].filter(Boolean).join(" · ") : (c.name || "");
    return `<div class="tm-row${TM.playing === c.id ? " playing" : ""}"><span>${when}</span><span>${where}</span><span>${esc(c.mode)}</span>` +
      `<span class="who" title="${esc(who)}">${esc(who)}</span><span class="muted">${c.dur.toFixed(0)} s</span>` +
      `<button class="btn sm" data-tmplay="${i}">${TM.playing === c.id ? "■" : "▶"}</button><button class="btn sm" data-tmkeep="${i}" title="Keep it in Recordings">💾</button></div>`;
  }).join("");
  box.querySelectorAll("[data-tmplay]").forEach((b) => (b.onclick = () => tmPlay(TM.calls[+b.dataset.tmplay])));
  box.querySelectorAll("[data-tmkeep]").forEach((b) => (b.onclick = () => send({ cmd: "tm_keep", id: TM.calls[+b.dataset.tmkeep].id })));
}
function tmPlay(c) {
  const a = $("tmAudio");
  if (TM.playing === c.id) { a.pause(); TM.playing = null; renderTm(TM.calls); return; }
  TM.playing = c.id; a.src = tmUrl(c.id); a.play().catch(() => toast("Could not play that call", "error"));
  a.onended = () => { TM.playing = null; renderTm(TM.calls); };
  renderTm(TM.calls);
}
$("tmRefresh").onclick = () => send({ cmd: "tm_list" });
$("tmClear").onclick = () => { if (confirm("Delete every call in the Time machine?")) send({ cmd: "tm_clear" }); };
setInterval(() => { if ($("tab-rec") && $("tab-rec").offsetParent && !TM.playing) send({ cmd: "tm_list" }); }, 10000);

/* ----- Message history: everything decoded, searchable ----- */
function histArgs() { return { q: $("histQ").value.trim(), kind: $("histKind").value, days: +$("histDays").value }; }
function histGo() { $("histInfo").textContent = "Searching…"; send(Object.assign({ cmd: "msg_search" }, histArgs())); }
function renderHist(d) {
  const tb = $("histTbl").querySelector("tbody"), rows = d.rows || [];
  const counts = d.counts || {}, total = Object.values(counts).reduce((a, b) => a + b, 0);
  $("histInfo").textContent = d.error || `${rows.length}${rows.length >= 500 ? "+" : ""} found · ${total} kept in this period` +
    (rows.length >= 500 ? " – narrow the search, or use ⬇ Spreadsheet for up to 5000" : "");
  tb.innerHTML = rows.map((r) => {
    const t = new Date(r.ts * 1000);
    return `<tr><td>${t.toLocaleDateString([], { day: "numeric", month: "short" })} ${t.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</td>` +
      `<td>${esc(r.label)}</td><td>${r.freq ? (r.freq / 1e6).toFixed(4) : ""}</td><td>${esc(r.who)}</td><td>${esc(r.to)}</td><td>${esc(r.text)}</td></tr>`;
  }).join("");
}
$("histGo").onclick = histGo;
$("histQ").addEventListener("keydown", (e) => { if (e.key === "Enter") histGo(); });
$("histKind").onchange = histGo; $("histDays").onchange = histGo;
$("histCsv").onclick = () => {
  const a = histArgs();
  window.open(`/api/messages.csv?q=${encodeURIComponent(a.q)}&kind=${a.kind}&days=${a.days}&token=${encodeURIComponent(token)}`, "_blank");
};

/* ----- Band survey report (Sweep & log): every active frequency, busiest first ----- */
const SV = { rep: null };
function renderSurvey(d) {
  SV.rep = d;
  if (!d.rows || (!d.rows.length && !d.running)) { toast(d.running === false && !d.sweeps ? "No band survey running – choose Band survey and press Search" : "Nothing active found", "info"); return; }
  $("svModal").hidden = false;
  const mins = Math.max(1, Math.round((d.t1 - d.t0) / 60)), dur = mins >= 120 ? (mins / 60).toFixed(1) + " hours" : mins + " min";
  const fmt = (t) => new Date(t * 1000).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hour12: false });
  $("svInfo").textContent = `${(d.lo / 1e6).toFixed(4)} – ${(d.hi / 1e6).toFixed(4)} MHz · ${d.step / 1000} kHz steps · ${d.mode} · ${dur} · ${d.sweeps} sweeps · ` +
    (d.gain != null ? `gain ${d.gain}${d.auto_gain ? " (auto)" : ""} · ` : "") + (d.thr != null ? `sensitivity ${d.thr} dB · ` : "") +
    `${d.rows.filter((r) => r.cat !== "spur").length} transmissions` + (d.running ? " · still running" : "") + (d.file ? ` · saved as ${d.file}` : "");
  const sm = d.summary || {}, lab = { busy: "busy", occasional: "occasional", constant: "constant (carrier / interference)", wideband: "wideband data", wide: "wide (TV / DAB)", spur: "receiver spurs (listed last, not stations)" };
  $("svInfo").insertAdjacentHTML("beforeend", "<br><b>" + Object.keys(lab).filter((k) => sm[k]).map((k) => `${sm[k]} ${lab[k]}`).join(" · ") + "</b>" +
    (d.sweeps < 5 ? ' <span class="muted">– only a few sweeps so far: leave it longer for a fair picture</span>' : ""));
  $("svCsv").hidden = !d.file;
  $("svTbl").querySelector("tbody").innerHTML = d.rows.map((r) => {
    const bs = typeof bandsAt === "function" ? bandsAt(r.freq) : [], band = bs.length ? bs[0].name : "";
    const span = r.hi - r.lo > d.step ? `<br><span class="muted small">${(r.lo / 1e6).toFixed(3)}–${(r.hi / 1e6).toFixed(3)}</span>` : "";
    return `<tr class="sv-${r.cat || ""}"><td class="f" data-svf="${r.freq}" title="Tune to it">${fmtMHz(r.freq, 5)}${span}</td><td>${esc(r.kind || "")}</td><td>${esc(r.name)}</td><td class="muted">${esc(band)}</td>` +
      `<td>${r.count}</td><td>${r.pct}%</td><td>${r.peak}</td><td>${fmt(r.first)}</td><td>${fmt(r.last)}</td>` +
      `<td>${r.hour == null ? "" : String(r.hour).padStart(2, "0") + ":00"}</td><td><button class="btn sm" data-svstore="${r.freq}">Store</button></td></tr>`;
  }).join("");
  $("svTbl").querySelectorAll("[data-svf]").forEach((el) => (el.onclick = () => send({ cmd: "tune", freq: +el.dataset.svf, mode: d.mode })));
  $("svTbl").querySelectorAll("[data-svstore]").forEach((b) => (b.onclick = () => {
    send({ cmd: "tune", freq: +b.dataset.svstore, mode: d.mode }); setTimeout(() => send({ cmd: "store", bank: curBank }), 300); b.disabled = true;
  }));
}
$("sReport").onclick = () => send({ cmd: "survey_report" });
$("svClose").onclick = () => ($("svModal").hidden = true);
$("svCsv").onclick = () => SV.rep && SV.rep.file && window.open(`/api/survey.csv?name=${encodeURIComponent(SV.rep.file)}&token=${encodeURIComponent(token)}`, "_blank");

/* ----- RTL-SDR dongle serials (two Nooelecs both say 00000001) ----- */
function renderRtlSer(list) {
  const box = $("rtlSerList"); if (!box) return;
  if (!list.length) { box.textContent = "No RTL-SDR dongles found (is the WinUSB driver installed with Zadig?)"; return; }
  const idx = {}; list.forEach((d) => { (idx[d.serial] = idx[d.serial] || new Set()).add(d.index); });
  const dup = (d) => d.serial && idx[d.serial].size > 1;      // each dongle is listed twice (by serial and by USB position): count dongles, not rows
  box.innerHTML = list.map((d) => `<div class="row" style="gap:8px;align-items:center;padding:3px 0"><span style="min-width:2em">#${d.index}</span>` +
    `<span class="grow">${esc(d.name)}${dup(d) ? ' <b style="color:var(--warn,#e0a000)">· same serial as another dongle</b>' : ""}</span>` +
    `<input class="inp" data-rtlser="${d.index}" value="${esc(d.serial)}" style="width:8em" maxlength="16">` +
    `<button class="btn sm" data-rtlsave="${d.index}">Set serial</button>` +
    (d.serial && !dup(d) && !/^USB position/.test(d.name)
      ? `<button class="btn sm" data-rtlrestart="${esc(d.serial)}" title="Restart this dongle's USB in software, like unplugging it and plugging it back in (frees a frozen tuner)">Restart</button>` : "") +
    `</div>`).join("");
  box.querySelectorAll("[data-rtlsave]").forEach((b) => (b.onclick = () => {
    const i = b.dataset.rtlsave, v = box.querySelector(`[data-rtlser="${i}"]`).value.trim();
    if (!/^[0-9A-Za-z]{1,16}$/.test(v)) { toast("Use 1 to 16 letters or digits, e.g. 00000002", "warn"); return; }
    if (!confirm(`Write serial ${v} to dongle #${i}? Only the serial changes. Unplug and replug it afterwards.`)) return;
    send({ cmd: "rtl_serial", index: +i, serial: v });
  }));
  box.querySelectorAll("[data-rtlrestart]").forEach((b) => (b.onclick = () => {
    const v = b.dataset.rtlrestart;
    if (!confirm(`Restart dongle ${v}? It switches off and on again in Windows (about 15 seconds), like unplugging it. Do it when nothing is using it and no pass is recording.`)) return;
    b.disabled = true; send({ cmd: "usb_restart", serial: v });
  }));
}
$("rtlSerFind").onclick = () => send({ cmd: "rtl_dongles" });
$("rtlSerCard").addEventListener("toggle", () => { if ($("rtlSerCard").open) send({ cmd: "rtl_dongles" }); });

/* Start buttons glow while what they start is running: data-dec="decoder" or "decoder:sub" */
function runGlow() {
  document.querySelectorAll("[data-dec]").forEach((b) => {
    const [dec, sub] = b.dataset.dec.split(":");
    const on = !!S && S.decoder === dec && (!sub || (S.decoder_sub || dec) === sub);
    b.classList.toggle("running", on);
    b.setAttribute("aria-pressed", on ? "true" : "false");
  });
}

// ---- third receiver: the discone dongle (ADS-B, VDL2, search, meteor showers)
/* "Stop only for" (24 Dec): the discone's search and memory scan skip every other type of signal */
function renderWant(d) {
  const w = d.scan_want || [], off = $("autoId") && !$("autoId").checked;
  document.querySelectorAll("[data-want]").forEach((c) => { c.checked = w.includes(c.dataset.want); });
  $("wantInfo").textContent = !w.length ? "nothing ticked = any signal (discone search and SCAN)"
    : off ? "⚠ tick Auto ID above the spectrum: it is what recognises the signal"
    : (d.scan_mode === "WFM" && d.scan_src !== "memory") ? "⚠ does not work in WFM mode" : "discone search and SCAN; each stop takes 2–5 s to check";
}
document.querySelectorAll("[data-want]").forEach((c) => c.addEventListener("change", () =>
  send({ cmd: "rx3_cfg", main: true, scan_want: [...document.querySelectorAll("[data-want]:checked")].map((x) => x.dataset.want) })));
function renderRx3(d) {
  if ($("wantInfo")) renderWant(d);
  const sel = $("rx3Dev"); if (!sel) return;
  const opts = (d.devices || []).map(x => [x.key, x.label]);
  if (d.device && !opts.some(o => o[0] === d.device)) opts.unshift([d.device, d.device + " (not found)"]);
  sel.innerHTML = '<option value="">– choose the discone dongle –</option>' + opts.map(o => `<option value="${esc(o[0])}">${esc(o[1])}</option>`).join("");
  sel.value = d.device || "";
  $("rx3On").checked = !!d.enabled;
  if ($("rx3Share")) { $("rx3Share").checked = !!d.share; rx3ShareStat(d); }
  if (document.activeElement !== $("rx3Gain")) $("rx3Gain").value = d.gain;
  $("rx3Showers").checked = d.showers !== false;
  if ($("rx3Passes")) { $("rx3Passes").checked = !!d.passes; if (document.activeElement !== $("rx3PassEl")) $("rx3PassEl").value = d.pass_max_el ?? 45;
    if (document.activeElement !== $("rx3PassGain")) $("rx3PassGain").value = d.pass_gain ?? 40; }
  if ($("rx3Job") && document.activeElement !== $("rx3Job")) $("rx3Job").value = d.job || "adsb";
  if ($("rx3AutoOpts")) $("rx3AutoOpts").style.display = d.job === "showers" ? "" : "none";
  if ($("rx3ScanOpts")) $("rx3ScanOpts").style.display = (d.job === "scan") ? "" : "none";
  if ($("rx3ScanLo") && document.activeElement !== $("rx3ScanLo")) $("rx3ScanLo").value = ((d.scan_lo || 144e6) / 1e6).toFixed(3);
  if ($("rx3ScanHi") && document.activeElement !== $("rx3ScanHi")) $("rx3ScanHi").value = ((d.scan_hi || 146e6) / 1e6).toFixed(3);
  if ($("rx3ScanMode")) $("rx3ScanMode").value = d.scan_mode || "NFM";
  if ($("rx3ScanState")) $("rx3ScanState").textContent = d.job === "scan" && d.running ? (d.scan_parked ? "Stopped on " : "Scanning … ") + ((d.scan_freq || 0) / 1e6).toFixed(4) + " MHz" + (d.scan_hits && d.scan_hits.length ? " · last hits: " + d.scan_hits.slice(0, 5).map((h) => (h.freq / 1e6).toFixed(4)).join(", ") : "") : "";
  $("rx3Stat").textContent = d.running ? `Now: ${d.doing}${d.detail ? " – " + d.detail : ""} · level ${d.level ?? "?"} dB` + (d.mode === "vdl2" ? ` · ACARS ${d.acars || 0}` : d.mode === "adsb" ? " · see the ADS-B tab" : d.mode === "ais" ? " · ships in the AIS tab" : ` · meteor pings ${d.pings || 0}`) : (d.error ? "Not running: " + d.error : "Off");
  const mh = d.meteor_hours || [], mx = Math.max(1, ...mh.map((h) => h[1]));
  $("rx3Met").innerHTML = mh.some((h) => h[1]) ? `<div class="small"><b>Meteor pings per hour</b> (last 24 h)</div><div class="metchart">${mh.map((h) => `<div title="${new Date(h[0] * 1000).getHours()}:00 – ${h[1]} pings" style="height:${Math.round(100 * h[1] / mx)}%"></div>`).join("")}</div><div class="metaxis"><span>${new Date(mh[0][0] * 1000).getHours()}:00</span><span>now</span></div>` : "";
}
function rx3ShareStat(d) {                      // 21 Dec: the discone lent to SDR++ / SDR# on another PC
  const el = $("rx3ShareStat"); if (!el) return;
  const sh = d.shared, port = d.share_port || 1234;
  const addrs = (window.SRVADDR || []).map((a) => `<b>${esc(a)}</b>`).join(" or ") || "this PC's address";
  if (d.share_error) { el.innerHTML = `<span style="color:#e8a33d">Could not share: ${esc(d.share_error)}</span>`; return; }
  if (!d.share) { el.textContent = ""; return; }
  if (!d.enabled || !d.device) { el.textContent = "Tick On and choose the discone dongle above first."; return; }
  if (!sh) { el.textContent = "Starting …"; return; }
  el.innerHTML = sh.client
    ? `<b>Connected:</b> ${esc(sh.client)} · ${sh.mb} MB sent · address ${addrs} port ${port}`
    : `Waiting for SDR++ / SDR# to connect: address ${addrs}, port <b>${port}</b>. Gives the dongle back to AndySDR in ${Math.max(0, Math.ceil((600 - (sh.idle_s || 0)) / 60))} min if nobody connects.`;
}
const rx3Send = () => send({ cmd: "rx3_cfg", enabled: $("rx3On").checked, ...($("rx3Share") ? { share: $("rx3Share").checked } : {}), device: $("rx3Dev").value, gain: +$("rx3Gain").value || 40, sondes: false, showers: $("rx3Showers").checked, job: $("rx3Job") ? $("rx3Job").value : "adsb",
  ...($("rx3Passes") ? { passes: $("rx3Passes").checked, pass_max_el: +$("rx3PassEl").value || 0, pass_gain: +$("rx3PassGain").value || 40 } : {}) });
["rx3On", "rx3Share", "rx3Dev", "rx3Gain", "rx3Showers", "rx3Job", "rx3Passes", "rx3PassEl", "rx3PassGain"].forEach(id => $(id) && $(id).addEventListener("change", rx3Send));
$("rx3Find").onclick = () => send({ cmd: "rx3_status" });
$("rx3Card").addEventListener("toggle", () => { if ($("rx3Card").open) send({ cmd: "rx3_status" }); });
setTimeout(() => { try { send({ cmd: "rx3_status" }); } catch (e) { /* not connected yet */ } }, 3000);

// ---- fourth receiver: STD-C on a spare dongle (the L-band patch on its own RTL-SDR)
function renderRx4Centre() {                         // the ⌖ button beside the VFO on the L-band screen (19 Dec: the one in AIRCRAFT TEXT was too buried)
  const b = $("rx4CentreBtn"); if (!b) return;
  const r4 = window.RX4S || {}, show = (window.RXID || "lband") === "stdc" && !!r4.enabled;
  b.hidden = !show;
  const cb = $("centreBtn"); if (cb) cb.hidden = !["lband", "discone"].includes(window.RXID || "lband");   // the L-band receiver has its own; the others are not tuned by hand
  const hl = $("rx4HoldLbl"); if (hl) { hl.hidden = !show; if (document.activeElement !== $("rx4Hold")) $("rx4Hold").checked = r4.hold !== false; }
  b.disabled = !(r4.running && r4.off_hz != null);
  b.title = b.disabled ? "Grey until a carrier has been found - wait for the SNR to show." : (r4.off_hz != null ? `The carrier is ${r4.off_hz > 0 ? "+" : ""}${r4.off_hz} Hz from the cursor. Press to move the tuning onto it (the lock carries on).` : "");
}
function renderRx4(d) {
  const sel = $("rx4Dev"); if (!sel) return;
  const opts = (d.devices || []).map((x) => [x.key, x.label]);
  if (d.device && !opts.some((o) => o[0] === d.device)) opts.unshift([d.device, d.device + " (not found)"]);
  if (document.activeElement !== sel)
    sel.innerHTML = '<option value="">– choose the L-band dongle –</option>' + opts.map((o) => `<option value="${esc(o[0])}">${esc(o[1])}</option>`).join(""), sel.value = d.device || "";
  $("rx4On").checked = !!d.enabled;
  $("rx4Bias").checked = !!d.bias;
  if (document.activeElement !== $("rx4Gain")) $("rx4Gain").value = d.gain;
  if (document.activeElement !== $("rx4Freq")) $("rx4Freq").value = ((d.freq || 1537100000) / 1e6).toFixed(4);
  const snr = d.snr != null ? d.snr : d.off_snr;
  $("rx4Stat").textContent = d.running
    ? `Now: ${d.doing || "starting"}${snr != null ? ` · ${(+snr).toFixed(1)} dB` : ""}${d.trim ? ` · drift corrected ${d.trim > 0 ? "+" : ""}${d.trim} Hz` : ""} · messages ${d.messages || 0}`
    : (d.error ? "Not running: " + d.error : (d.enabled ? "Starting…" : "Off"));
}
const rx4Send = (extra) => send(Object.assign({ cmd: "rx4_cfg", enabled: $("rx4On").checked, device: $("rx4Dev").value,
  gain: +$("rx4Gain").value || 40, freq: Math.round(mhzToHz(+$("rx4Freq").value || 1537.1)), bias: $("rx4Bias").checked }, extra || {}));
["rx4On", "rx4Dev", "rx4Gain", "rx4Freq"].forEach((id) => $(id).addEventListener("change", () => rx4Send()));
$("rx4Bias").addEventListener("change", () => {
  if ($("rx4Bias").checked && !confirm("Switch on the dongle's bias-T? It puts about 4.5 V up the coax. Only do this if the dongle has its own bias-T and the L-band patch (not an injector) is on it.")) {
    $("rx4Bias").checked = false; return;
  }
  rx4Send();
});
$("rx4Find").onclick = () => send({ cmd: "rx4_status" });
$("rx4Card").addEventListener("toggle", () => { if ($("rx4Card").open) send({ cmd: "rx4_status" }); });
setTimeout(() => { try { send({ cmd: "rx4_status" }); } catch (e) { /* not connected yet */ } }, 3500);

// ---- fifth receiver: ADS-B on a spare dongle (a 1090 MHz aerial on its own RTL-SDR)
function renderRx5(d) {
  const sel = $("rx5Dev"); if (!sel) return;
  const opts = (d.devices || []).map((x) => [x.key, x.label]);
  if (d.device && !opts.some((o) => o[0] === d.device)) opts.unshift([d.device, d.device + " (not found)"]);
  if (document.activeElement !== sel)
    sel.innerHTML = '<option value="">– choose the ADS-B dongle –</option>' + opts.map((o) => `<option value="${esc(o[0])}">${esc(o[1])}</option>`).join(""), sel.value = d.device || "";
  $("rx5On").checked = !!d.enabled;
  $("rx5Bias").checked = !!d.bias;
  if (document.activeElement !== $("rx5Gain")) $("rx5Gain").value = d.gain;
  $("rx5Stat").textContent = d.running
    ? `Now: running${d.aircraft != null ? ` · ${d.aircraft} aircraft (${d.with_pos || 0} with position)` : ""}${d.rate != null ? ` · ${d.rate} msg/s` : ""}${d.max_range ? ` · max range ${d.max_range} NM` : ""}`
    : (d.error ? "Not running: " + d.error : (d.enabled ? "Starting…" : "Off"));
  if (d.adsb_rx !== undefined && typeof adsSetLS === "function") { adsSetLS("rx", d.adsb_rx || "discone"); adsRxUi(); }     // the ADS-B tab follows
}
const rx5Send = (extra) => send(Object.assign({ cmd: "rx5_cfg", enabled: $("rx5On").checked, device: $("rx5Dev").value,
  gain: +$("rx5Gain").value || 44, bias: $("rx5Bias").checked }, extra || {}));
["rx5On", "rx5Dev", "rx5Gain"].forEach((id) => $(id).addEventListener("change", () => rx5Send()));
$("rx5Bias").addEventListener("change", () => {
  if ($("rx5Bias").checked && !confirm("Switch on the dongle's bias-T? It puts about 4.5 V up the coax to an LNA or filter at the aerial. Only do this if the dongle has its own bias-T and the aerial wants power - a plain aerial can short it.")) {
    $("rx5Bias").checked = false; return;
  }
  rx5Send();
});
$("rx5Find").onclick = () => send({ cmd: "rx5_status" });
$("rx5Card").addEventListener("toggle", () => { if ($("rx5Card").open) send({ cmd: "rx5_status" }); });
setTimeout(() => { try { send({ cmd: "rx5_status" }); } catch (e) { /* not connected yet */ } }, 4000);

// ---- starting a decoder yourself opens the window where its output appears
const DEC_HOME = { morse: "morse", rtty: "rtty", aero: "acars", acars: "acars", vdl2: "acars", hfdl: "hfdl", ft8: "ft8", wspr: "ft8", sonde: "sonde", adsb: "adsb", ais: "ais",
  pager: "pag", ism: "ism", meshsdr: "mesh", wefax: "img", sstv: "img", lrpt: "img", goes: "img", metop: "img", funcube: "space", satpkt: "space" };
let decLast = null, userTouch = 0;
document.addEventListener("pointerdown", () => { userTouch = Date.now(); }, true);
document.addEventListener("keydown", () => { userTouch = Date.now(); }, true);
function decGoHome() {
  const now = S.decoder || "";
  if (decLast === null) { decLast = now; return; }          // the first state after loading: stay where we are
  if (now === decLast) return;
  decLast = now;
  if (!now || S.job || Date.now() - userTouch > 6000) return;   // a job or auto-ID started it: don't pull you away
  const tab = DEC_HOME[now] || "dec";
  const cur = document.querySelector(".tabpage.active");
  if (!cur || cur.id !== "tab-" + tab) showTab(tab);
}

// ---- Inmarsat-C (STD-C) messages, shown under the AERO / STD-C controls
const STDC = [];
function stdcAdd(d) {
  STDC.unshift(Object.assign({ t: Date.now() / 1000 }, d)); STDC.length = Math.min(STDC.length, STDC_MAX);
  clearTimeout(stdcRender.t); stdcRender.t = setTimeout(stdcRender, 150);    // a burst of messages draws once
}
const STDC_MAX = 1000;                                 // kept on screen; HISTORY keeps everything for 90 days
const STDC_SHUT = new Set();                           // frequency groups you have folded away
let STDC_FILTER = "all";                               // all | safety | fleet | other
function stdcChanName(f) {
  try { const c = AERO_CH.find((x) => x[3] && Math.abs(x[0] - f) < 5000); return c ? c[3] : ""; } catch (e) { return ""; }
}
function stdcNet(m) { return m.net === "safety" || m.net === "fleet" ? m.net : "other"; }
// Long lists of positions (the corners of a warning area, a cable route, a survey track) buried the words of a message
// (10 Dec 2026). A run of position lines is folded into one line you can open; a message that is nothing but positions
// can be hidden altogether with the "Hide position lists" tick box.
const STDC_POS_RUN = 4;                                  // this many position lines in a row are folded
function stdcIsPos(line) {                               // "41 02.470N 010 42.350E", "35-21.08N 023-22.49E", ".29S 051-57.40W"
  const t = line.trim();
  if (!t) return false;
  const digits = (t.match(/\d/g) || []).length;
  const rest = t.replace(/[\d\s.,:;\/'"°()\-]/g, "").replace(/[NSEW]/gi, "");
  return digits >= 3 && rest.length <= 2 && /[NSEW]/i.test(t);
}
function stdcFiller(line) { return /^\s*([A-Z]{1,2}[.)]?|[-=.]*)\s*$/i.test(line); }   // "B", "C.", blank: inside a run of positions
function stdcPosOnly(m) {                                // nothing but positions: at most a couple of real words besides them
  const lines = String(m.text || "").split(/\r?\n/);
  const pos = lines.filter(stdcIsPos).length;
  if (pos < STDC_POS_RUN) return false;
  const words = lines.filter((l) => !stdcIsPos(l)).join(" ").match(/[A-Z]{3,}/gi) || [];
  return words.length <= 2;
}
function stdcTextHtml(text) {
  const lines = String(text || "").split(/\r?\n/), out = [];
  let i = 0;
  while (i < lines.length) {
    if (stdcIsPos(lines[i])) {
      let j = i, n = 0;
      while (j < lines.length && (stdcIsPos(lines[j]) || (stdcFiller(lines[j]) && j + 1 < lines.length && stdcIsPos(lines[j + 1])))) { if (stdcIsPos(lines[j])) n++; j++; }
      if (n >= STDC_POS_RUN) {
        out.push(`<details class="stdcpos"><summary>📍 ${n} positions – tap to show</summary>${esc(lines.slice(i, j).join("\n"))}</details>`);
        i = j; continue;
      }
    }
    out.push(esc(lines[i])); i++;
  }
  return out.join("\n");
}
let STDC_HIDE_POS = (() => { try { return localStorage.getItem("andysdr.stdcHidePos") !== "0"; } catch (e) { return true; } })();   // on unless you untick it
function stdcUrgent(m) {                              // PAN PAN (urgency) and MAYDAY (distress) messages are shown in red
  const t = `${m.to || ""} ${m.text || ""}`;
  if (/\bdistress\b|\bmayday\b/i.test(t)) return "MAYDAY";
  if (/\burgency\b|\bpan[\s-]*pan\b/i.test(t)) return "PAN PAN";
  return "";
}
function stdcBadge(m) {                                 // small coloured label telling the two networks apart
  const n = stdcNet(m);
  const label = n === "safety" ? "SafetyNET" : n === "fleet" ? "FleetNET" : "Other";
  const svc = m.service ? ` title="${esc(m.service)}"` : "";
  return `<span class="stdcbadge ${n}"${svc}>${label}</span>`;
}
function stdcRender() {
  // apply the filter chip first; the day/frequency/satellite grouping and counts all follow the filtered set
  let shown = STDC_FILTER === "all" ? STDC : STDC.filter((m) => stdcNet(m) === STDC_FILTER);
  const hidPos = STDC_HIDE_POS ? shown.filter(stdcPosOnly).length : 0;
  if (hidPos) shown = shown.filter((m) => !stdcPosOnly(m) || stdcUrgent(m));   // never hide a PAN PAN / MAYDAY
  const tag = STDC_FILTER === "all" ? "" : ` (${STDC_FILTER === "safety" ? "SafetyNET" : STDC_FILTER === "fleet" ? "FleetNET" : "Other"} only)`;
  $("stdcCount").textContent = STDC.length ? `– ${shown.length} on screen${tag}${hidPos ? ` (${hidPos} position lists hidden)` : ""} (up to ${STDC_MAX}; all are kept in HISTORY)` : "";
  // one section per day, frequency and satellite, newest first: "Tue 8 Dec 2026 · STD-C ship messages · 1537.100 MHz
  // (STD-C ships) · Alphasat 25°E", with that section's messages newest first under it
  const day = (t) => new Date(t * 1000).toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short", year: "numeric" });
  const groups = new Map();
  for (const m of shown) {
    const k = `${day(m.t)}|${Math.round((m.freq || 0) / 1000)}|${m.sat || ""}`;
    if (!groups.has(k)) groups.set(k, []); groups.get(k).push(m);
  }
  const one = (m) => { const u = stdcUrgent(m); return `<div class="stdcmsg${u ? " stdcurgent" : ""}"><div class="stdchead">${u ? `<span class="stdcbadge urgent">${u}</span> ` : ""}${stdcBadge(m)} <b>${esc(m.to || "")}</b> <span class="muted">${new Date(m.t * 1000).toLocaleTimeString()} · ${esc(m.who || "")}</span></div><pre>${stdcTextHtml(m.text)}</pre></div>`; };
  $("stdcList").innerHTML = shown.length ? [...groups].map(([k, list]) => {
    const [d, khz, sat] = k.split("|"), f = +khz * 1000, name = stdcChanName(f);
    return `<details class="stdcgrp" data-k="${esc(k)}"${STDC_SHUT.has(k) ? "" : " open"}><summary><b>${esc(d)}</b> · STD-C ship messages · <b>${f ? fmtMHz(f, 3) + " MHz" : "frequency not known"}</b>${name ? " (" + esc(name) + ")" : ""} · ${esc(sat || "Alphasat 25°E")} <span class="muted small">– ${list.length} message${list.length === 1 ? "" : "s"}, last ${new Date(list[0].t * 1000).toLocaleTimeString()}</span></summary>${list.map(one).join("")}</details>`;
  }).join("")
    : STDC.length ? `<div class="muted small">No ${STDC_FILTER === "safety" ? "SafetyNET" : STDC_FILTER === "fleet" ? "FleetNET" : "Other"} messages on screen. Tap All to see every message.</div>`
    : `<div class="muted small">No ship messages yet. They appear here when STD-C is LOCKED on a channel such as 1537.100. Aircraft (AERO) messages appear in the table below.</div>`;
}
if ($("stdcHidePos")) {
  $("stdcHidePos").checked = STDC_HIDE_POS;
  $("stdcHidePos").addEventListener("change", () => {
    STDC_HIDE_POS = $("stdcHidePos").checked;
    try { localStorage.setItem("andysdr.stdcHidePos", STDC_HIDE_POS ? "1" : "0"); } catch (e) { /* private mode */ }
    stdcRender();
  });
}
document.querySelectorAll(".stdcf").forEach((b) => b.onclick = () => {
  STDC_FILTER = b.dataset.net || "all";
  document.querySelectorAll(".stdcf").forEach((x) => x.classList.toggle("on", x === b));
  stdcRender();
});
$("stdcList").addEventListener("toggle", (e) => {
  const g = e.target.closest && e.target.closest(".stdcgrp"); if (!g) return;
  const k = g.dataset.k; if (g.open) STDC_SHUT.delete(k); else STDC_SHUT.add(k);
}, true);
$("stdcClear").onclick = () => { if (!STDC.length || confirm("Clear the L-band messages on screen? (They stay in HISTORY.)")) { STDC.length = 0; stdcRender(); } };
$("stdcExport").onclick = () => {
  // an Excel sheet made on the radio PC: wide wrapped message column, frozen heading row with filter buttons,
  // PAN PAN / MAYDAY rows in red (a CSV opened in Excel was a column of single words - 10 Dec 2026)
  if (!STDC.length) { toast("No L-band messages to export yet"); return; }
  const out = STDC_FILTER === "all" ? STDC : STDC.filter((m) => stdcNet(m) === STDC_FILTER);
  if (!out.length) { toast("No messages match the current filter"); return; }
  const name = `andysdr_lband_${new Date().toISOString().slice(0, 16).replace(/[-:T]/g, "")}.xlsx`;
  const url = `/api/stdc.xlsx?net=${encodeURIComponent(STDC_FILTER)}&token=${encodeURIComponent(token)}`;
  if (isLocal) { send({ cmd: "save_as", url, name }); return; }
  const a = document.createElement("a"); a.href = url; a.download = name;
  a.style.display = "none"; document.body.appendChild(a); a.click(); setTimeout(() => a.remove(), 5000);
  toast(`Saved ${name} – look in this device's Downloads`);
};


/* ----- Settings > Receivers: find which COM port the hotspot dongle is on (13 Dec: it moved from COM9 to COM12) ----- */
function renderHsPorts(d) {
  const ports = (d && d.ports) || [], saved = String((d && d.saved) || "").toUpperCase();
  $("hsFind").disabled = false;
  const KIND = { modem: "✔ hotspot dongle", busy: "in use", likely: "possibly the dongle", other: "", andysdr: "" };
  const modem = ports.find((p) => p.kind === "modem"), busy = ports.filter((p) => p.kind === "busy");
  $("hsFindMsg").textContent = modem ? `Found it on ${modem.port}${saved && saved !== modem.port.toUpperCase() ? ` (AndySDR had ${saved})` : ""}.`
    : busy.length ? `${busy.map((p) => p.port).join(", ")} ${busy.length > 1 ? "are" : "is"} open in another program – if BlueDV is running and working, that is the dongle. Close BlueDV and press Find again to be sure.`
    : ports.length ? "No hotspot dongle answered. Check it is plugged in (its light on), then try again." : "No COM ports found.";
  $("hsFindList").innerHTML = ports.length ? `<table class="mini"><tr><th>Port</th><th>Device</th><th>What is on it</th><th></th></tr>` +
    ports.map((p) => `<tr${p.kind === "modem" ? ' class="ok"' : ""}><td><b>${esc(p.port)}</b>${p.port.toUpperCase() === saved ? " (saved)" : ""}</td><td>${esc(p.desc)}</td>
      <td>${esc([KIND[p.kind], p.detail].filter(Boolean).join(" – "))}</td>
      <td>${["modem", "busy", "likely"].includes(p.kind) ? `<button class="btn sm" data-hsuse="${esc(p.port)}">Use</button>` : ""}</td></tr>`).join("") + "</table>" : "";
  $("hsFindList").querySelectorAll("[data-hsuse]").forEach((b) => b.onclick = () => {
    send({ cmd: "settings", values: { hotspot_modem_port: b.dataset.hsuse } });
    if ($("hsPort")) $("hsPort").value = b.dataset.hsuse;
    toast(`Hotspot dongle port set to ${b.dataset.hsuse} in AndySDR. In BlueDV choose ${b.dataset.hsuse} too (BlueDV's Setup, port).`, "info");
  });
}
if ($("hsFind")) $("hsFind").onclick = () => {
  $("hsFind").disabled = true; $("hsFindMsg").textContent = "Checking each COM port … (a few seconds each)"; $("hsFindList").innerHTML = "";
  send({ cmd: "hotspot_find" });
  setTimeout(() => { $("hsFind").disabled = false; }, 30000);
};

/* ----- MONITOR on the receiver you are viewing (13 Dec: it only worked on the RSP2, and sat in the Tools page) ----- */
function viewSquelch() {
  const id = window.RXID || "lband";
  if (id === "lband") return S.squelch;
  if (id === "discone" && window.RX3S) return RX3S.manual ? RX3S.m_squelch : RX3S.scan_sq;
  const r = (window.RXS || []).find((x) => x.id === id); return r && r.squelch != null ? r.squelch : -60;
}
const monPrev = {};
function monToggle() {
  const id = window.RXID || "lband", cur = viewSquelch();
  if (cur > -119) { monPrev[id] = cur; send({ cmd: "squelch", value: -120 }); toast("MONITOR on – squelch open", "info"); }
  else { const v = monPrev[id] != null ? monPrev[id] : -60; send({ cmd: "squelch", value: v }); toast(`MONITOR off – squelch back to ${v} dB`, "info"); }
  setTimeout(renderMonKey, 600);
}
function renderMonKey() { const k = document.querySelector('.fkeys [data-k="mon"]'); if (k) k.classList.toggle("on", viewSquelch() <= -119); }
setInterval(renderMonKey, 1000);
