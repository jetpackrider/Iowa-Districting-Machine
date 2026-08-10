import { useEffect, useMemo, useRef, useState } from "react";
import { districtColor } from "../palette.js";
import { int } from "../format.js";

// Outlines are EPSG:5070 metres, so the only transform needed is a flip and a
// scale — no projection library in the browser.
const W = 1000;
const PAD = 8;
// One SVG unit is 534 m of Iowa. Snapping leaves borders out by up to a grid
// square and the source data adds a little more, so a third of a unit is
// comfortably over the worst of it and still under a pixel statewide.
const GAP_COVER = 0.35;
// County label size, in viewBox units at zoom 1. Divided by the zoom when
// drawn, so it is the same size on screen however far in you go.
const COUNTY_LABEL_PX = 7;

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

export default function MapView({ outlines, countyOutlines, assignment, pops, countyLabels = true }) {
  const [hover, setHover] = useState(null);
  const [view, setView] = useState(null);   // null = whole state
  const wrapRef = useRef(null);
  const svgRef = useRef(null);
  const drag = useRef(null);

  const precinct = outlines?.unit === "precincts";

  const geom = useMemo(() => {
    if (!outlines) return null;
    const [minx, miny, maxx, maxy] = outlines.bounds;
    const s = (W - PAD * 2) / (maxx - minx);
    const h = (maxy - miny) * s + PAD * 2;
    const px = (x) => PAD + (x - minx) * s;
    const py = (y) => PAD + (maxy - y) * s; // SVG y grows downward
    // Rings are kept separately as well as joined. A precinct can be drawn as
    // several disjoint pieces, and a piece has to be able to take a different
    // colour from the rest of its precinct.
    const ringPath = [];      // ring index -> path string
    const ringShape = [];     // ring index -> shape index
    const shapes = outlines.shapes.map((c, si) => {
      const [rx, ry] = bboxCenter(c.rings);
      const mine = [];
      for (const r of c.rings) {
        mine.push(ringPath.length);
        ringPath.push("M" + r.map(([x, y]) => `${px(x).toFixed(1)},${py(y).toFixed(1)}`).join("L") + "Z");
        ringShape.push(si);
      }
      return {
        name: c.name,
        county: c.county || c.name,
        rings: mine,
        d: mine.map((i) => ringPath[i]).join(""),
        cx: px(rx),
        cy: py(ry),
      };
    });

    // At precinct scale the readable frame is the county, not the unit. Group
    // by county for the labels — once per county, not once per 2,536 units.
    const byCounty = new Map();
    for (const sh of shapes) {
      const g = byCounty.get(sh.county) || { name: sh.county, xs: 0, ys: 0, n: 0 };
      g.xs += sh.cx;
      g.ys += sh.cy;
      g.n += 1;
      byCounty.set(sh.county, g);
    }
    const counties = [...byCounty.values()].map((g) => ({
      name: g.name, cx: g.xs / g.n, cy: g.ys / g.n,
    }));

    // Which shapes own each segment. Concatenating a group's outlines and
    // stroking that draws every interior edge as well as the border — at
    // precinct scale it covers the map in a lattice and buries the boundary
    // it was meant to show. A segment is on a border only when the shapes
    // either side of it disagree, so the segments are indexed here and the
    // borders picked out of them. Coordinates come rounded to a tenth of a
    // metre from the same topology, so shared edges match exactly.
    const seg = new Map();
    const ringNbr = ringPath.map(() => new Set());
    let ri = 0;
    outlines.shapes.forEach((c, i) => {
      for (const ring of c.rings) {
        const me = ri++;
        for (let j = 0; j + 1 < ring.length; j++) {
          const [x1, y1] = ring[j];
          const [x2, y2] = ring[j + 1];
          const a = `${x1},${y1}`;
          const b = `${x2},${y2}`;
          const key = a < b ? `${a} ${b}` : `${b} ${a}`;
          const hit = seg.get(key);
          if (hit) {
            for (const other of hit.rings) {
              ringNbr[me].add(other);
              ringNbr[other].add(me);
            }
            hit.rings.push(me);
            if (!hit.shapes.includes(i)) hit.shapes.push(i);
          } else {
            seg.set(key, { rings: [me], shapes: [i] });
          }
        }
      }
    });
    const border = (differs) => {
      let d = "";
      for (const [key, rec] of seg) {
        const owners = rec.shapes;
        // Exactly two owners that disagree. A segment with one owner is not
        // necessarily the state's edge — neighbouring VTDs sometimes carry
        // different vertices along a shared border, leaving thousands of
        // unmatched segments inside the state. Drawing those scattered black
        // dashes across the middle of districts, so the outer edge goes
        // undrawn instead, where the colour already ends.
        if (owners.length !== 2) continue;
        if (!differs(owners[0], owners[1])) continue;
        const [a, b] = key.split(" ");
        const [x1, y1] = a.split(",").map(Number);
        const [x2, y2] = b.split(",").map(Number);
        d += `M${px(x1).toFixed(1)},${py(y1).toFixed(1)}L${px(x2).toFixed(1)},${py(y2).toFixed(1)}`;
      }
      return d;
    };
    // County lines come from the county polygons themselves when they are
    // available. Deriving them from precinct borders inherits every place the
    // two sides disagree about their shared vertices, and the line comes out
    // broken; the county file is 99 clean polygons that tile the state.
    let countyBorder = "";
    if (countyOutlines?.shapes?.length) {
      for (const c of countyOutlines.shapes) {
        for (const ring of c.rings) {
          countyBorder += "M" + ring
            .map(([x, y]) => `${px(x).toFixed(1)},${py(y).toFixed(1)}`)
            .join("L") + "Z";
        }
      }
    } else {
      const src = outlines.shapes;
      countyBorder = border((i, j) => src[i].county !== src[j].county);
    }
    return { shapes, counties, height: h, seg, border, countyBorder,
             ringPath, ringShape, ringNbr };
  }, [outlines, countyOutlines]);

  // District borders change with the plan, so they are picked out separately.
  const districtBorder = useMemo(() => {
    if (!geom || !assignment) return "";
    const src = outlines.shapes;
    return geom.border((i, j) => assignment[src[i].name] !== assignment[src[j].name]);
  }, [geom, assignment, outlines]);

  // One filled path per district, holding every one of its precincts as a
  // subpath. Adjacent paths that share an edge still leave a hairline, because
  // the rasteriser blends each side against the background on its own; inside
  // one path there is nothing to blend against and the district comes out
  // solid. Unassigned precincts are collected under their own key so they
  // still draw.
  const districtFills = useMemo(() => {
    if (!geom || !assignment) return [];
    const { ringPath, ringShape, ringNbr, shapes } = geom;

    // A piece of the map whose district touches nothing around it reads as an
    // island floating in a neighbour, whatever put it there — a precinct drawn
    // as several disjoint pieces, or one joined to its district by a border too
    // short to see. It is filled with the district that surrounds it instead.
    //
    // This is the picture only. The plan, the CSV and every population and
    // compactness number are untouched: the piece still belongs to the district
    // it was assigned to, and nothing here can change a deviation.
    const ringDistrict = ringPath.map((_, i) => assignment[shapes[ringShape[i]].name]);
    let recoloured = 0;
    for (let i = 0; i < ringPath.length; i++) {
      const mine = ringDistrict[i];
      if (mine === undefined) continue;
      const around = new Map();
      for (const j of ringNbr[i]) {
        const d = ringDistrict[j];
        if (d !== undefined) around.set(d, (around.get(d) || 0) + 1);
      }
      if (!around.size || around.has(mine)) continue;
      let best = null;
      for (const [d, n] of around) if (!best || n > best[1]) best = [d, n];
      ringDistrict[i] = best[0];
      recoloured++;
    }
    if (recoloured) {
      // eslint-disable-next-line no-console
      console.debug(`map: ${recoloured} stranded piece(s) filled with the district around them`);
    }

    const by = new Map();
    for (let i = 0; i < ringPath.length; i++) {
      const key = ringDistrict[i] === undefined ? 0 : ringDistrict[i];
      const hit = by.get(key);
      if (hit) hit.path += ringPath[i];
      else by.set(key, { d: key, path: ringPath[i], color: key ? districtColor(key) : "#e8e6e0" });
    }
    return [...by.values()].sort((a, b) => a.d - b.d);
  }, [geom, assignment]);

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

  // Zoom is done by narrowing the viewBox rather than by scaling a transform,
  // so strokes keep their on-screen width and a precinct seam stays hairline
  // however far in you go.
  const full = geom ? { x: 0, y: 0, w: W, h: geom.height } : null;
  const box = view || full;

  const clamp = (b) => {
    if (!full) return b;
    const w = Math.min(b.w, full.w);
    const h = Math.min(b.h, full.h);
    return {
      w, h,
      x: Math.max(0, Math.min(b.x, full.w - w)),
      y: Math.max(0, Math.min(b.y, full.h - h)),
    };
  };

  // Point under the cursor, in viewBox units.
  const at = (e) => {
    const r = svgRef.current.getBoundingClientRect();
    return {
      x: box.x + ((e.clientX - r.left) / r.width) * box.w,
      y: box.y + ((e.clientY - r.top) / r.height) * box.h,
    };
  };

  const zoomAt = (clientX, clientY, f) => {
    if (!full) return;
    const r = svgRef.current.getBoundingClientRect();
    const fx = (clientX - r.left) / r.width;
    const fy = (clientY - r.top) / r.height;
    // Compose from the previous view rather than the render's copy of it.
    // Wheel events arrive faster than React re-renders, and reading the
    // rendered value would make every event in a burst start from the same
    // place — nine notches would zoom as far as one.
    setView((prev) => {
      const b = prev || full;
      const w = Math.max(full.w / 40, Math.min(full.w, b.w * f));
      const h = w * (full.h / full.w);
      if (w >= full.w) return null;
      // Keep the point under the cursor fixed, so zoom follows the mouse.
      const px = b.x + fx * b.w;
      const py = b.y + fy * b.h;
      return clamp({ x: px - fx * w, y: py - fy * h, w, h });
    });
  };

  // React attaches wheel handlers to the root as passive, so preventDefault
  // inside onWheel is ignored and the page scrolls behind the map. A native
  // non-passive listener on the svg is the only way to keep the wheel here.
  useEffect(() => {
    const el = svgRef.current;
    if (!el) return;
    const onNativeWheel = (e) => {
      e.preventDefault();
      zoomAt(e.clientX, e.clientY, Math.exp(e.deltaY * 0.0015));
    };
    el.addEventListener("wheel", onNativeWheel, { passive: false });
    return () => el.removeEventListener("wheel", onNativeWheel);
  });

  const onDown = (e) => {
    if (!view) return;                       // nothing to pan until zoomed
    drag.current = { start: at(e), box };
    e.currentTarget.setPointerCapture?.(e.pointerId);
  };
  const onMove = (e) => {
    if (!drag.current) return;
    const r = svgRef.current.getBoundingClientRect();
    const dx = ((e.clientX - r.left) / r.width) * box.w;
    const dy = ((e.clientY - r.top) / r.height) * box.h;
    const b = drag.current.box;
    setView(clamp({
      x: b.x + (drag.current.start.x - b.x) - dx,
      y: b.y + (drag.current.start.y - b.y) - dy,
      w: b.w, h: b.h,
    }));
  };
  const onUp = () => { drag.current = null; };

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

  // Strokes are given in viewBox units, so they would thicken as the view
  // narrows. Dividing by the zoom keeps every line the same width on screen.
  const z = full.w / box.w;
  const px = (n) => n / z;

  return (
    <div className="mapview" ref={wrapRef}>
      <svg
        ref={svgRef}
        viewBox={`${box.x} ${box.y} ${box.w} ${box.h}`}
        role="img"
        aria-label="Iowa districts"
        className={view ? "is-zoomed" : undefined}
        onDoubleClick={(e) => zoomAt(e.clientX, e.clientY, 1 / 2.5)}
        onPointerDown={onDown}
        onPointerMove={onMove}
        onPointerUp={onUp}
        onPointerCancel={onUp}
      >
        {/* Fills are merged per district, one path each, rather than one path
            per precinct. Two adjacent paths sharing an exact edge still leave
            a hairline where the rasterizer blends each side against the
            background separately, and thousands of those are the specks and
            threads that show up inside a district when you zoom in. Subpaths
            of a single path are rasterised together, so a district is one
            region with nothing between its parts. It is also 10 paths to fill
            instead of 2,536. */}
        <g className="district-fills">
          {districtFills.map((f) => (
            <path key={f.d} d={f.path} fill={f.color} stroke={f.color}
                  strokeWidth={GAP_COVER} strokeLinejoin="round" />
          ))}
        </g>
        {/* Precincts stay as invisible paths so hover still names the one
            under the cursor. pointerEvents="all" makes an unpainted path
            hit-testable across its interior. */}
        <g onMouseOver={onOver} className="precinct-hits">
          {geom.shapes.map((c) => (
            <path key={c.name} data-name={c.name} d={c.d} fill="none"
                  pointerEvents="all"
                  className={hover === c.name ? "county is-hover" : "county"} />
          ))}
        </g>
        {/* County lines in yellow. On a precinct map the counties are the only
            landmark a reader has — the unit boundaries are too fine to place
            anything by — and §42.4(3) makes them the thing you want to see the
            districts against. Drawn under the district edges, so where a
            district follows a county line the district wins. */}
        {precinct ? (
          <path className="county-outline" d={geom.countyBorder} fill="none"
                strokeWidth={px(1.6)} strokeLinejoin="round"
                pointerEvents="none" />
        ) : null}
        {/* No district outline on a precinct map. It can only be drawn where
            both sides of a segment agree about their shared vertices, and the
            Census VTD data disagrees in about five thousand places, so it came
            out as disconnected fragments strung along a boundary the colours
            already show perfectly well. */}
        {precinct ? null : (
          <path className="district-outline" d={districtBorder} fill="none"
                strokeWidth={px(2.4)} strokeLinejoin="round"
                pointerEvents="none" />
        )}
        {countyLabels ? (
          <g className="county-labels" pointerEvents="none">
            {geom.counties.map((c) => (
              <text key={c.name} x={c.cx} y={c.cy} textAnchor="middle"
                    // One fixed size on screen at every zoom. Dividing by the
                    // zoom is what holds it there, since the number is in
                    // viewBox units and the viewBox is what shrinks.
                    dominantBaseline="middle" style={{ fontSize: px(COUNTY_LABEL_PX) }}>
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
              <g key={l.d} transform={`translate(${l.x},${l.y}) scale(${1 / z})`}>
                <circle r="9" />
                <text y="3" textAnchor="middle" className="dl-num">{l.d}</text>
              </g>
            ) : (
              <g key={l.d} transform={`translate(${l.x},${l.y}) scale(${1 / z})`}>
                <rect x="-38" y="-19" width="76" height="38" rx="6" />
                <text y="-4" textAnchor="middle" className="dl-num">{l.d}</text>
                <text y="11" textAnchor="middle" className="dl-pop">{int(l.pop)}</text>
              </g>
            )
          )}
        </g>
      </svg>
      <div className="map-zoom">
        <button type="button" onClick={() => {
          const w = Math.max(full.w / 40, box.w / 1.6);
          setView(clamp({ x: box.x + (box.w - w) / 2,
                          y: box.y + (box.h - w * (full.h / full.w)) / 2,
                          w, h: w * (full.h / full.w) }));
        }} title="Zoom in">+</button>
        <button type="button" onClick={() => {
          const w = Math.min(full.w, box.w * 1.6);
          if (w >= full.w) return setView(null);
          setView(clamp({ x: box.x - (w - box.w) / 2,
                          y: box.y - (w * (full.h / full.w) - box.h) / 2,
                          w, h: w * (full.h / full.w) }));
        }} title="Zoom out">−</button>
        {view ? (
          <button type="button" onClick={() => setView(null)} title="Whole state">
            Reset
          </button>
        ) : null}
      </div>
      {hover ? (
        <div className="map-hover">
          <strong>{hover}</strong>
          {precinct && hoverShape?.county ? <> · {hoverShape.county} County</> : null}
          {districtOf(hover) ? <> · District {districtOf(hover)}</> : null}
        </div>
      ) : null}
      {view ? <div className="map-zoomlevel">{z.toFixed(1)}×</div> : null}
    </div>
  );
}
