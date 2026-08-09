import { useEffect, useMemo, useRef, useState } from "react";
import { districtColor } from "../palette.js";
import { int } from "../format.js";

// Outlines are EPSG:5070 metres, so the only transform needed is a flip and a
// scale — no projection library in the browser.
const W = 1000;
const PAD = 8;

// Bounding-box center: midpoint of the left/right extent and top/bottom
// extent. Iowa counties are nearly square, so this puts the label where a
// person would point. For river-border counties it can drift toward the
// water, but that's still better than the alternatives.
function bboxCenter(rings) {
  let minx = Infinity, miny = Infinity, maxx = -Infinity, maxy = -Infinity;
  for (const ring of rings) {
    for (const [x, y] of ring) {
      if (x < minx) minx = x;
      if (x > maxx) maxx = x;
      if (y < miny) miny = y;
      if (y > maxy) maxy = y;
    }
  }
  return [(minx + maxx) / 2, (miny + maxy) / 2];
}

export default function MapView({ outlines, assignment, pops, countyLabels = true }) {
  const [hover, setHover] = useState(null);
  const wrapRef = useRef(null);

  const precinct = outlines?.unit === "precincts";

  const geom = useMemo(() => {
    if (!outlines) return null;
    const [minx, miny, maxx, maxy] = outlines.bounds;
    const s = (W - PAD * 2) / (maxx - minx);
    const h = (maxy - miny) * s + PAD * 2;
    const px = (x) => PAD + (x - minx) * s;
    const py = (y) => PAD + (maxy - y) * s; // SVG y grows downward
    const shapes = outlines.shapes.map((c) => {
      const [rx, ry] = bboxCenter(c.rings);
      return {
        name: c.name,
        county: c.county || c.name,
        d: c.rings
          .map((r) => "M" + r.map(([x, y]) => `${px(x).toFixed(1)},${py(y).toFixed(1)}`).join("L") + "Z")
          .join(""),
        cx: px(rx),
        cy: py(ry),
      };
    });

    // At precinct scale the readable frame is the county, not the unit. Group
    // the paths by county so the county seams can be stroked over the fills
    // and the labels placed once per county instead of 2,536 times.
    const byCounty = new Map();
    for (const sh of shapes) {
      const g = byCounty.get(sh.county) || { name: sh.county, d: "", xs: 0, ys: 0, n: 0 };
      g.d += sh.d;
      g.xs += sh.cx;
      g.ys += sh.cy;
      g.n += 1;
      byCounty.set(sh.county, g);
    }
    const counties = [...byCounty.values()].map((g) => ({
      name: g.name, d: g.d, cx: g.xs / g.n, cy: g.ys / g.n,
    }));
    return { shapes, counties, height: h };
  }, [outlines]);

  // District labels sit at the centroid of the district's member centroids.
  const labels = useMemo(() => {
    if (!geom || !assignment || !pops) return [];
    const acc = new Map();
    for (const c of geom.shapes) {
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

  if (!geom) {
    return (
      <div className="map-placeholder is-working">
        <p>Loading {precinct ? "precinct" : "county"} outlines…</p>
      </div>
    );
  }

  const districtOf = (name) => assignment?.[name];
  const districts = [...new Set(Object.values(assignment ?? {}))];
  // 2,536 paths is too many to hang a listener on individually, so the group
  // handles it once and reads the name off the target.
  const onOver = (e) => {
    const n = e.target?.dataset?.name;
    if (n) setHover(n);
  };
  const hoverShape = hover ? geom.shapes.find((s) => s.name === hover) : null;

  return (
    <div className="mapview" ref={wrapRef}>
      <svg viewBox={`0 0 ${W} ${geom.height}`} role="img" aria-label="Iowa districts">
        <g onMouseOver={onOver}>
          {geom.shapes.map((c) => {
            const d = districtOf(c.name);
            return (
              <path
                key={c.name}
                data-name={c.name}
                d={c.d}
                fill={d ? districtColor(d) : "#e8e6e0"}
                stroke="#ffffff"
                strokeWidth={precinct ? 0.25 : 0.9}
                className={hover === c.name ? "county is-hover" : "county"}
              />
            );
          })}
        </g>
        {/* County seams, so a precinct map still reads as Iowa. Drawn under the
            district edges: where the two coincide the district wins. */}
        {precinct ? (
          <g className="county-edges" pointerEvents="none">
            {geom.counties.map((c) => (
              <path key={c.name} d={c.d} fill="none" stroke="currentColor"
                    className="county-outline" strokeWidth="0.9" strokeLinejoin="round" />
            ))}
          </g>
        ) : null}
        {/* District outlines: draw each district's members again with a heavy
            stroke and let the shared interior edges be covered by the fills. */}
        <g className="district-edges" pointerEvents="none">
          {districts.map((d) => (
            <path
              key={d}
              d={geom.shapes.filter((c) => districtOf(c.name) === d).map((c) => c.d).join("")}
              fill="none"
              stroke="currentColor"
              className="district-outline"
              strokeWidth={precinct ? 1.6 : 2.4}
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
        {/* Past a couple of dozen districts the badges collide into noise, so
            they shrink to the number alone and the population moves to hover. */}
        <g className={`district-labels${districts.length > 20 ? " is-dense" : ""}`} pointerEvents="none">
          {labels.map((l) =>
            districts.length > 20 ? (
              <g key={l.d} transform={`translate(${l.x},${l.y})`}>
                <circle r="9" />
                <text y="3" textAnchor="middle" className="dl-num">{l.d}</text>
              </g>
            ) : (
              <g key={l.d} transform={`translate(${l.x},${l.y})`}>
                <rect x="-38" y="-19" width="76" height="38" rx="6" />
                <text y="-4" textAnchor="middle" className="dl-num">{l.d}</text>
                <text y="11" textAnchor="middle" className="dl-pop">{int(l.pop)}</text>
              </g>
            )
          )}
        </g>
      </svg>
      {hover ? (
        <div className="map-hover">
          <strong>{hover}</strong>
          {precinct && hoverShape?.county ? <> · {hoverShape.county} County</> : null}
          {districtOf(hover) ? <> · District {districtOf(hover)}</> : null}
        </div>
      ) : null}
    </div>
  );
}
