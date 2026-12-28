/* APRS tab (28 Dec 2026): stations heard by the RT-950 Pro over Bluetooth, or by multimon-ng on any receiver.
   The map, its style, the units and your position are shared with the ADS-B and AIS tabs. */
(function () {
  "use strict";
  const AP = { st: [], packets: [], messages: [], link: {}, t: 0, sel: null, view: { lat: 52.7, lon: -2.4, z: 8, user: false }, raf: 0, hit: [], sort: { k: "age", dir: 1 }, csv: "", seen: 0 };
  const GLYPH = { walk: "🚶", car: "🚗", house: "🏠", wx: "⛅", relay: "📡", air: "✈️", boat: "⛵", other: "📍" };
  const COL = { walk: "#ff7ac6", car: "#4d8dff", house: "#8bc34a", wx: "#35d6d0", relay: "#b27cff", air: "#ff9f1a", boat: "#19c7d9", other: "#aab4c0" };
  const open = () => $("tab-aprs").classList.contains("active");
  const ageOf = (s) => Math.round(s.age + Math.max(0, (performance.now() - AP.t) / 1000));
  const ago = (s) => s < 90 ? s + " s" : s < 5400 ? Math.round(s / 60) + " min" : (s / 3600).toFixed(1) + " h";
  const clock = (t) => { const d = new Date(t * 1000), p = (n) => String(n).padStart(2, "0"); return `${p(d.getHours())}:${p(d.getMinutes())}`; };
  const met = () => adsMet(), dist = (km) => (met() ? km : km / 1.852), du = () => (met() ? "km" : "NM");
  const kmh = (v) => (met() ? Math.round(v) + " km/h" : Math.round(v / 1.609) + " mph");
  const wxText = (w) => !w ? "" : [w.temp_c != null ? w.temp_c + " °C" : "", w.wind_kmh != null ? "wind " + kmh(w.wind_kmh) + (w.wind_dir != null ? " from " + w.wind_dir + "°" : "") : "",
    w.gust_kmh ? "gusts " + kmh(w.gust_kmh) : "", w.hum != null ? w.hum + "% damp" : "", w.press != null ? w.press + " hPa" : "", w.rain_mm ? "rain " + w.rain_mm + " mm/h" : ""].filter(Boolean).join(" · ");

  function list() {
    const q = $("apFind").value.trim().toLowerCase(), show = $("apShow").value, max = +$("apAge").value;
    const test = { "": () => true, mine: (s) => s.mine, moving: (s) => (s.kmh || 0) > 2, wx: (s) => s.wx || s.group === "wx", relay: (s) => s.group === "relay", object: (s) => s.kind === "object" }[show] || (() => true);
    let a = AP.st.filter((s) => ageOf(s) <= max && test(s));
    if (q) a = a.filter((s) => [s.call, s.comment, s.status, s.sname, s.by].some((v) => v && String(v).toLowerCase().includes(q)));
    const k = AP.sort.k, val = (s) => k === "age" ? ageOf(s) : k === "say" ? (s.comment || s.status || "") : s[k];
    return a.sort((x, y) => { const p = val(x), r = val(y); if (p == null && r == null) return 0; if (p == null) return 1; if (r == null) return -1; return (typeof p === "string" ? p.localeCompare(r) : p - r) * AP.sort.dir; });
  }

  function link() {
    const l = AP.link, led = $("apLed"), S2 = l.state || "off";
    led.className = "led" + (S2 === "connected" ? " ok on" : S2 === "off" ? "" : S2 === "waiting" ? " red on" : " orange on");
    if (document.activeElement !== $("apOn")) $("apOn").checked = !!l.on;
    const sel = $("apDev");
    if (document.activeElement !== sel) {
      const opts = (l.found || []).map((x) => [x.address, `${x.name}${x.likely ? " ★" : ""} (${x.address})`]);
      if (l.address && !opts.some((o) => o[0] === l.address)) opts.unshift([l.address, l.address]);
      const html = `<option value="">Any RT-950 Pro nearby</option>` + opts.map((o) => `<option value="${esc(o[0])}">${esc(o[1])}</option>`).join("");
      if (sel.dataset.h !== html) { sel.innerHTML = html; sel.dataset.h = html; }
      sel.value = l.address || "";
    }
    $("apScan").disabled = !!l.scanning; $("apScan").textContent = l.scanning ? "Looking …" : "🔍 Find";
    const n = l.packets || 0;
    $("apStat").textContent = S2 === "connected" ? `Connected${l.device ? " to " + l.device : ""} · ${n} packet${n === 1 ? "" : "s"}` + (l.last ? `, last at ${clock(l.last)}` : " so far. It shows a station as soon as the radio hears one.") + (l.unread ? ` · ${l.unread} not readable` : "")
      : S2 === "looking" ? "Looking for the radio …" : S2 === "connecting" ? "Connecting …" : S2 === "waiting" ? "Not connected: " + (l.error || "trying again soon") : "Off";
  }

  function count() {
    const pos = AP.st.filter((s) => s.lat != null).length, dis = window.RX3S && RX3S.running && RX3S.decoder === "data";
    $("apCount").textContent = `${AP.st.length} station${AP.st.length === 1 ? "" : "s"} in the last day (${pos} on the map) · ${AP.today || 0} packets since AndySDR started today` + (dis ? ` · the discone is listening on ${(RX3S.m_freq / 1e6).toFixed(3)} MHz` : "");
  }

  function table() {
    const rows = list(), th = $("apTable").querySelector("thead tr");
    if (!th.dataset.done) {
      th.innerHTML = [["group", ""], ["call", "Who"], ["age", "Heard"], ["sname", "What"], ["km", "Dist"], ["brg", "Brg"], ["kmh", "Speed"], ["say", "Says"], ["via", "Heard via"], ["rx", "On"], ["n", "Packets"]].map(([k, h]) => `<th data-k="${k}" title="Click to sort">${h}</th>`).join("");
      th.dataset.done = "1";
      th.onclick = (e) => { const c = e.target.closest("th[data-k]"); if (!c) return; const k = c.dataset.k; AP.sort = { k, dir: AP.sort.k === k ? -AP.sort.dir : 1 }; table(); };
    }
    th.querySelectorAll("th").forEach((c) => c.classList.toggle("sorted", c.dataset.k === AP.sort.k));
    th.querySelector('th[data-k="km"]').textContent = "Dist " + du();
    $("apTable").querySelector("tbody").innerHTML = rows.slice(0, 400).map((s) => {
      const say = wxText(s.wx) || s.comment || s.status || "";
      return `<tr data-c="${esc(s.call)}" class="${AP.sel === s.call ? "sel" : ""}${ageOf(s) > 3600 ? " old" : ""}${s.mine ? " mine" : ""}"><td class="sym">${GLYPH[s.group] || GLYPH.other}</td><td class="nw"><b>${esc(s.call)}</b></td><td class="nw">${ago(ageOf(s))}</td><td>${esc(s.sname || (s.kind === "object" ? "Object" : ""))}</td>
        <td>${s.km != null ? dist(s.km).toFixed(1) : ""}</td><td>${s.brg != null ? s.brg + "°" : ""}</td><td class="nw">${s.kmh > 0.5 ? kmh(s.kmh) : ""}</td><td class="say" title="${esc(say)}">${esc(say)}</td>
        <td>${esc(s.via || (s.direct ? "direct" : ""))}</td><td class="nw">${esc(s.rx || "")}</td><td>${s.n}</td></tr>`;
    }).join("") || `<tr><td colspan="11" class="muted">${AP.st.length ? "No stations match." : "Nobody heard yet. Switch the RT-950 Pro link on, or press ▶ Listen on the discone. In a quiet area a packet every few minutes is normal."}</td></tr>`;
    const q = (v) => v == null ? "" : /[",\n]/.test(String(v)) ? '"' + String(v).replace(/"/g, '""') + '"' : v;
    AP.csv = "call,what,lat,lon,km,bearing,speed_kmh,height_m,says,weather,via,heard_on,heard_s_ago,packets\n" +
      rows.map((s) => [s.call, s.sname, s.lat, s.lon, s.km, s.brg, s.kmh, s.alt_m, s.comment || s.status, wxText(s.wx), s.via || (s.direct ? "direct" : ""), s.rx, ageOf(s), s.n].map(q).join(",")).join("\n");
    detail(); count();
  }

  function lists() {
    const put = (id, html) => { const e = $(id), end = e.scrollTop < 8; if (e.dataset.h === html) return; e.innerHTML = html; e.dataset.h = html; if (end) e.scrollTop = 0; };   // newest first
    put("apMsgs", AP.messages.slice().reverse().map((m) => `<div class="${m.mine ? "me" : ""}"><span class="t">${clock(m.t)}</span><b>${esc(m.src)}</b> → ${esc(m.to)}: ${esc(m.text)}</div>`).join("") || `<div class="muted">No messages yet.</div>`);
    put("apPkts", AP.packets.slice().reverse().map((p) => `<div title="${esc(p.src + ">" + p.dst + (p.path.length ? "," + p.path.join(",") : "") + ":" + p.raw)}"><span class="t">${clock(p.t)}</span><b>${esc(p.src)}</b> ${esc(p.text)} <span class="muted">· ${esc(p.rx)}</span></div>`).join("") || `<div class="muted">No packets yet.</div>`);
  }

  function detail() {
    const el = $("apDetail"), s = AP.st.find((x) => x.call === AP.sel), row = (k, v) => v == null || v === "" ? "" : `<div><span class="muted">${k}</span> ${esc(String(v))}</div>`;
    if (!s) { el.hidden = true; return; }
    el.hidden = false;
    el.innerHTML = `<button class="x" id="apDetX">✕</button><b class="big">${GLYPH[s.group] || GLYPH.other} ${esc(s.call)}</b>
      ${row("What", s.sname)}${row("Placed by", s.by)}${row("Says", s.comment)}${row("Status", s.status)}${row("Weather", wxText(s.wx))}
      ${row("Speed", s.kmh > 0.5 ? kmh(s.kmh) + (s.cse != null ? ", heading " + s.cse + "°" : "") : "")}${row("Height", s.alt_m != null ? (met() ? s.alt_m + " m" : Math.round(s.alt_m * 3.281) + " ft") : "")}
      ${row("Position", s.lat != null ? s.lat.toFixed(4) + ", " + s.lon.toFixed(4) + (s.vague ? " (roughly)" : "") : "not sent")}${row("From me", s.km != null ? dist(s.km).toFixed(1) + " " + du() + ", " + s.brg + "°" : "")}
      ${row("Heard", ago(ageOf(s)) + " ago, " + s.n + " packet" + (s.n === 1 ? "" : "s") + " on " + (s.rx || "?") + (s.via ? " via " + s.via : s.direct ? ", direct" : ""))}`;
    $("apDetX").onclick = () => { AP.sel = null; table(); draw(); };
  }

  // ---- the map
  function size() {
    const c = $("apMap"), r = c.parentElement.getBoundingClientRect(), dpr = window.devicePixelRatio || 1, w = Math.max(200, Math.round(r.width)), h = Math.max(200, Math.round(r.height));
    if (c.width !== Math.round(w * dpr) || c.height !== Math.round(h * dpr)) { c.width = Math.round(w * dpr); c.height = Math.round(h * dpr); c.style.width = w + "px"; c.style.height = h + "px"; }
    return [c.getContext("2d"), w, h, dpr];
  }
  function fit() {
    const r = adsRef(), all = AP.st.filter((s) => s.lat != null && ageOf(s) < 21600);
    let near = r ? all.filter((s) => s.km != null && s.km < 250) : all;          // one packet from the ISS or a balloon must not zoom out to all of Europe
    if (!near.length) near = all;
    const pts = near.map((s) => [s.lat, s.lon]); if (r) pts.push(r);
    if (!pts.length) return;
    const [, w, h] = size(), la = pts.map((p) => p[0]), lo = pts.map((p) => p[1]), cLat = (Math.min(...la) + Math.max(...la)) / 2, cLon = (Math.min(...lo) + Math.max(...lo)) / 2;
    let z = 13;
    for (; z > 3; z -= 0.25) { const cx = adsMx(cLon, z), cy = adsMy(cLat, z); if (pts.every((p) => Math.abs(adsMx(p[1], z) - cx) < w * 0.42 && Math.abs(adsMy(p[0], z) - cy) < h * 0.42)) break; }
    Object.assign(AP.view, { lat: cLat, lon: cLon, z: Math.min(z, 12) });
  }
  function zoom(dz, px, py) {
    const [, w, h] = size(), v = AP.view; px = px ?? w / 2; py = py ?? h / 2;
    const lon = adsLon(adsMx(v.lon, v.z) + px - w / 2, v.z), lat = adsLat(adsMy(v.lat, v.z) + py - h / 2, v.z);
    v.z = Math.max(3, Math.min(15, v.z + dz)); v.user = true;
    v.lon = adsLon(adsMx(lon, v.z) - (px - w / 2), v.z); v.lat = adsLat(adsMy(lat, v.z) - (py - h / 2), v.z);
    draw();
  }
  function draw() { if (!AP.raf) AP.raf = requestAnimationFrame(render); }
  function render() {
    AP.raf = 0; if (!open()) return;
    const [ctx, w, h, dpr] = size(), v = AP.view, z = v.z, light = adsLight(), style = adsMapStyle();
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = light ? "#dfe8ee" : "#16222e"; ctx.fillRect(0, 0, w, h);
    const ox = adsMx(v.lon, z) - w / 2, oy = adsMy(v.lat, z) - h / 2, P = (la, lo) => [adsMx(lo, z) - ox, adsMy(la, z) - oy];
    if (style === "bright" || style === "dark") {
      const zi = Math.max(3, Math.min(15, Math.round(z))), n = 2 ** zi, ts = 256 * 2 ** (z - zi);
      ctx.save(); if (!light && "filter" in ctx) ctx.filter = "invert(1) hue-rotate(180deg) brightness(.95) saturate(.6)";
      for (let tx = Math.floor(ox / ts); tx <= Math.floor((ox + w) / ts); tx++) for (let ty = Math.max(0, Math.floor(oy / ts)); ty <= Math.min(n - 1, Math.floor((oy + h) / ts)); ty++) {
        const key = `${zi}/${((tx % n) + n) % n}/${ty}`; let im = ADS.tiles.get(key);
        if (!im) {
          if (ADS.tiles.size > 400) ADS.tiles.delete(ADS.tiles.keys().next().value);
          im = new Image(); im._ok = false; im.onload = () => { im._ok = true; draw(); aisDraw(); adsDraw(); }; im.src = `https://tile.openstreetmap.org/${key}.png`; ADS.tiles.set(key, im);
        }
        if (im._ok) ctx.drawImage(im, Math.round(tx * ts - ox), Math.round(ty * ts - oy), Math.ceil(ts) + 1, Math.ceil(ts) + 1); else im.addEventListener("load", draw, { once: true });
      }
      ctx.restore();
      ctx.fillStyle = "rgba(0,0,0,.55)"; ctx.fillRect(w - 168, h - 17, 168, 17); ctx.fillStyle = "#cfd6df"; ctx.font = "10px sans-serif"; ctx.textAlign = "right"; ctx.fillText("© OpenStreetMap contributors", w - 5, h - 5);
    }
    const ref = adsRef();
    if (ref) { const [x, y] = P(ref[0], ref[1]); ctx.fillStyle = "#4ddb7a"; ctx.beginPath(); ctx.arc(x, y, 5, 0, 7); ctx.fill(); ctx.strokeStyle = light ? "#fff" : "#0b0e12"; ctx.lineWidth = 1.5; ctx.stroke(); }
    const rows = list().filter((s) => s.lat != null).sort((a, b) => (a.mine - b.mine) || ageOf(b) - ageOf(a)), names = $("apNames").checked, trails = $("apTrails").checked;
    AP.hit = []; ctx.textAlign = "left";
    for (const s of rows) {
      const [x, y] = P(s.lat, s.lon), a = ageOf(s) > 10800 ? 0.45 : ageOf(s) > 3600 ? 0.7 : 1, col = s.mine ? "#ffcc33" : COL[s.group] || COL.other;
      if ((trails || s.call === AP.sel) && s.trail && s.trail.length) { ctx.globalAlpha = 0.7 * a; ctx.strokeStyle = col; ctx.lineWidth = 2; ctx.beginPath(); s.trail.forEach((p, i) => { const [tx, ty] = P(p[0], p[1]); i ? ctx.lineTo(tx, ty) : ctx.moveTo(tx, ty); }); ctx.lineTo(x, y); ctx.stroke(); }
      if (x < -30 || y < -30 || x > w + 30 || y > h + 30) continue;
      AP.hit.push([x, y, s.call]);
      ctx.globalAlpha = a; ctx.fillStyle = light ? "#ffffff" : "#101820"; ctx.strokeStyle = col; ctx.lineWidth = s.mine ? 3 : 2;
      ctx.beginPath(); ctx.arc(x, y, 11, 0, 7); ctx.fill(); ctx.stroke();
      ctx.fillStyle = light ? "#101820" : "#fff"; ctx.font = "12px 'Segoe UI Emoji','Noto Color Emoji',sans-serif"; ctx.textAlign = "center"; ctx.textBaseline = "middle"; ctx.fillText(GLYPH[s.group] || GLYPH.other, x, y + 0.5);
      ctx.textAlign = "left"; ctx.textBaseline = "alphabetic";
      if (s.kmh > 2 && s.cse != null) { const r = (s.cse - 90) * Math.PI / 180; ctx.strokeStyle = col; ctx.lineWidth = 2.5; ctx.beginPath(); ctx.moveTo(x + 11 * Math.cos(r), y + 11 * Math.sin(r)); ctx.lineTo(x + 22 * Math.cos(r), y + 22 * Math.sin(r)); ctx.stroke(); }
      if (s.call === AP.sel) { ctx.strokeStyle = "#ffcc33"; ctx.lineWidth = 2.5; ctx.beginPath(); ctx.arc(x, y, 16, 0, 7); ctx.stroke(); }
      if ((names && z >= 7) || s.mine || s.call === AP.sel) { ctx.font = (s.mine ? "bold " : "") + "11px sans-serif"; ctx.lineWidth = 3; ctx.strokeStyle = light ? "rgba(255,255,255,.9)" : "rgba(0,0,0,.8)"; ctx.fillStyle = light ? "#10202e" : "#e8edf3"; ctx.strokeText(s.call, x + 14, y - 5); ctx.fillText(s.call, x + 14, y - 5); }
      ctx.globalAlpha = 1;
    }
    if (!rows.length) { ctx.fillStyle = light ? "#3c4c5c" : "#9fb0c3"; ctx.font = "13px sans-serif"; ctx.textAlign = "center"; ctx.fillText(AP.st.length ? "No station with a position matches" : "No stations yet", w / 2, h / 2); }
  }

  // ---- from the server
  window.onAprs = (d) => {
    AP.st = d.stations || []; AP.packets = d.packets || []; AP.messages = d.messages || []; AP.today = d.today; AP.t = performance.now();
    if (document.activeElement !== $("apCall") && d.call != null) $("apCall").value = d.call;
    if (!AP.view.user) fit();
    if (open()) { table(); lists(); draw(); AP.seen = Date.now() / 1000; }
    else { const b = $("aprsBadge"), n = AP.packets.filter((p) => p.t > AP.seen).length; b.textContent = n; b.hidden = !n; }
  };
  window.onRt950 = (d) => { AP.link = d || {}; link(); };
  window.aprsShown = () => { $("aprsBadge").hidden = true; AP.seen = Date.now() / 1000; send({ cmd: "aprs_status" }); link(); table(); lists(); if (!AP.view.user) fit(); draw(); };

  // ---- the controls
  $("apOn").onchange = () => send({ cmd: "rt950_cfg", on: $("apOn").checked });
  $("apDev").onchange = () => send({ cmd: "rt950_cfg", address: $("apDev").value });
  $("apScan").onclick = () => send({ cmd: "rt950_scan" });
  $("apDis").onclick = () => { send({ cmd: "rx3_tune", freq: 144800000, mode: "NFM" }); setTimeout(() => send({ cmd: "rx_cmd", id: "discone", action: "decoder", value: "data" }), 300); toast("Discone on 144.800 MHz, packet decoder running", "info"); };
  $("apCall").onchange = () => { $("apCall").value = $("apCall").value.trim().toUpperCase(); send({ cmd: "aprs_call", call: $("apCall").value }); };
  $("apClear").onclick = () => { if (confirm("Clear the stations, packets and messages on screen? The daily files are kept.")) { AP.sel = null; send({ cmd: "aprs_clear" }); } };
  $("apCsv").onclick = () => { $("apCsv").href = URL.createObjectURL(new Blob(["\ufeff" + AP.csv], { type: "text/csv" })); };
  ["apShow", "apAge", "apTrails", "apNames"].forEach((id) => ($(id).onchange = () => { table(); draw(); }));
  $("apFind").oninput = () => { table(); draw(); };
  $("apFit").onclick = () => { AP.view.user = false; fit(); draw(); };
  $("apIn").onclick = () => zoom(1); $("apOut").onclick = () => zoom(-1);
  $("apTable").querySelector("tbody").addEventListener("click", (e) => {
    const tr = e.target.closest("tr[data-c]"); if (!tr) return;
    const s = AP.st.find((x) => x.call === tr.dataset.c); AP.sel = AP.sel === tr.dataset.c ? null : tr.dataset.c;
    if (AP.sel && s && s.lat != null) { AP.view.lat = s.lat; AP.view.lon = s.lon; AP.view.user = true; }
    table(); draw();
  });
  const c = $("apMap"); let drag = null;
  c.addEventListener("pointerdown", (e) => { c.setPointerCapture(e.pointerId); drag = { x: e.clientX, y: e.clientY, lat: AP.view.lat, lon: AP.view.lon, moved: false }; c.classList.add("drag"); });
  c.addEventListener("pointermove", (e) => {
    if (!drag) return; const dx = e.clientX - drag.x, dy = e.clientY - drag.y; if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true; if (!drag.moved) return;
    const z = AP.view.z; AP.view.lon = adsLon(adsMx(drag.lon, z) - dx, z); AP.view.lat = adsLat(adsMy(drag.lat, z) - dy, z); AP.view.user = true; draw();
  });
  c.addEventListener("pointerup", (e) => {
    c.classList.remove("drag");
    if (drag && !drag.moved) {
      const r = c.getBoundingClientRect(), x = e.clientX - r.left, y = e.clientY - r.top; let best = null, bd = 18;
      for (const [hx, hy, id] of AP.hit) { const dd = Math.hypot(hx - x, hy - y); if (dd < bd) { bd = dd; best = id; } }
      AP.sel = best === AP.sel ? null : best; table(); draw();
    }
    drag = null;
  });
  c.addEventListener("wheel", (e) => { e.preventDefault(); const r = c.getBoundingClientRect(); zoom(e.deltaY < 0 ? 0.5 : -0.5, e.clientX - r.left, e.clientY - r.top); }, { passive: false });
  c.addEventListener("dblclick", (e) => { const r = c.getBoundingClientRect(); zoom(1, e.clientX - r.left, e.clientY - r.top); });
  new ResizeObserver(() => draw()).observe(c.parentElement);
  setInterval(() => { if (open()) table(); }, 5000);
})();
