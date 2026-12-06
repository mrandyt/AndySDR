// Test the pure L-band activity-log helpers (classify, logMerge) by loading lbandscan.js with a minimal window shim.
const fs = require("fs");
const code = fs.readFileSync(__dirname + "/../andysdr/web/lbandscan.js", "utf8");
const window = {}, document = { readyState: "complete", addEventListener() {}, getElementById: () => null };
new Function("window", "document", "spec", "S", "send", "toast", "localStorage", code)(
  window, document, null, {}, () => {}, () => {}, { getItem: () => null, setItem() {} });
const { classify, logMerge } = window.LBAND;
let ok = true;
const chk = (name, cond) => { if (!cond) { ok = false; console.log("FAIL " + name); } else console.log("PASS " + name); };

chk("STD-C region narrow = ship data", classify({ freq: 1537.1e6, width: 1500 }).sub === "stdc");
chk("AERO wide = AERO-H data", classify({ freq: 1545.2e6, width: 9000 }).data === true);
const v = classify({ freq: 1545.9e6, width: 6000 });
chk("mid-width AERO = voice, not data", v.voice === true && v.data === false);
chk("narrow AERO = aircraft data", classify({ freq: 1545.22e6, width: 1200 }).data === true);

let store = [];
logMerge(store, [{ freq: 1545220000, snr: 12, width: 1000 }], 1000);
logMerge(store, [{ freq: 1545220300, snr: 18, width: 1000 }], 7000);   // same carrier, drifted 300 Hz, later
chk("same carrier merged to one entry", store.length === 1);
chk("duration accumulates", store[0].last - store[0].first === 6000);
chk("peak kept", store[0].peak === 18);
chk("drift tracked", Math.abs(store[0].freq - 1545220090) < 200);
logMerge(store, [{ freq: 1538000000, snr: 9, width: 1500 }], 8000);
chk("new carrier added", store.length === 2);
chk("sorted by freq", store[0].freq < store[1].freq);

console.log(ok ? "lband log OK" : "lband log FAILED");
process.exit(ok ? 0 : 1);
