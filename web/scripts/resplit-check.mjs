// Drives the redraw-a-county flow in a real browser: press the button, click a
// county on the map, wait for the redraw, then undo and redo.
//
// The pieces this covers cannot be checked any other way. Whether a county is
// clickable depends on hit-testing an SVG path, and whether undo puts the old
// map back depends on React re-reading a plan file the server swapped under it.
//
// usage: node scripts/resplit-check.mjs <runId> <seed> <county>
import { spawn } from "node:child_process";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const PORT = process.env.IDM_PORT || "5175";
const ORIGIN = `http://localhost:${PORT}`;
const [runId, seedArg, county] = process.argv.slice(2);
if (!runId || !county) {
  console.error("usage: node scripts/resplit-check.mjs <runId> <seed> <county>");
  process.exit(2);
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const profile = mkdtempSync(join(tmpdir(), "idm-resplit-"));
const chrome = spawn(CHROME, [
  "--headless=new", "--remote-debugging-port=9344", "--hide-scrollbars",
  "--disable-gpu", `--user-data-dir=${profile}`, "--window-size=1500,1000",
  "about:blank",
], { stdio: "ignore" });

let target;
for (let i = 0; i < 40 && !target; i++) {
  await sleep(250);
  try {
    const list = await (await fetch("http://127.0.0.1:9344/json/list")).json();
    target = list.find((t) => t.type === "page" && t.webSocketDebuggerUrl);
  } catch {}
}
if (!target) { chrome.kill(); throw new Error("chrome never came up"); }

const ws = new WebSocket(target.webSocketDebuggerUrl);
await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
let id = 0;
const pending = new Map();
ws.onmessage = (ev) => {
  const m = JSON.parse(ev.data);
  if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); }
  else if (m.method === "Runtime.exceptionThrown") {
    console.error("[pageerror]", m.params.exceptionDetails.exception?.description);
  }
};
const send = (method, params = {}) =>
  new Promise((res) => { pending.set(++id, res); ws.send(JSON.stringify({ id, method, params })); });
const evaluate = async (expression) => {
  const { result } = await send("Runtime.evaluate", {
    expression, awaitPromise: true, returnByValue: true,
  });
  if (result?.exceptionDetails) {
    throw new Error(result.exceptionDetails.exception?.description || "eval failed");
  }
  return result?.result?.value;
};
const until = async (expr, what, ms = 180000) => {
  const stop = Date.now() + ms;
  while (!(await evaluate(expr))) {
    if (Date.now() > stop) throw new Error(`timed out waiting for ${what}`);
    await sleep(500);
  }
};

await send("Page.enable");
await send("Runtime.enable");
await send("Page.navigate", { url: ORIGIN });
await until("!!document.querySelector('#root *')", "the app to mount");
await evaluate(`localStorage.setItem("idm-theme","dark")`);
await send("Page.navigate", { url: ORIGIN });
await until("document.querySelectorAll('.history-item').length > 0", "history");

const idx = (await (await fetch(`${ORIGIN}/api/runs`)).json()).findIndex((r) => r.id === runId);
if (idx < 0) { chrome.kill(); throw new Error(`run ${runId} not in history`); }
await evaluate(`document.querySelectorAll(".history-item")[${idx}].click()`);
await until("!!document.querySelector('.map-zoom button')", "the map");
await sleep(1200);

let failed = 0;
const check = (what, got, want) => {
  const ok = got === want;
  if (!ok) failed++;
  console.log(`  ${ok ? "ok  " : "FAIL"} ${what.padEnd(44)} ${String(got).padEnd(12)}${ok ? "" : `want ${want}`}`);
};

const perim = () => evaluate(
  `(document.querySelector(".tiles .tile:nth-child(4) .tile-value")||{}).textContent||""`);

check("the redraw bar is offered", await evaluate(`!!document.querySelector(".resplit-bar")`), true);
check("undo starts disabled",
  await evaluate(`document.querySelectorAll(".resplit-bar .step")[0].disabled`), true);

