// County outlines are static, so fetch them once per page load and share the
// promise between every component that wants them.
let pending = null;

export function loadOutlines() {
  if (!pending) {
    pending = fetch("/api/outlines")
      .then((r) => {
        if (!r.ok) throw new Error("could not load county outlines");
        return r.json();
      })
      .catch((err) => {
        pending = null; // let a later mount retry
        throw err;
      });
  }
  return pending;
}

/** `county,district,population` to { County: districtNumber }. */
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
