// Generates a small SVG thumbnail from the county outlines + assignment.
// No Python, no matplotlib — just string templating. Works on every platform.

import fs from "node:fs";

// Must match districtColor() in src/palette.js: PALETTE at 0.88 alpha over white.
const PALETTE = [
  "#4E79A7", "#F28E2B", "#59A14F", "#E15759", "#B07AA1", "#76B7B2",
  "#EDC948", "#FF9DA7", "#9C755F", "#86BCB6", "#D37295", "#A0CBE8",
  "#8CD17D", "#F1CE63", "#BAB0AC",
];
const ALPHA = 0.88;
function blend(hex) {
  const n = parseInt(hex.slice(1), 16);
  const c = (v) => Math.round(v * ALPHA + 255 * (1 - ALPHA));
  return `rgb(${c((n >> 16) & 255)},${c((n >> 8) & 255)},${c(n & 255)})`;
}

const W = 200, H = 140, PAD = 4;

let _outlines = null;
function loadOutlines(dataDir) {
  if (_outlines) return _outlines;
  const file = `${dataDir}/iowa_counties.geojson`;
  _outlines = JSON.parse(fs.readFileSync(file, "utf8"));
  return _outlines;
}

/**
 * @param dataDir  path to files/
 * @param assignment  { countyName: districtNumber(1-based) }
 * @param outputPath  where to write the .svg
 */
export function generateThumbnail(dataDir, assignment, outputPath) {
  const outlines = loadOutlines(dataDir);
  const [minx, miny, maxx, maxy] = outlines.bounds;
  const sx = (W - PAD * 2) / (maxx - minx);
  const sy = (H - PAD * 2) / (maxy - miny);
  const s = Math.min(sx, sy);
  const ox = PAD + ((W - PAD * 2) - (maxx - minx) * s) / 2;
  const oy = PAD + ((H - PAD * 2) - (maxy - miny) * s) / 2;
  const px = (x) => ox + (x - minx) * s;
  const py = (y) => oy + (maxy - y) * s;

  const paths = outlines.counties.map((c) => {
    const d = c.rings
      .map((r) => "M" + r.map(([x, y]) => `${px(x).toFixed(1)},${py(y).toFixed(1)}`).join("L") + "Z")
      .join("");
    const district = assignment[c.name];
    const fill = district ? blend(PALETTE[(district - 1) % PALETTE.length]) : "#d0cdc6";
    return `<path d="${d}" fill="${fill}" stroke="#3a3833" stroke-width="0.3"/>`;
  }).join("");

  // No background rect — let the container CSS provide the background so the
  // map is visible in both light and dark mode.
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}">${paths}</svg>`;

  fs.writeFileSync(outputPath, svg);
}
