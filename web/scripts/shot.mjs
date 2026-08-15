// Open a stored run in a real browser, report what the DOM actually says, and
// save a screenshot.
//
// The map is a live React + SVG surface, and the questions worth asking of it
// -- does this chip read the measured value, does this button fit its box --
// are ones only a real layout engine answers. jsdom gives markup but not
// geometry, which is how a hardcoded green "Rook contiguity" chip sat over a
// map the solver had already called non-contiguous.
//
// usage: node scripts/shot.mjs <runId> <out.png> [--light] [--hide-labels] [--zoom]
//
// The run must already exist in the server's history. Start the server first:
//   npm start        (then IDM_PORT=<port> if it did not land on 5176)
import { spawn } from "node:child_process";
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const PORT = process.env.IDM_PORT || "5176";
const ORIGIN = `http://localhost:${PORT}`;
const DEBUG_PORT = 9333;

const [runId, outPath] = process.argv.slice(2);
const flag = (name) => process.argv.includes(name);
if (!runId || !outPath) {
  console.error("usage: node scripts/shot.mjs <runId> <out.png> [--light] [--hide-labels] [--zoom]");
  process.exit(2);
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const step = (m) => console.error("[step]", m);

const profile = mkdtempSync(join(tmpdir(), "idm-shot-"));
const chrome = spawn(CHROME, [
  "--headless=new", `--remote-debugging-port=${DEBUG_PORT}`,
  "--hide-scrollbars", "--disable-gpu",
  `--user-data-dir=${profile}`, "--window-size=1500,1000", "about:blank",
], { stdio: "ignore" });

const die = (msg) => { chrome.kill(); throw new Error(msg); };

// Chrome takes a moment to answer on its debugging socket.
let target;
for (let i = 0; i < 40 && !target; i++) {
  await sleep(250);
  try {
    const targets = await (await fetch(`http://127.0.0.1:${DEBUG_PORT}/json/list`)).json();
    target = targets.find((t) => t.type === "page" && t.webSocketDebuggerUrl);
  } catch {}
}
if (!target) die("chrome never came up");

const ws = new WebSocket(target.webSocketDebuggerUrl);
await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });

let id = 0;
const pending = new Map();
ws.onmessage = (ev) => {
  const msg = JSON.parse(ev.data);
  if (msg.id && pending.has(msg.id)) {
    pending.get(msg.id)(msg);
    pending.delete(msg.id);
  } else if (msg.method === "Runtime.exceptionThrown") {
    const d = msg.params.exceptionDetails;
    console.error("[pageerror]", d.exception?.description || d.text);
  } else if (msg.method === "Runtime.consoleAPICalled" && msg.params.type === "error") {
    console.error("[console]", msg.params.args.map((a) => a.value ?? a.description).join(" "));
  }
};

const send = (method, params = {}) =>
  new Promise((resolve) => {
    pending.set(++id, resolve);
    ws.send(JSON.stringify({ id, method, params }));
  });

const evaluate = async (expression) => {
  const { result, error } = await send("Runtime.evaluate", {
    expression, awaitPromise: true, returnByValue: true,
  });
  if (error) die(`CDP: ${error.message}`);
  if (result?.exceptionDetails) {
    die(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
  }
  return result?.result?.value;
};

// Wait on a condition rather than guessing a sleep: 45 runs and a 741 KB
// outline file land at a time that varies enough to race a fixed delay.
const until = async (expression, what, ms = 30000) => {
  const stop = Date.now() + ms;
  while (!(await evaluate(expression))) {
    if (Date.now() > stop) die(`timed out waiting for ${what}`);
    await sleep(250);
  }
};

await send("Page.enable");
await send("Runtime.enable");

// The theme lives in localStorage, so it has to be written to the origin
// before the app boots. Dark is the product default; --light forces the other.
step("setting theme");
await send("Page.navigate", { url: ORIGIN });
await until("!!document.querySelector('#root *')", "the app to mount");
await evaluate(`localStorage.setItem("idm-theme", ${JSON.stringify(flag("--light") ? "light" : "dark")})`);

step("loading history");
await send("Page.navigate", { url: ORIGIN });
await until("document.querySelectorAll('.history-item').length > 0", "history to load");

// The sidebar is the only way in to a stored run, and its entries carry no id
// in their text -- they are thumbnails. The list renders in the order
// /api/runs returns, so position is the reliable handle.
const idx = (await (await fetch(`${ORIGIN}/api/runs`)).json()).findIndex((r) => r.id === runId);
if (idx < 0) die(`run ${runId} is not in the server's history`);
step(`opening run at index ${idx}`);
await evaluate(`document.querySelectorAll(".history-item")[${idx}].click()`);
await until("!!document.querySelector('.map-zoom button')", "the map to render");
await sleep(800);

// Zooming is what brings the reset control into existence: at the whole-state
// view there is nothing to reset to.
if (flag("--zoom")) {
  await evaluate(`document.querySelectorAll(".map-zoom button")[0].click()`);
  await sleep(600);
}
if (flag("--hide-labels")) {
  await evaluate(`document.querySelector(".map-toggle-labels").click()`);
  await sleep(600);
}

const report = await evaluate(`JSON.stringify({
  chips: [...document.querySelectorAll(".chip")].map(
    (c) => (c.className.includes("chip-good") ? "PASS " : "FAIL ") + c.textContent.trim()),
  zoom: [...document.querySelectorAll(".map-zoom button")].map((b) => {
    const r = b.getBoundingClientRect();
    return b.textContent.trim() + " " + Math.round(r.width) + "x" + Math.round(r.height);
  }),
  districtLabels: document.querySelectorAll(".district-labels .dl-num").length,
  countyLabels: document.querySelectorAll(".county-labels text, .county-label").length,
}, null, 2)`);
console.log(report);

// New headless will not composite a frame for a page it considers hidden, and
// captureScreenshot then blocks forever. A screencast makes the compositor
// produce frames, after which an ordinary capture returns. Without it this
// either hangs or -- with fromSurface:false -- writes an empty rectangle.
step("capturing");
await send("Page.startScreencast", { format: "png", everyNthFrame: 1 });
await sleep(1200);
const shot = await Promise.race([
  send("Page.captureScreenshot", { format: "png", captureBeyondViewport: true }),
  sleep(15000).then(() => null),
]);
await send("Page.stopScreencast");

if (shot?.result?.data) {
  writeFileSync(outPath, Buffer.from(shot.result.data, "base64"));
  step(`wrote ${outPath}`);
} else {
  step("screenshot timed out; the DOM report above still stands");
}

ws.close();
chrome.kill();
