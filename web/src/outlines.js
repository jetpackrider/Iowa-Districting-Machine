// Outlines are static, so fetch each set once per page load and share the
// promise between every component that wants it. Congressional maps are drawn
// on 99 counties and legislative maps on 2,536 precincts, so the cache is per
// unit rather than global.
const pending = new Map();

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
      .then((blob) => ({
        // The two files name their feature list after their own unit. Give
        // callers one shape so nothing downstream has to branch on it.
        ...blob,
        unit,
        shapes: blob.counties || blob.precincts || [],
      }))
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
