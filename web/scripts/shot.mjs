// Screenshot a run in the real browser via Chrome's DevTools Protocol.
//
// The map is a live React + SVG surface, and the two things worth checking
// here -- whether a chip reads the measured value and whether a button fits
// its box -- are both things only a real layout engine can answer. jsdom
// renders the markup but not the geometry.
//
// usage: node scripts/shot.mjs <runId> <out.png> [--light] [--hide-labels]
import { spawn } from "node:child_process";
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const PORT = process.env.IDM_PORT || "5176";
const [runId, outPath] = process.argv.slice(2);
const light = process.argv.includes("--light");
const hideLabels = process.argv.includes("--hide-labels");
const zoom = process.argv.includes("--zoom");

const profile = mkdtempSync(join(tmpdir(), "idm-shot-"));
const chrome = spawn(CHROME, [
  "--headless=new", "--remote-debugging-port=9333", "--hide-scrollbars",
  "--disable-gpu", "--no-sandbox", "--run-all-compositor-stages-before-draw",
  `--user-data-dir=${profile}`, "--window-size=1500,1000", "about:blank",
], { stdio: "ignore" });

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const step = (m) => console.error("[step]", m);

// Chrome needs a moment before its debugging socket answers.
let targets;
for (let i = 0; i < 40; i++) {
  await sleep(250);
  try {
    targets = await (await fetch("http://127.0.0.1:9333/json/list")).json();
    if (targets.some((t) => t.webSocketDebuggerUrl)) break;
  } catch {}
}
step('found targets');
const target = targets.find((t) => t.type === "page" && t.webSocketDebuggerUrl);
if (!target) { chrome.kill(); throw new Error("chrome never came up"); }

step('opening ws');
const ws = new WebSocket(target.webSocketDebuggerUrl);
await new Promise((r) => (ws.onopen = r));

step('ws open');
let id = 0;
const pending = new Map();
ws.onmessage = (ev) => {
  const msg = JSON.parse(ev.data);
  if (msg.id && pending.has(msg.id)) {
    pending.get(msg.id)(msg.result);
    pending.delete(msg.id);
  }
};
const send = (method, params = {}) =>
  new Promise((res) => { pending.set(++id, res); ws.send(JSON.stringify({ id, method, params })); });

// Poll until an expression goes truthy rather than guessing at a sleep.
const until = async (expr, what, ms = 30000) => {
  const stop = Date.now() + ms;
  for (;;) {
    if (await evaluate(expr)) return;
    if (Date.now() > stop) throw new Error(`timed out waiting for ${what}`);
    await sleep(250);
  }
};

const evaluate = async (expr) => {
  const r = await send("Runtime.evaluate", {
    expression: expr, awaitPromise: true, returnByValue: true,
  });
  if (r?.exceptionDetails) throw new Error(JSON.stringify(r.exceptionDetails.exception?.description || r.exceptionDetails));
  return r?.result?.value;
};

step('sending Page.enable');
await send("Page.enable");
await send("Runtime.enable");
ws.addEventListener("message", (ev) => {
  const m = JSON.parse(ev.data);
  if (m.method === "Runtime.consoleAPICalled" && ["error","warning"].includes(m.params.type))
    console.error("[console." + m.params.type + "]", m.params.args.map(a => a.value ?? a.description).join(" "));
  if (m.method === "Runtime.exceptionThrown")
    console.error("[pageerror]", m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text);
});
// Theme is stored per-origin, so it has to be set on the origin before the
// app boots. Dark is the default now; --light forces the other one.
await send("Page.navigate", { url: `http://localhost:${PORT}/` });
await sleep(1200);
await evaluate(`localStorage.setItem("idm-theme", ${JSON.stringify(light ? "light" : "dark")})`);

await send("Page.navigate", { url: `http://localhost:${PORT}/` });
await until(`document.querySelectorAll(".history-item").length > 0`, "history to load");

// The history sidebar is the only way in to a stored run, and its entries
// carry no id in their text -- they are thumbnails. The list is rendered in
// the order /api/runs returns, so position is the reliable handle.
const idx = (await (await fetch(`http://localhost:${PORT}/api/runs`)).json())
  .findIndex((r) => r.id === runId);
if (idx < 0) { chrome.kill(); throw new Error(`run ${runId} is not in history`); }
const opened = await evaluate(`(() => {
  const items = [...document.querySelectorAll(".history-item")];
  if (!items[${idx}]) return "no-item-at:${idx}/" + items.length;
  items[${idx}].click();
  return "clicked index ${idx} of " + items.length;
})()`);
await until(`!!document.querySelector(".map-zoom button")`, "the map to render");
await sleep(800);

if (zoom) {
  await evaluate(`document.querySelectorAll(".map-zoom button")[0].click()`);
  await sleep(600);
}

if (hideLabels) {
  await evaluate(`(() => {
    const b = document.querySelector(".map-toggle-labels");
    if (b) { b.click(); return "toggled"; }
    return "no-button";
  })()`);
  await sleep(600);
}

step('reporting');
const report = await evaluate(`(() => {
  const chips = [...document.querySelectorAll(".chip")].map((c) => c.className.includes("chip-good") ? "PASS " + c.textContent.trim() : "FAIL " + c.textContent.trim());
  const zoom = [...document.querySelectorAll(".map-zoom button")].map((b) => {
    const r = b.getBoundingClientRect();
    return b.textContent.trim() + " " + Math.round(r.width) + "x" + Math.round(r.height);
  });
  return JSON.stringify({
    open: report_open(),
    chips,
    zoom,
    districtLabels: document.querySelectorAll(".district-labels .dl-num").length,
    countyLabels: document.querySelectorAll(".county-labels text, .county-label").length,
  }, null, 2);
  function report_open() {
    const t = document.querySelector(".panel-title");
    return t ? t.textContent : "(none)";
  }
})()`);
console.log("open:", opened);
console.log(report);

step('capturing');
await send("Page.startScreencast", { format: "png", everyNthFrame: 1 });
await sleep(1200);
await send("Emulation.setDeviceMetricsOverride", {
  width: 1500, height: 1000, deviceScaleFactor: 1, mobile: false,
});
const shot = await Promise.race([
  send("Page.captureScreenshot", { format: "png", captureBeyondViewport: true }),
  sleep(15000).then(() => null),
]);
if (shot?.data) { writeFileSync(outPath, Buffer.from(shot.data, "base64")); step("wrote " + outPath); }
else step("screenshot timed out; DOM report above still valid");



await send("Page.stopScreencast").catch(() => {});
ws.close();
chrome.kill();
