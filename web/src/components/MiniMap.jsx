import { useMemo } from "react";

const PALETTE = [
  "#4E79A7", "#F28E2B", "#59A14F", "#E15759", "#B07AA1", "#76B7B2",
  "#EDC948", "#FF9DA7", "#9C755F", "#86BCB6", "#D37295", "#A0CBE8",
];
const A = 0.88;
function blend(hex) {
  const n = parseInt(hex.slice(1), 16);
  const c = (v) => Math.round(v * A + 255 * (1 - A));
  return `rgb(${c((n >> 16) & 255)},${c((n >> 8) & 255)},${c(n & 255)})`;
}

// Renders a tiny inline SVG of Iowa's counties colored by district.
// No external file fetch — just the outlines (already loaded by the app)
// and the assignment array (included in the API response).
export default function MiniMap({ outlines, assignment }) {
  const paths = useMemo(() => {
    if (!outlines || !assignment) return null;
    // The assignment is positional, so it only means anything against the
    // outline set it was drawn on. A legislative run rendered against county
    // outlines would silently colour the first 99 precincts and drop the
    // rest, which reads as a plausible map and is not one.
    if (assignment.length !== outlines.shapes.length) return null;
    const [minx, miny, maxx, maxy] = outlines.bounds;
    const W = 48, H = 34, PAD = 2;
    const s = Math.min((W - PAD * 2) / (maxx - minx), (H - PAD * 2) / (maxy - miny));
    const ox = PAD + ((W - PAD * 2) - (maxx - minx) * s) / 2;
    const oy = PAD + ((H - PAD * 2) - (maxy - miny) * s) / 2;
    const px = (x) => ox + (x - minx) * s;
    const py = (y) => oy + (maxy - y) * s;
    return outlines.shapes.map((c, i) => ({
      d: c.rings.map((r) =>
        "M" + r.map(([x, y]) => `${px(x).toFixed(1)},${py(y).toFixed(1)}`).join("L") + "Z"
      ).join(""),
      fill: assignment[i] ? blend(PALETTE[(assignment[i] - 1) % PALETTE.length]) : "#d0cdc6",
    }));
  }, [outlines, assignment]);

  if (!paths) return null;

  // At 48x34 a stroke on every precinct is mud, so the fills carry it alone.
  const stroke = paths.length > 200 ? "none" : "var(--line)";
  return (
    <svg width="48" height="34" viewBox="0 0 48 34" style={{ display: "block" }}>
      {paths.map((p, i) => (
        <path key={i} d={p.d} fill={p.fill} stroke={stroke} strokeWidth="0.2" />
      ))}
    </svg>
  );
}