const before = await perim();
console.log(`  perimeter before: ${before}`);

// Zoom in before picking. Panning captures the pointer, and a captured
// pointer delivers the click to the svg rather than the precinct, so picking
// silently did nothing at any zoom level but the first -- which is the only
// one a test that never zooms would ever see.
await evaluate(`document.querySelectorAll(".map-zoom button")[0].click()`);
await sleep(700);

// Enter pick mode, then click a unit belonging to the county.
await evaluate(`document.querySelector(".resplit-bar button").click()`);
await sleep(400);
check("pick mode arms the map",
  await evaluate(`!!document.querySelector(".precinct-hits.is-picking")`), true);
check("the county is marked pickable", await evaluate(`
  !!document.querySelector(".precinct-hits .is-pickable")`), true);

// A synthetic event dispatched onto the element bypasses hit-testing, which
// is exactly the thing that was broken, so this drives the real mouse.
const spot = await evaluate(`(() => {
  let best = null, area = 0;
  for (const el of document.querySelectorAll(".precinct-hits path")) {
    if (!el.classList.contains("is-pickable")) continue;
    const r = el.getBoundingClientRect();
    if (r.width * r.height > area) { area = r.width * r.height; best = el; }
  }
  if (!best) return null;
  const r = best.getBoundingClientRect();
  return JSON.stringify({ x: Math.round(r.x + r.width / 2),
                          y: Math.round(r.y + r.height / 2),
                          name: best.dataset.name });
})()`);
if (!spot) { chrome.kill(); throw new Error("no pickable county on the map"); }
const { x, y, name: clicked } = JSON.parse(spot);
await send("Input.dispatchMouseEvent", { type: "mouseMoved", x, y, buttons: 0 });
await sleep(150);
await send("Input.dispatchMouseEvent", { type: "mousePressed", x, y, button: "left", clickCount: 1, buttons: 1 });
await send("Input.dispatchMouseEvent", { type: "mouseReleased", x, y, button: "left", clickCount: 1, buttons: 0 });
await sleep(600);
check("a real click while zoomed starts a redraw", await evaluate(
  `!!document.querySelector(".resplit-bar .resplit-note")?.textContent?.includes("Redrawing")`), true);
console.log(`  clicked: ${clicked}`);

await until(`!document.querySelector(".resplit-bar .resplit-note")?.textContent?.includes("Redrawing")`,
  "the redraw to finish");
await sleep(1200);

const after = await perim();
console.log(`  perimeter after:  ${after}`);
check("the map changed", after !== before, true);
check("undo is now available",
  await evaluate(`document.querySelectorAll(".resplit-bar .step")[0].disabled`), false);

await evaluate(`document.querySelectorAll(".resplit-bar .step")[0].click()`);
await sleep(1500);
check("undo restores the original", await perim(), before);
check("redo is available",
  await evaluate(`document.querySelectorAll(".resplit-bar .step")[1].disabled`), false);

await evaluate(`document.querySelectorAll(".resplit-bar .step")[1].click()`);
await sleep(1500);
check("redo brings it back", await perim(), after);

// A picture of the armed state, which is the part a description does badly.
if (process.argv.includes("--shot")) {
  await evaluate(`document.querySelector(".resplit-bar button").click()`);
  await sleep(500);
  await send("Page.startScreencast", { format: "png", everyNthFrame: 1 });
  await sleep(1200);
  const shot = await Promise.race([
    send("Page.captureScreenshot", { format: "png", captureBeyondViewport: true }),
    sleep(15000).then(() => null),
  ]);
  await send("Page.stopScreencast");
  if (shot?.result?.data) {
    const { writeFileSync } = await import("node:fs");
    writeFileSync("/tmp/resplit_ui.png", Buffer.from(shot.result.data, "base64"));
    console.log("  wrote /tmp/resplit_ui.png");
  }
}

console.log(failed ? `\n${failed} failure(s)` : "\nredraw, undo and redo all work in the browser");
ws.close();
chrome.kill();
process.exit(failed ? 1 : 0);
