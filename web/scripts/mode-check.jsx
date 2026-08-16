// Clicks the three mode buttons in a real DOM and checks what they leave in
// params. The rendering checks cannot see this: every mode renders fine, and
// the bug was that picking State House and then State Senate ran on 175,199
// census blocks while the panel and the history entries both said precincts.
// A mode has to fully determine the job, not inherit half of the last one.
import { JSDOM, VirtualConsole } from "jsdom";

const virtualConsole = new VirtualConsole();
const dom = new JSDOM("<!doctype html><html><body><div id='root'></div></body></html>", {
  pretendToBeVisual: true,
  virtualConsole,
});

global.window = dom.window;
global.document = dom.window.document;
Object.defineProperty(global, "navigator", {
  value: dom.window.navigator, configurable: true, writable: true,
});
global.requestAnimationFrame = dom.window.requestAnimationFrame.bind(dom.window);
global.cancelAnimationFrame = dom.window.cancelAnimationFrame.bind(dom.window);
global.IS_REACT_ACT_ENVIRONMENT = true;

const { createRoot } = await import("react-dom/client");
const { createElement, useState, act } = await import("react");
const { default: ParamsPanel } = await import("../src/components/ParamsPanel.jsx");

// The panel is controlled, so the check owns the state the app normally owns.
let current = null;
function Harness() {
  const [params, setParams] = useState({
    k: 4, maxDeviation: 100, deviationMode: "range", timeLimit: 300,
    bandRadius: 1, seed: 1, seedCount: 3, countyLabels: true, concurrency: 4,
    ratchet: true, shapePower: 3, proveEachRung: false, queen: false,
    patience: 5, diminishingReturns: false, blocks: false,
    precision: "precincts", nested: true, keepCitiesWhole: false,
    buildUpward: false, experimental: false,
  });
  current = params;
  return createElement(ParamsPanel, {
    params, setParams, onRun: () => {}, onCancel: () => {}, running: false,
  });
}

const root = createRoot(document.getElementById("root"));
await act(async () => { root.render(createElement(Harness)); });

const clickMode = async (label) => {
  const button = [...document.querySelectorAll("button.mode")]
    .find((b) => b.textContent.includes(label));
  if (!button) throw new Error(`no mode button labelled ${label}`);
  await act(async () => {
    button.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
  });
};

const selectPrecision = async (value) => {
  const select = document.querySelector("select");
  if (!select) throw new Error("the precision dropdown is not rendered");
  await act(async () => {
    select.value = value;
    select.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
  });
};

let failed = 0;
const check = (what, got, want) => {
  const ok = got === want;
  if (!ok) failed++;
  console.log(`  ${ok ? "ok  " : "FAIL"} ${what.padEnd(46)} ${String(got).padEnd(10)}${ok ? "" : `want ${want}`}`);
};

await clickMode("State House");
check("State House -> k", current.k, 100);
check("State House -> precision", current.precision, "blocks");
check("State House -> time budget", current.timeLimit, 900);

// The reported bug: this used to leave precision on blocks.
await clickMode("State Senate");
check("State Senate -> k", current.k, 50);
check("State Senate -> precision", current.precision, "precincts");
check("State Senate -> time budget", current.timeLimit, 300);

await clickMode("Congress");
check("Congress -> k", current.k, 4);
check("Congress -> precision", current.precision, "precincts");

// A mode sets a starting value; the dropdown still overrides it, and moving to
// blocks by hand has to carry the bigger budget with it.
await clickMode("State Senate");
await selectPrecision("blocks");
check("Senate then blocks by hand -> precision", current.precision, "blocks");
check("Senate then blocks by hand -> budget", current.timeLimit, 900);
await selectPrecision("precincts");
check("and back to precincts -> precision", current.precision, "precincts");

// Above six districts the tolerance follows the statute, not the 100-person
// congressional habit, and the 100 preset is not offered there.
const typeK = async (k) => {
  const box = document.querySelector("input[type=number]");
  await act(async () => {
    const setter = Object.getOwnPropertyDescriptor(
      window.HTMLInputElement.prototype, "value").set;
    setter.call(box, String(k));
    box.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
};
await typeK(15);
check("k=15 -> statutory tolerance", current.maxDeviation, 2126);
check("k=15 hides the 100 preset", [...document.querySelectorAll(".presets button")]
  .some((b) => b.textContent.includes("100")), false);
await typeK(4);
check("k=4 still offers Tight (100)", [...document.querySelectorAll(".presets button")]
  .some((b) => b.textContent.includes("Tight")), true);

// Nesting is not a checkbox any more: art. III §35 requires it, and it is
// what makes k=100 solvable at all. Nothing in the panel may offer it.
const nestingBoxes = [...document.querySelectorAll("input[type=checkbox]")]
  .filter((b) => (b.closest("label")?.textContent || "").toLowerCase().includes("nest"));
check("no nesting checkbox is offered", nestingBoxes.length, 0);

// And the server has to force it regardless of what params carry.
const { normalizeParams } = await import("../server/runner.js");
if (typeof normalizeParams === "function") {
  const forced = normalizeParams({ k: 100, precision: "blocks", nested: false });
  check("server forces nesting at k=100", forced.nested, true);
  const odd = normalizeParams({ k: 15, precision: "blocks", nested: true });
  check("server cannot nest an odd k", odd.nested, false);
} else {
  console.log("  note server param normaliser is not exported; skipped");
}

console.log(failed ? `\n${failed} failure(s)` : "\nmodes fully determine the job");
process.exit(failed ? 1 : 0);
