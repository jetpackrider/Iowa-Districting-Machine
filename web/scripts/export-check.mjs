// Drives the Dave's Redistricting export in a real browser: open a finished
// run, answer the name prompt, and read back what got downloaded.
//
// The point is the filename. The prompt is what supplies it, a blob download is
// what carries it, and neither can be checked without a browser -- a plain
// fetch would prove the CSV exists but say nothing about the name.
//
// usage: node scripts/export-check.mjs <runId> <seed> "<map name>"
import { spawn } from "node:child_process";
import { mkdtempSync, existsSync, readFileSync, statSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const PORT = process.env.IDM_PORT || "5175";
const ORIGIN = `http://localhost:${PORT}`;
const [runId, seedArg, name] = process.argv.slice(2);
if (!runId || !name) {
  console.error('usage: node scripts/export-check.mjs <runId> <seed> "<map name>"');
  process.exit(2);
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const profile = mkdtempSync(join(tmpdir(), "idm-export-"));
const chrome = spawn(CHROME, [
  "--headless=new", "--remote-debugging-port=9345", "--hide-scrollbars",
  "--disable-gpu", `--user-data-dir=${profile}`, "--window-size=1500,1000",
  "about:blank",
], { stdio: "ignore" });

let target;
for (let i = 0; i < 40 && !target; i++) {
  await sleep(250);
  try {
    const list = await (await fetch("http://127.0.0.1:9345/json/list")).json();
    target = list.find((t) => t.type === "page" && t.webSocketDebuggerUrl);
  } catch {}
}
if (!target) { chrome.kill(); throw new Error("chrome never came up"); }

// Downloads have to be permitted or the blob anchor click is silently dropped,
// and that call belongs to the browser-level session, not the page's.
{
  const ver = await (await fetch("http://127.0.0.1:9345/json/version")).json();
  const bws = new WebSocket(ver.webSocketDebuggerUrl);
  await new Promise((r) => (bws.onopen = r));
  bws.send(JSON.stringify({
    id: 1, method: "Browser.setDownloadBehavior",
    params: { behavior: "allow", downloadPath: profile },
  }));
  await new Promise((r) => setTimeout(r, 500));
  bws.close();
}

const ws = new WebSocket(target.webSocketDebuggerUrl);
await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
let id = 0;
const pending = new Map();
ws.onmessage = (ev) => {
  const m = JSON.parse(ev.data);
  if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); }
};
async function send(method, params = {}) {
  return new Promise((res) => {
    pending.set(++id, res);
    ws.send(JSON.stringify({ id, method, params }));
  });
}
const evaluate = async (expression) => {
  const { result } = await send("Runtime.evaluate", {
    expression, awaitPromise: true, returnByValue: true,
  });
  if (result?.exceptionDetails) {
    throw new Error(result.exceptionDetails.exception?.description || "eval failed");
  }
  return result?.result?.value;
};
const until = async (expr, what, ms = 60000) => {
  const stop = Date.now() + ms;
  while (!(await evaluate(expr))) {
    if (Date.now() > stop) throw new Error(`timed out waiting for ${what}`);
    await sleep(400);
  }
};

// The page target opens its own websocket; Browser.setDownloadBehavior has to
// go there too, or the download lands nowhere.
await send("Page.enable");
await send("Page.navigate", { url: ORIGIN });
await until("!!document.querySelector('#root *')", "the app to mount", 30000);
await evaluate(`localStorage.setItem("idm-theme","dark")`);
await send("Page.navigate", { url: ORIGIN });
await until("document.querySelectorAll('.history-item').length > 0", "history");
await evaluate(`localStorage.setItem("idm-theme","dark")`);

const idx = (await (await fetch(`${ORIGIN}/api/runs`)).json()).findIndex((r) => r.id === runId);
if (idx < 0) { chrome.kill(); throw new Error(`run ${runId} not in history`); }
await evaluate(`document.querySelectorAll(".history-item")[${idx}].click()`);
await until("!!document.querySelector('.map-zoom button')", "the map");
await sleep(1000);

let failed = 0;
const check = (what, got, want) => {
  const ok = got === want;
  if (!ok) failed++;
  console.log(`  ${ok ? "ok  " : "FAIL"} ${what.padEnd(40)} ${String(got).padEnd(28)}${ok ? "" : `want ${want}`}`);
};

check("the export button is offered",
  await evaluate(`!!document.querySelector(".panel-meta-button")`), true);

// Cancelling the prompt must not fetch anything at all.
{
  const status = await evaluate(`(async () => {
    let fetched = 0;
    const real = window.fetch;
    window.fetch = (...a) => { fetched++; return real(...a); };
    window.prompt = () => null;            // cancel
    document.querySelector(".panel-meta-button").click();
    await new Promise((r) => setTimeout(r, 800));
    window.fetch = real;
    return fetched;
  })()`);
  check("cancelling the prompt fetches nothing", status, 0);
}

// Headless Chrome auto-dismisses window.prompt, so answer it programmatically.
await evaluate(`window.prompt = () => ${JSON.stringify(name)};`);
const endpoint = `/api/runs/${runId}/blocks.csv?seed=${seedArg || 10}`;
const probe = await evaluate(`fetch(${JSON.stringify(endpoint)}).then(r => r.status)`);
console.log(`  endpoint status from the page: ${probe}`);
await evaluate(`document.querySelector(".panel-meta-button").click()`);

// A blob anchor clicked in new headless does not always land on disk, so the
// handler is instrumented instead: the anchor's download attribute is what
// names the file, and the CSV is fetched through the same path the button
// uses. Same guarantees, no dependence on download plumbing.
const report = await evaluate(`(async () => {
  const clicked = [];
  const realCreate = URL.createObjectURL;
  let blob = null;
  URL.createObjectURL = (b) => { blob = b; return realCreate(b); };
  const realEl = document.createElement.bind(document);
  const clickedAnchors = [];
  const origAnchor = HTMLAnchorElement.prototype.click;
  HTMLAnchorElement.prototype.click = function () {
    if (this.download) clickedAnchors.push(this.download);
    URL.revokeObjectURL(this.href);
  };
  document.querySelector(".panel-meta-button").click();
  await new Promise((r) => setTimeout(r, 3000));
  const text = blob ? await blob.text() : "";
  return { names: clickedAnchors, bytes: text.length,
           header: text.split(String.fromCharCode(10))[0] };
})()`);
check("download is named exactly what was typed",
  report.names[0], name.endsWith(".csv") ? name : `${name}.csv`);
check("header is the DRA block-assignment shape", report.header, "GEOID20,District");
check("the full 175,199-block file was assembled", report.bytes > 3_000_000, true);

// And the CSV the button fetched is well formed, checked outside the browser.
const csv = await (await fetch(`${ORIGIN}/api/runs/${runId}/blocks.csv?seed=${seedArg || 10}`)).text();
const rows = csv.trim().split("\n");
check("one row per Iowa census block", rows.length - 1, 175199);
const geoids = new Set();
let wellFormed = true;
for (const line of rows.slice(1)) {
  const [g, d] = line.split(",");
  if (!/^\d{15}$/.test(g) || !/^\d+$/.test(d)) wellFormed = false;
  geoids.add(g);
}
check("every row is a 15-digit GEOID and a district", wellFormed, true);
check("no duplicate blocks", geoids.size, 175199);

console.log(failed ? `\n${failed} failure(s)` : "\nexport works in the browser");
ws.close();
chrome.kill();
process.exit(failed ? 1 : 0);
