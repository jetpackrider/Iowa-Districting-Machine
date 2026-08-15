export const IOWA_TOTAL = 3_190_369;
export const LARGEST_COUNTY = { name: "Polk", pop: 492_401 };

export const int = (n) =>
  n === null || n === undefined || Number.isNaN(n) ? "—" : Math.round(n).toLocaleString();

export const dec = (n, places = 3) =>
  n === null || n === undefined || Number.isNaN(n) ? "—" : n.toFixed(places);

export const signed = (n, places = 2) =>
  n === null || n === undefined || Number.isNaN(n)
    ? "—"
    : `${n >= 0 ? "+" : "−"}${Math.abs(n).toLocaleString(undefined, {
        minimumFractionDigits: places,
        maximumFractionDigits: places,
      })}`;

export function duration(ms) {
  if (!ms && ms !== 0) return "—";
  const s = ms / 1000;
  if (s < 60) return `${s.toFixed(1)}s`;
  return `${Math.floor(s / 60)}m ${Math.round(s % 60)}s`;
}

export function ago(iso) {
  const then = new Date(iso).getTime();
  const secs = Math.max(0, (Date.now() - then) / 1000);
  if (secs < 60) return "just now";
  if (secs < 3600) return `${Math.floor(secs / 60)}m ago`;
  if (secs < 86400) return `${Math.floor(secs / 3600)}h ago`;
  return `${Math.floor(secs / 86400)}d ago`;
}

// Whole counties top out at six districts: at k=7 Polk alone exceeds one
// district's ideal population, so no legal whole-county map exists at any
// tolerance. Above that the map is drawn from precincts. Mirrors the same
// threshold in runner.js and the solver's preflight.
// Block precision costs minutes whatever k is: the expense is the 175,199-unit
// graph, not the district count. Only the three mode buttons carried a budget,
// so typing a count they do not cover -- k=15, say -- kept the 300 seconds a
// congressional map needs, and the run reported "no legal map" when it had
// only run out of time. This is the State House budget, which already holds
// for k=100 on blocks with seeds running concurrently.
export const BLOCK_FLOOR = 900;
export const budgetFor = (precision, current) =>
  precision === "blocks" ? Math.max(Number(current) || 0, BLOCK_FLOOR) : current;

export const COUNTY_LIMIT = 6;
export const unitForK = (k) => (k > COUNTY_LIMIT ? "precincts" : "counties");

// Which outline file a run is drawn with. Block plans have no drawable
// geometry of their own — 175,199 shapes — so they are shown rolled up to
// the precincts they sit in.
export const outlineUnitFor = (unit) =>
  unit === "precincts" || unit === "blocks" ? "precincts" : "counties";

// Mirrors preflight() in iowa_redistrict.py: with whole counties, the largest
// county alone can overflow a district, and no search can fix that.
export function preflight(k, maxDeviation, deviationMode, unit = "counties") {
  if (k < 1 || k > 100) return { ok: false, message: "k must be between 1 and 100." };
  const ideal = IOWA_TOTAL / k;
  const slack = deviationMode === "range" ? (maxDeviation * (k - 1)) / k : maxDeviation;
  const ceiling = ideal + slack;
  // The overflow only binds when counties are atomic. Legislative maps are
  // drawn from precincts, where Polk is split like anywhere else — so the
  // check that correctly rules out a 7-district county map would wrongly
  // rule out every legislative map.
  if (unit !== "precincts" && LARGEST_COUNTY.pop > ceiling) {
    const need = Math.ceil(((LARGEST_COUNTY.pop - ideal) * k) / Math.max(k - 1, 1));
    return {
      ok: false,
      message:
        `Provably impossible: ${LARGEST_COUNTY.name} County has ` +
        `${LARGEST_COUNTY.pop.toLocaleString()} people, above the ` +
        `${Math.round(ceiling).toLocaleString()} ceiling for one district at k=${k}. ` +
        `Counties cannot be split. Lower k, or raise max deviation to at least ` +
        `${need.toLocaleString()}.`,
    };
  }
  return { ok: true, ideal };
}
