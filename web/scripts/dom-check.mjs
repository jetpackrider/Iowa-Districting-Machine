// Executes the real production bundle in a DOM and reports whether the app
// actually mounts. Catches client-only runtime errors that neither `vite build`
// nor the server-side smoke test can see.
//
//   npm run build && node scripts/dom-check.mjs
import fs from "node:fs";
import path from "node:path";
import { JSDOM, VirtualConsole } from "jsdom";

const DIST = path.resolve(process.cwd(), "dist");
if (!fs.existsSync(path.join(DIST, "index.html"))) {
  console.error("no dist/ — run `npm run build` first");
  process.exit(1);
}

const errors = [];
const virtualConsole = new VirtualConsole();
virtualConsole.on("jsdomError", (e) => errors.push(`jsdomError: ${e.message}`));
virtualConsole.on("error", (...a) => errors.push(`console.error: ${a.join(" ")}`));

const dom = new JSDOM(fs.readFileSync(path.join(DIST, "index.html"), "utf8"), {
  runScripts: "outside-only",
  pretendToBeVisual: true,
  virtualConsole,
  url: "http://localhost:5174/",
});
const { window } = dom;

// Minimal stubs for what App touches on mount.
window.fetch = async (url) => {
  const body =
    String(url).includes("/api/health") ? { ok: true, problems: [] } :
    String(url).includes("/api/runs") ? [] : {};
  return { ok: true, status: 200, json: async () => body };
};
window.EventSource = class {
  constructor() { this.readyState = 0; }
  close() {}
};
window.matchMedia ||= () => ({ matches: false, addEventListener() {}, removeEventListener() {} });

const bundle = fs
  .readdirSync(path.join(DIST, "assets"))
  .find((f) => f.endsWith(".js"));

try {
  window.eval(fs.readFileSync(path.join(DIST, "assets", bundle), "utf8"));
} catch (e) {
  errors.push(`bundle threw: ${e.stack?.split("\n").slice(0, 4).join("\n")}`);
}

await new Promise((r) => setTimeout(r, 400));

const root = window.document.getElementById("root");
const html = root ? root.innerHTML : "";
const text = root ? root.textContent.replace(/\s+/g, " ").trim() : "";

console.log(`bundle:        assets/${bundle}`);
console.log(`#root markup:  ${html.length} chars`);
console.log(`visible text:  ${text.slice(0, 150)}${text.length > 150 ? "…" : ""}`);

const expected = ["Iowa Districting Machine", "Parameters", "Generate", "History"];
const missing = expected.filter((s) => !text.includes(s));

if (errors.length) {
  console.log("\nerrors:");
  for (const e of errors) console.log(`  ${e}`);
}
if (missing.length) console.log(`\nmissing from render: ${missing.join(", ")}`);

const ok = html.length > 500 && !missing.length && !errors.length;
console.log(ok ? "\nMOUNTED — the page is not blank" : "\nFAILED to mount");
process.exit(ok ? 0 : 1);
