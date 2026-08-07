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

// Mirrors preflight() in iowa_redistrict.py: with whole counties, the largest
// county alone can overflow a district, and no search can fix that.
export function preflight(k, maxDeviation, deviationMode) {
  if (k < 1 || k > 99) return { ok: false, message: "k must be between 1 and 99." };
  const ideal = IOWA_TOTAL / k;
  const slack = deviationMode === "range" ? (maxDeviation * (k - 1)) / k : maxDeviation;
  const ceiling = ideal + slack;
  if (LARGEST_COUNTY.pop > ceiling) {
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
