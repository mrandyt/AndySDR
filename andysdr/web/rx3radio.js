/* Receiver 3 (discone) manual radio: waterfall + tune + listen. Fed by ws "spectrum3" / "audio3"; controls send rx3_* .
   Self-contained: its own small audio player and a compact waterfall, so it never touches the main radio's screen. */
(function () {
  const $ = (id) => document.getElementById(id);
  let spec3 = null, rows = [], MODE_BW = { WFM: 180000, NFM: 12500, AM: 10000, USB: 2700, LSB: 2700, CW: 500 };

  // ---- audio player (independent of the main one)
  const ap = {
    ctx: null, gain: null, node: null, ring: new Float32Array(48000 * 4), w: 0, r: 0, on: false, buffering: true,
    start() {
      try { this.ctx = new AudioContext({ sampleRate: 48000 }); } catch (e) { this.ctx = new AudioContext(); }
      this.r = this.w; this.buffering = true;
      this.gain = this.ctx.createGain(); this.gain.gain.value = 1.4;
      this.node = this.ctx.createScriptProcessor(2048, 0, 1);
      this.node.onaudioprocess = (ev) => this.pull(ev.outputBuffer.getChannelData(0));
      this.node.connect(this.gain).connect(this.ctx.destination);
      this.on = true; this.wake();
    },
    wake() { if (this.on && this.ctx && this.ctx.state !== "running" && this.ctx.state !== "closed") this.ctx.resume().catch(() => {}); },
    stop() { if (this.ctx) this.ctx.close(); this.ctx = null; this.on = false; },
    avail() { const N = this.ring.length; return (this.w - this.r + N) % N; },
    push(pcm) {
      if (!this.on) return; const N = this.ring.length;
      for (let i = 0; i < pcm.length; i++) { this.ring[this.w] = pcm[i] / 32768; this.w = (this.w + 1) % N; }
      if (this.avail() > 48000 * 1.2) this.r = (this.w - 48000 * 0.3 + N) % N;
    },
    pull(out) {
      const N = this.ring.length;
      if (this.buffering && this.avail() < 48000 * 0.15) { out.fill(0); return; }
      this.buffering = false;
      for (let i = 0; i < out.length; i++) { if (this.r === this.w) { out.fill(0, i); this.buffering = true; return; } out[i] = this.ring[this.r]; this.r = (this.r + 1) % N; }
    },
  };
  setInterval(() => ap.wake(), 1500);

  // ---- incoming data (called from app.js dispatch)
  window.rx3Spectrum = function (center, fs, freq, bytes) {
    const data = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
    spec3 = { center, fs, freq, data };
    draw();
  };
  window.rx3Audio = function (pcmBytes) { if (ap.on) ap.push(new Int16Array(pcmBytes.byteLength ? pcmBytes : pcmBytes.buffer)); };

  // ---- waterfall + trace
  function draw() {
    const c = $("rx3wf"), sc = $("rx3sp"); if (!c || !spec3) return;
    const W = c.width, H = c.height, SH = sc.height, d = spec3.data, n = d.length;
    const col = new Float32Array(W);
    for (let x = 0; x < W; x++) col[x] = d[Math.min(n - 1, Math.floor(x / W * n))];
    // trace
    const g = sc.getContext("2d"); g.fillStyle = "#07090b"; g.fillRect(0, 0, W, SH);
    g.strokeStyle = "#3aa3ff"; g.lineWidth = 1; g.beginPath();
    for (let x = 0; x < W; x++) { const y = SH - col[x] / 255 * SH; x ? g.lineTo(x, y) : g.moveTo(x, y); }
    g.stroke();
    // VFO marker
    const fLo = spec3.center - spec3.fs / 2, xf = (spec3.freq - fLo) / spec3.fs * W;
    g.strokeStyle = "#ff4040"; g.beginPath(); g.moveTo(xf, 0); g.lineTo(xf, SH); g.stroke();
    // waterfall scroll
    const w = c.getContext("2d");
    w.drawImage(c, 0, 0, W, H - 2, 0, 2, W, H - 2);
    const row = w.createImageData(W, 1);
    for (let x = 0; x < W; x++) { const p = col[x]; const b = p; row.data[x * 4] = p * 0.2; row.data[x * 4 + 1] = p * 0.5; row.data[x * 4 + 2] = Math.min(255, 60 + b); row.data[x * 4 + 3] = 255; }
    for (let j = 0; j < 2; j++) w.putImageData(row, 0, j);
    w.fillStyle = "rgba(255,64,64,0.8)"; w.fillRect(xf - 1, 0, 2, 3);
    $("rx3info").textContent = `centre ${(spec3.center / 1e6).toFixed(4)} · view ${(spec3.fs / 1e6).toFixed(2)} MHz · tuned ${(spec3.freq / 1e6).toFixed(5)}`;
  }

  // ---- status from server
  window.rx3RadioStatus = function (d) {
    if (!d) return;
    if (document.activeElement !== $("rx3Freq")) $("rx3Freq").value = (d.m_freq / 1e6).toFixed(4);
    $("rx3Mode").value = d.m_mode || "WFM";
    if (document.activeElement !== $("rx3GainM")) $("rx3GainM").value = d.m_gain == null ? "" : d.m_gain;
    if (document.activeElement !== $("rx3Sq")) $("rx3Sq").value = d.m_squelch ?? -60;
    $("rx3Manual").textContent = d.manual ? "■ Back to 406 watch" : "▶ Take over (manual radio)";
    $("rx3Manual").classList.toggle("running", !!d.manual);
    $("rx3rState").textContent = d.manual ? `Listening · ${(d.m_freq / 1e6).toFixed(4)} MHz ${d.m_mode} · signal ${d.m_level ?? "?"} dB`
      : `${d.doing || "Automatic"}${d.detail ? " – " + d.detail : ""} · level ${d.level ?? "?"} dB (set gain below)`;
    $("rx3Listen").disabled = !d.manual;
    if (document.activeElement !== $("rx3GainM")) $("rx3GainM").value = d.m_gain == null ? (d.gain ?? "") : d.m_gain;
    $("rx3rPanel").style.opacity = "1";
  };

  // ---- controls
  function tune(f, mode) { send({ cmd: "rx3_tune", freq: Math.round(f), mode: mode }); }
  function wire() {
    const step = () => +($("rx3Step").value) || 12500;
    $("rx3Manual").onclick = () => { const on = !$("rx3Manual").classList.contains("running"); send({ cmd: "rx3_manual", on }); if (on && !ap.on) {/* audio starts when they press Listen */} };
    $("rx3Freq").onchange = () => tune(parseFloat($("rx3Freq").value) * 1e6);
    $("rx3Dn").onclick = () => spec3 && tune(spec3.freq - step());
    $("rx3Up").onclick = () => spec3 && tune(spec3.freq + step());
    $("rx3Mode").onchange = () => send({ cmd: "rx3_set", mode: $("rx3Mode").value });
    $("rx3GainM").onchange = () => { const g = $("rx3GainM").value === "" ? 40 : +$("rx3GainM").value; send({ cmd: "rx3_cfg", gain: g }); send({ cmd: "rx3_set", gain: $("rx3GainM").value === "" ? "auto" : g }); };
    $("rx3Sq").oninput = () => send({ cmd: "rx3_set", squelch: +$("rx3Sq").value });
    window.rx3ToggleAudio = () => {
      if (ap.on) { ap.stop(); send({ cmd: "rx3_set", audio: false }); }
      else { ap.start(); send({ cmd: "rx3_set", audio: true }); }
      const on = ap.on, lbl = on ? "🔇 Stop audio" : "🔊 Listen";
      if ($("rx3Listen")) $("rx3Listen").textContent = lbl;
      if ($("rx3ScanListen")) $("rx3ScanListen").textContent = lbl;
    };
    $("rx3Listen").onclick = () => window.rx3ToggleAudio();
    const click = (e) => { if (!spec3) return; const r = e.target.getBoundingClientRect(); const fLo = spec3.center - spec3.fs / 2; const f = fLo + (e.clientX - r.left) / r.width * spec3.fs; tune(Math.round(f / step()) * step()); };
    $("rx3wf").onclick = click; $("rx3sp").onclick = click;
    const opt = (id) => { /* opening the tab asks the server for status */ };
  }
  if (document.readyState !== "loading") wire(); else document.addEventListener("DOMContentLoaded", wire);
})();
