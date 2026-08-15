// Mounts MapCard in a DOM with fetch answering from the real files, so the
// effect chain (load outlines -> load plan -> draw SVG) is exercised end to end.
// Server-side rendering cannot cover this: useEffect never runs there.
//
// Outlines are loaded here and passed down, which is what App does. MapCard
// used to fetch its own; when that moved up, this kept rendering it without
// the prop and every assertion failed on an empty SVG.
import fs from "node:fs";
import path from "node:path";
import { JSDOM, VirtualConsole } from "jsdom";

const ROOT = path.resolve(process.cwd(), "..");
const OUT = path.resolve(process.cwd(), "out");

const runDir = fs
  .readdirSync(OUT, { withFileTypes: true })
  .filter((d) => d.isDirectory())
  .map((d) => path.join(OUT, d.name))
  .find((d) => fs.existsSync(path.join(d, "run.json")) &&
    fs.readdirSync(d).some((f) => f.endsWith(".csv")));

if (!runDir) {
  console.error("no run with a CSV in web/out — generate one first");
  process.exit(1);
}
const record = JSON.parse(fs.readFileSync(path.join(runDir, "run.json"), "utf8"));
const seed = record.seeds.find((s) => s.files?.csv);
const csvName = path.basename(seed.files.csv);

const errors = [];
const virtualConsole = new VirtualConsole();
virtualConsole.on("jsdomError", (e) => errors.push(e.message));
virtualConsole.on("error", (...a) => errors.push(a.join(" ")));

const dom = new JSDOM("<!doctype html><html><body><div id='root'></div></body></html>", {
  pretendToBeVisual: true,
  virtualConsole,
  url: "http://localhost:5175/",
});

global.window = dom.window;
global.document = dom.window.document;
// node 24 exposes globalThis.navigator as a getter, so assignment throws
Object.defineProperty(global, "navigator", {
  value: dom.window.navigator,
  configurable: true,
  writable: true,
});
global.requestAnimationFrame = dom.window.requestAnimationFrame.bind(dom.window);
global.cancelAnimationFrame = dom.window.cancelAnimationFrame.bind(dom.window);
global.IS_REACT_ACT_ENVIRONMENT = true;

global.fetch = async (url) => {
  const u = String(url);
  const file = u.includes("/api/outlines")
    ? path.join(ROOT, "files", "iowa_counties.geojson")
    : u.includes(csvName)
    ? path.join(runDir, csvName)
    : null;
  if (!file || !fs.existsSync(file)) return { ok: false, status: 404 };
  const body = fs.readFileSync(file, "utf8");
  return { ok: true, status: 200, text: async () => body, json: async () => JSON.parse(body) };
};

const { createRoot } = await import("react-dom/client");
const { default: MapCard } = await import("../src/components/MapCard.jsx");
const { loadOutlines } = await import("../src/outlines.js");
const { createElement } = await import("react");
const { act } = await import("react");

const outlines = await loadOutlines("counties");

const root = createRoot(document.getElementById("root"));
await act(async () => {
  root.render(createElement(MapCard, {
    record, seed, countyLabels: true, outlines, countyOutlines: outlines,
  }));
});
await act(async () => {
  await new Promise((r) => setTimeout(r, 300));
});

const html = document.getElementById("root").innerHTML;
const svgs = document.querySelectorAll("svg").length;
const paths = document.querySelectorAll("svg path").length;
const k = seed.metrics.k;
// One hit path per county, one fill per district, and one outline: every
// district-boundary segment is concatenated into a single `d`, so it is one
// path however many districts there are.
const expected = 99 + k + 1;

console.log(`run:      ${path.basename(runDir)} seed ${seed.seed}`);
console.log(`svg:      ${svgs}`);
console.log(`paths:    ${paths} (expected ${expected})`);
console.log(`labels:   ${document.querySelectorAll(".county-labels text").length} counties, ` +
  `${document.querySelectorAll(".district-labels g").length} districts`);

let failed = 0;
if (svgs !== 1) { failed++; console.log(`  FAIL expected exactly one svg, got ${svgs}`); }
if (paths !== expected) { failed++; console.log(`  FAIL path count ${paths} != ${expected}`); }
if (/NaN|undefined/.test(html)) { failed++; console.log("  FAIL markup contains NaN/undefined"); }
if (!html.includes("Polk")) { failed++; console.log("  FAIL missing county labels"); }
if (errors.length) { failed++; console.log("  FAIL console errors:", errors.slice(0, 3)); }

console.log(failed ? `\n${failed} failure(s)` : "\nmap renders from fetched data");
process.exit(failed ? 1 : 0);
