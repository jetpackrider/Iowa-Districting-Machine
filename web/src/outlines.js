// Outlines are static, so fetch each set once per page load and share the
// promise between every component that wants it. Congressional maps are drawn
// on 99 counties and legislative maps on 2,536 precincts, so the cache is per
// unit rather than global.
const pending = new Map();

/**
 * The two outline files name their feature list after their own unit, so give
 * callers one shape and let nothing downstream branch on it.
 *
 * Exported because the render checks in scripts/ read the geojson off disk
 * rather than over fetch. They used to normalise it themselves, drifted, and
 * spent a while handing MapView a blob with no `shapes` at all — every map
 * assertion failed for that reason and not for anything about the map.
 */
export const normalizeOutlines = (blob, unit = "counties") => ({
  ...blob,
  unit,
  shapes: blob.counties || blob.precincts || blob.shapes || [],
});

export function loadOutlines(unit = "counties") {
  if (!pending.has(unit)) {
    const qs = unit === "precincts" ? "?unit=precincts" : "";
    const p = fetch(`/api/outlines${qs}`)
      .then(async (r) => {
        if (!r.ok) {
          const body = await r.json().catch(() => ({}));
          throw new Error(body.error || `could not load ${unit} outlines`);
        }
        return r.json();
      })
      .then((blob) => normalizeOutlines(blob, unit))
      .catch((err) => {
        pending.delete(unit); // let a later mount retry
        throw err;
      });
    pending.set(unit, p);
  }
  return pending.get(unit);
}

/** `name,district,population` to { name: districtNumber }. */
export function parseAssignment(csv) {
  const out = {};
  const lines = csv.trim().split(/\r?\n/);
  for (const line of lines.slice(1)) {
    const [name, district] = line.split(",");
    if (name && district) out[name] = Number(district);
  }
  return out;
}

export function loadAssignment(url) {
  return fetch(url)
    .then((r) => {
      if (!r.ok) throw new Error("could not load the plan");
      return r.text();
    })
    .then(parseAssignment);
}


// Block outlines for one county, kept once fetched. Panning changes which
// counties are in view constantly, and without this every nudge re-fetched
// counties already in hand -- the transfer is the entire cost of this layer,
// so paying it twice is the whole problem.
const blockCache = new Map();

export function loadCountyBlocks(county) {
  if (!blockCache.has(county)) {
    blockCache.set(county, fetch(`/api/blocks/${encodeURIComponent(county)}/outlines`)
      .then((r) => (r.ok ? r.json() : null))
      .catch(() => null));
  }
  return blockCache.get(county);
}

// Assignments belong to a plan, so they are keyed by run, seed and county.
const planCache = new Map();

export function loadCountyBlockPlan(runId, seed, county) {
  const key = `${runId}|${seed}|${county}`;
  if (!planCache.has(key)) {
    planCache.set(key, fetch(`/api/runs/${runId}/blocks/${encodeURIComponent(county)}?seed=${seed}`)
      .then((r) => (r.ok ? r.json() : null))
      .catch(() => null));
  }
  return planCache.get(key);
}
