import { useEffect, useMemo, useRef, useState } from "react";
import { districtColor } from "../palette.js";
import { int } from "../format.js";

// Outlines are EPSG:5070 metres, so the only transform needed is a flip and a
// scale — no projection library in the browser.
const W = 1000;
const PAD = 8;

// Area-weighted centroid of a polygon ring, so county labels sit where the
// land actually is rather than at the average of the vertices (which drifts
// toward whichever edge has the most points — usually a river boundary).
function ringCentroid(ring) {
  let a = 0, cx = 0, cy = 0;
  for (let i = 0, n = ring.length - 1; i < n; i++) {
    const [x0, y0] = ring[i], [x1, y1] = ring[i + 1];
    const cross = x0 * y1 - x1 * y0;
    a += cross;
    cx += (x0 + x1) * cross;
    cy += (y0 + y1) * cross;
  }
  a *= 0.5;
  if (Math.abs(a) < 1e-6) {
    // Degenerate: fall back to vertex average
    const n = ring.length;
    return [ring.reduce((s, p) => s + p[0], 0) / n, ring.reduce((s, p) => s + p[1], 0) / n];
  }
  return [cx / (6 * a), cy / (6 * a)];
}

export default function MapView({ outlines, assignment, pops, countyLabels = true }) {
  const [hover, setHover] = useState(null);
  const wrapRef = useRef(null);

  const geom = useMemo(() => {
    if (!outlines) return null;
    const [minx, miny, maxx, maxy] = outlines.bounds;
    const s = (W - PAD * 2) / (maxx - minx);
    const h = (maxy - miny) * s + PAD * 2;
    const px = (x) => PAD + (x - minx) * s;
    const py = (y) => PAD + (maxy - y) * s; // SVG y grows downward
    const counties = outlines.counties.map((c) => {
      const [rx, ry] = ringCentroid(c.rings[0]);
      return {
        name: c.name,
        d: c.rings
          .map((r) => "M" + r.map(([x, y]) => `${px(x).toFixed(1)},${py(y).toFixed(1)}`).join("L") + "Z")
          .join(""),
        cx: px(rx),
        cy: py(ry),
      };
    });
    return { counties, height: h };
  }, [outlines]);

  // District labels sit at the centroid of the district's county centroids.
  const labels = useMemo(() => {
    if (!geom || !assignment || !pops) return [];
    const acc = new Map();
    for (const c of geom.counties) {
      const d = assignment[c.name];
      if (d === undefined) continue;
      const a = acc.get(d) || { x: 0, y: 0, n: 0 };
      acc.set(d, { x: a.x + c.cx, y: a.y + c.cy, n: a.n + 1 });
    }
    return [...acc.entries()]
      .sort((a, b) => a[0] - b[0])
      .map(([d, a]) => ({ d, x: a.x / a.n, y: a.y / a.n, pop: pops[d - 1] }));
  }, [geom, assignment, pops]);

  useEffect(() => {
    const el = wrapRef.current;
    if (!el) return;
    const leave = () => setHover(null);
    el.addEventListener("mouseleave", leave);
    return () => el.removeEventListener("mouseleave", leave);
  }, []);

  if (!geom) return <div className="map-placeholder is-working"><p>Loading county outlines…</p></div>;

  const districtOf = (name) => assignment?.[name];

  return (
    <div className="mapview" ref={wrapRef}>
      <svg viewBox={`0 0 ${W} ${geom.height}`} role="img" aria-label="Iowa districts">
        <g>
          {geom.counties.map((c) => {
            const d = districtOf(c.name);
            return (
              <path
                key={c.name}
                d={c.d}
                fill={d ? districtColor(d) : "#e8e6e0"}
                stroke="#ffffff"
                strokeWidth="0.9"
                onMouseEnter={() => setHover(c.name)}
                className={hover === c.name ? "county is-hover" : "county"}
              />
            );
          })}
        </g>
        {/* District outlines: draw each district's counties again with a heavy
            stroke and let the shared interior edges be covered by the fills. */}
        <g className="district-edges" pointerEvents="none">
          {[...new Set(Object.values(assignment ?? {}))].map((d) => (
            <path
              key={d}
              d={geom.counties.filter((c) => districtOf(c.name) === d).map((c) => c.d).join("")}
              fill="none"
              stroke="#1a1a1a"
              strokeWidth="2.4"
              strokeLinejoin="round"
            />
          ))}
        </g>
        {countyLabels ? (
          <g className="county-labels" pointerEvents="none">
            {geom.counties.map((c) => (
              <text key={c.name} x={c.cx} y={c.cy} textAnchor="middle" dominantBaseline="middle">
                {c.name}
              </text>
            ))}
          </g>
        ) : null}
        <g className="district-labels" pointerEvents="none">
          {labels.map((l) => (
            <g key={l.d} transform={`translate(${l.x},${l.y})`}>
              <rect x="-38" y="-19" width="76" height="38" rx="6" />
              <text y="-4" textAnchor="middle" className="dl-num">{l.d}</text>
              <text y="11" textAnchor="middle" className="dl-pop">{int(l.pop)}</text>
            </g>
          ))}
        </g>
      </svg>
      {hover ? (
        <div className="map-hover">
          <strong>{hover}</strong>
          {districtOf(hover) ? <> · District {districtOf(hover)}</> : null}
        </div>
      ) : null}
    </div>
  );
}
