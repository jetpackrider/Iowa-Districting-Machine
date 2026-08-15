// Render smoke test: mounts every presentational component against a real
// run record from web/out/ and fails loudly if any of them throws.
//
//   node scripts/smoke.mjs        (see package.json "smoke")
import fs from "node:fs";
import path from "node:path";
import { renderToStaticMarkup } from "react-dom/server";
import ParamsPanel from "../src/components/ParamsPanel.jsx";
import SeedStrip from "../src/components/SeedStrip.jsx";
import MapCard from "../src/components/MapCard.jsx";
import Metrics from "../src/components/Metrics.jsx";
import RatchetPanel from "../src/components/RatchetPanel.jsx";
import LogPane from "../src/components/LogPane.jsx";
import HistorySidebar from "../src/components/HistorySidebar.jsx";
import MapView from "../src/components/MapView.jsx";
import { parseAssignment, normalizeOutlines } from "../src/outlines.js";
import { summarize } from "../server/runner.js";

// Run from web/ — the bundled copy lives elsewhere, so anchor on cwd.
const OUT = path.resolve(process.cwd(), "out");

const runs = fs
  .readdirSync(OUT, { withFileTypes: true })
  .filter((d) => d.isDirectory())
  .map((d) => path.join(OUT, d.name, "run.json"))
  .filter((f) => fs.existsSync(f))
  .map((f) => JSON.parse(fs.readFileSync(f, "utf8")));

if (!runs.length) {
  console.error("no runs in web/out — generate one first");
  process.exit(1);
}

const record = runs.find((r) => r.bestSeed !== null) ?? runs[0];
const best = record.seeds.find((s) => s.seed === record.bestSeed) ?? record.seeds[0];
const log = JSON.parse(
  fs.readFileSync(path.join(OUT, record.id, "log.json"), "utf8")
);
// A seed from a ratchet run, if any exists, so the ladder renders with real data.
const ratchetSeed = runs
  .flatMap((r) => r.seeds ?? [])
  .find((s) => s.metrics?.ratchet);

// Real outlines and a real plan, so the SVG map is exercised for real.
const outlines = normalizeOutlines(
  JSON.parse(fs.readFileSync(
    path.resolve(process.cwd(), "..", "files", "iowa_counties.geojson"), "utf8")),
  "counties"
);
const assignment = parseAssignment(
  fs.readFileSync(path.join(OUT, record.id, path.basename(best.files.csv)), "utf8")
);

const cases = [
  ["ParamsPanel", <ParamsPanel
    params={{ k: 4, maxDeviation: 100, deviationMode: "range", timeLimit: 120,
              bandRadius: 1, seed: 1, seedCount: 3, countyLabels: true, concurrency: 4 }}
    setParams={() => {}} onRun={() => {}} onCancel={() => {}} running={false} />],
  ["ParamsPanel k=7 (impossible)", <ParamsPanel
    params={{ k: 7, maxDeviation: 100, deviationMode: "range", timeLimit: 120,
              bandRadius: 1, seed: 1, seedCount: 1, countyLabels: true, concurrency: 4 }}
    setParams={() => {}} onRun={() => {}} onCancel={() => {}} running />],
  ["SeedStrip", <SeedStrip record={record} selectedSeed={best.seed} onSelect={() => {}} />],
  ["MapCard", <MapCard record={record} seed={best} />],
  ["MapCard (empty)", <MapCard record={null} seed={null} />],
  ["Metrics", <Metrics seed={best} />],
  ["Metrics (no seed)", <Metrics seed={null} />],
  ["RatchetPanel", <RatchetPanel seed={ratchetSeed ?? best} />],
  ["RatchetPanel (no ratchet)", <RatchetPanel seed={best} />],
  ["ParamsPanel (ratchet on)", <ParamsPanel
    params={{ k: 4, maxDeviation: 100, deviationMode: "range", timeLimit: 360,
              bandRadius: 1, seed: 1, seedCount: 2, countyLabels: true, concurrency: 4,
              ratchet: true, shapePower: 3, proveEachRung: true }}
    setParams={() => {}} onRun={() => {}} onCancel={() => {}} running={false} />],
  ["MapView", <MapView outlines={outlines} assignment={assignment}
                       pops={best.metrics?.pops ?? []} countyLabels />],
  ["MapView (no labels)", <MapView outlines={outlines} assignment={assignment}
                                   pops={best.metrics?.pops ?? []} countyLabels={false} />],
  ["LogPane", <LogPane log={log} running={false} />],
  ["HistorySidebar", <HistorySidebar runs={runs.map(summarize)} currentId={record.id}
    onOpen={() => {}} onDelete={() => {}} />],
];

let failed = 0;
for (const [name, element] of cases) {
  try {
    const html = renderToStaticMarkup(element);
    console.log(`  ok   ${name.padEnd(28)} ${String(html.length).padStart(6)} chars`);
  } catch (err) {
    failed++;
    console.log(`  FAIL ${name}: ${err.message}`);
  }
}

// Spot-check that the numbers actually reached the markup.
const metricsHtml = renderToStaticMarkup(<Metrics seed={best} />);
for (const needle of [best.derived.range.toLocaleString(), "Polsby-Popper", "District 1"]) {
  if (!metricsHtml.includes(needle)) {
    failed++;
    console.log(`  FAIL Metrics markup missing ${JSON.stringify(needle)}`);
  }
}

// The SVG map is geometry, so check the geometry rather than the string length.
const mapHtml = renderToStaticMarkup(
  <MapView outlines={outlines} assignment={assignment} pops={best.metrics.pops} countyLabels />
);
const paths = (mapHtml.match(/<path/g) || []).length;
const k = best.metrics.k;
// One hit path per unit, one fill per district, and one district outline:
// every boundary segment is concatenated into a single `d`, so it stays one
// path however many districts there are.
const expected = outlines.shapes.length + k + 1;
if (paths !== expected) {
  failed++;
  console.log(`  FAIL MapView drew ${paths} paths, expected ${expected}`);
} else {
  console.log(`  ok   MapView geometry            ${paths} paths ` +
    `(${outlines.shapes.length} counties + ${k} districts + 1 outline)`);
}
if (/NaN|undefined/.test(mapHtml)) {
  failed++;
  console.log("  FAIL MapView markup contains NaN or undefined coordinates");
}
for (const county of ["Polk", "Lee", "Allamakee", "Lyon"]) {
  if (!mapHtml.includes(`>${county}<`)) {
    failed++;
    console.log(`  FAIL MapView missing county label ${county}`);
  }
}

console.log(failed ? `\n${failed} failure(s)` : `\nall ${cases.length} components rendered`);
process.exit(failed ? 1 : 0);
