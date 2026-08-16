import { useEffect, useMemo, useRef, useState } from "react";
import { districtColor } from "../palette.js";
import { int } from "../format.js";

// District outline for county maps: build it from shared segments between
// shapes whose districts disagree. County polygons tile perfectly so every
// shared edge matches. Not used for precinct maps, where the VTD data
// disagrees in too many places for this to come out clean.
function DistrictOutline({ shapes, assignment, px: _px }) {
  const d = useMemo(() => {
    if (!assignment) return "";
    const seg = new Map();
    shapes.forEach((c, i) => {
      for (const ring of c.rings || []) {
        for (let j = 0; j + 1 < ring.length; j++) {
          const a = `${ring[j][0]},${ring[j][1]}`;
          const b = `${ring[j+1][0]},${ring[j+1][1]}`;
          const key = a < b ? `${a} ${b}` : `${b} ${a}`;
          const hit = seg.get(key);
          if (hit) hit.push(i);
          else seg.set(key, [i]);
        }
      }
    });
    // Shapes store their path in .d (already transformed), not raw rings.
    // Re-derive segments from the already-transformed coordinates in .d
    // would be fragile; instead use the outline data directly.
    let out = "";
    for (const [key, owners] of seg) {
      if (owners.length !== 2) continue;
      const d0 = assignment[shapes[owners[0]].name];
      const d1 = assignment[shapes[owners[1]].name];
      if (d0 === d1) continue;
      const [a, b] = key.split(" ");
      const [x1, y1] = a.split(",").map(Number);
      const [x2, y2] = b.split(",").map(Number);
      out += `M${x1.toFixed(1)},${y1.toFixed(1)}L${x2.toFixed(1)},${y2.toFixed(1)}`;
    }
    return out;
  }, [shapes, assignment]);
  return <path className="district-outline" d={d} fill="none"
               strokeWidth={_px(2.4)} strokeLinejoin="round"
               pointerEvents="none" />;
}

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

export default function MapView({ outlines, countyOutlines, assignment, pops,
                                  countyLabels = true, pickMode = false,
                                  splitCounties = null, onPickCounty = null,
                                  busyCounty = null, blockSource = null }) {
  const [showLabels, setShowLabels] = useState(true);
  // Block detail is asked for, not inferred. Tying it to zoom meant it
  // appeared and vanished as you moved around, and gave no way to say "draw
  // this county properly" while looking at the whole state.
  const [wantBlocks, setWantBlocks] = useState(false);
  const [hover, setHover] = useState(null);
  const [view, setView] = useState(null);   // null = whole state
  // Block detail for the county being looked at. The map is drawn from
  // precincts, and a block plan rolled up to them is wrong wherever a
  // precinct is genuinely divided -- always in the direction of looking
  // tidier. One county of blocks is a couple of thousand shapes, so it can be
  // fetched when there is one county to fetch it for.
  const [blocks, setBlocks] = useState(null);   // {key, shapes, assignment}
  const [blockState, setBlockState] = useState("idle"); // idle|loading|none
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
    const shapes = outlines.shapes.map((c) => {
      const [rx, ry] = bboxCenter(c.rings);
      let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
      for (const r of c.rings) {
        for (const [x, y] of r) {
          const sx = px(x), sy = py(y);
          if (sx < x0) x0 = sx;
          if (sx > x1) x1 = sx;
          if (sy < y0) y0 = sy;
          if (sy > y1) y1 = sy;
        }
      }
      return {
        name: c.name,
        county: c.county || c.name,
        x0, y0, x1, y1,
        d: c.rings
          .map((r) => "M" + r.map(([x, y]) => `${px(x).toFixed(1)},${py(y).toFixed(1)}`).join("L") + "Z")
          .join(""),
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

    // County lines come from the county polygons when available. For county
    // maps (where countyOutlines is null), build them from shared segments
    // between shapes — the 99 county polygons tile perfectly so every shared
    // edge matches.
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
      const seg = new Map();
      outlines.shapes.forEach((c, i) => {
        for (const ring of c.rings) {
          for (let j = 0; j + 1 < ring.length; j++) {
            const a = `${ring[j][0]},${ring[j][1]}`;
            const b = `${ring[j+1][0]},${ring[j+1][1]}`;
            const key = a < b ? `${a} ${b}` : `${b} ${a}`;
            const hit = seg.get(key);
            if (hit) hit.push(i);
            else seg.set(key, [i]);
          }
        }
      });
      for (const [key, owners] of seg) {
        if (owners.length !== 2) continue;
        if (owners[0] === owners[1]) continue;
        const [a, b] = key.split(" ");
        const [x1, y1] = a.split(",").map(Number);
        const [x2, y2] = b.split(",").map(Number);
        countyBorder += `M${px(x1).toFixed(1)},${py(y1).toFixed(1)}L${px(x2).toFixed(1)},${py(y2).toFixed(1)}`;
      }
    }
    return { shapes, counties, height: h, countyBorder };
  }, [outlines, countyOutlines]);

  // One filled path per district, holding every one of its precincts as a
  // subpath. Adjacent paths that share an edge still leave a hairline, because
  // the rasteriser blends each side against the background on its own; inside
  // one path there is nothing to blend against and the district comes out
  // solid. Unassigned precincts are collected under their own key so they
  // still draw.
  const districtFills = useMemo(() => {
    if (!geom || !assignment) return [];
    const { shapes } = geom;

    // Detect precinct-level islands using the solver's adjacency graph rather
    // than browser-side segment matching, which fails on ~16% of borders where
    // the two sides disagree about their shared vertices. A precinct whose own
    // district appears in none of its adjacency neighbours is stranded and gets
    // the majority surrounding district's colour. Picture only — the plan is
    // unchanged.
    const adj = outlines?.adjacency;
    let district = shapes.map((c) => assignment[c.name]);
    if (adj?.length) {
      const nbrs = shapes.map(() => []);
      for (const [a, b] of adj) { nbrs[a]?.push(b); nbrs[b]?.push(a); }
      let recoloured = true;
      while (recoloured) {
        recoloured = false;
        for (let i = 0; i < shapes.length; i++) {
          if (district[i] === undefined) continue;
          const around = new Map();
          for (const j of nbrs[i]) {
            const d = district[j];
            if (d !== undefined) around.set(d, (around.get(d) || 0) + 1);
          }
          if (!around.size || around.has(district[i])) continue;
          let best = null;
          for (const [d, n] of around) if (!best || n > best[1]) best = [d, n];
          district[i] = best[0];
          recoloured = true;
        }
      }
    }

    const by = new Map();
    for (let i = 0; i < shapes.length; i++) {
      const key = district[i] === undefined ? 0 : district[i];
      const hit = by.get(key);
      if (hit) hit.path += shapes[i].d;
      else by.set(key, { d: key, path: shapes[i].d, color: key ? districtColor(key) : "#e8e6e0" });
    }
    return [...by.values()].sort((a, b) => a.d - b.d);
  }, [geom, assignment, outlines]);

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
  // Memoised because it feeds effect dependencies. As a fresh object each
  // render it made every effect below re-run on every render.
  const full = useMemo(
    () => (geom ? { x: 0, y: 0, w: W, h: geom.height } : null),
    [geom]);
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
    // Panning captures the pointer, and a captured pointer delivers the
    // click to the element that captured it -- the svg -- rather than to the
    // precinct under the cursor. Zoomed in, that made picking a county do
    // nothing at all while hover carried on working, because hover does not
    // go through capture. Picking is a click, so while the map is armed for
    // it there is no panning to capture for.
    if (pickMode) return;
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
  // Every county with units in view, most-covered first. The toggle used to
  // depend on one county covering half the screen, which meant it did nothing
  // at all until you had zoomed a long way in -- the toggle looked broken and
  // the zoom was doing the work.
  const countiesInView = useMemo(() => {
    if (!geom) return [];
    const box2 = view || full;
    // Overlap, not centroid. Testing whether a precinct's centre is on screen
    // finds nothing once you are zoomed inside a single precinct -- which is
    // exactly when block detail is worth having -- so the layer went blank at
    // the zoom levels it was built for.
    const seen = {};
    const rx = box2.x + box2.w, by = box2.y + box2.h;
    for (const sh of geom.shapes) {
      if (sh.x1 < box2.x || sh.x0 > rx || sh.y1 < box2.y || sh.y0 > by) continue;
      seen[sh.county] = (seen[sh.county] || 0) + 1;
    }
    return Object.entries(seen).sort((a, b) => b[1] - a[1]).map(([c]) => c);
  }, [view, full, geom]);

  // Blocks are ~500 KB a county, Polk 2 MB, and the whole state 49 MB. Twenty
  // is about 17 MB at worst, which a local app can spend, and covers any view
  // where a block is more than a pixel across. Past that the map says so
  // rather than fetching the state or silently doing nothing.
  const BLOCK_COUNTY_CAP = 20;
  const blocksTooWide = wantBlocks && countiesInView.length > BLOCK_COUNTY_CAP;
  const blockCounties = useMemo(
    () => (blocksTooWide ? [] : countiesInView),
    [blocksTooWide, countiesInView]);
  // A string, so the effect compares by value. Depending on the array meant a
  // new reference every render, and every render cancelled the fetch in
  // flight and started another -- so with anything re-rendering the page, the
  // layer sat on "loading" forever and never drew.
  const blockKey = blockCounties.join(",");
  const blockRunId = blockSource?.runId ?? null;
  const blockSeed = blockSource?.seed ?? null;

  useEffect(() => {
    if (!blockRunId || !wantBlocks || !blockKey) {
      setBlocks(null);
      setBlockState("idle");
      return;
    }
    const key = blockKey;
    let live = true;
    setBlockState("loading");
    const runId = blockRunId, seed = blockSeed;
    Promise.all(key.split(",").map((county) =>
      Promise.all([
        fetch(`/api/blocks/${encodeURIComponent(county)}/outlines`).then((r) => r.ok ? r.json() : null),
        fetch(`/api/runs/${runId}/blocks/${encodeURIComponent(county)}?seed=${seed}`).then((r) => r.ok ? r.json() : null),
      ])))
      // Either half missing means there is nothing finer for that county --
      // ordinary on a precinct plan, or without the outlines built.
      .then((pairs) => {
        if (!live) return;
        const shapes = [];
        const assignment = {};
        for (const [outline, asg] of pairs) {
          if (!outline || !asg) continue;
          shapes.push(...outline.blocks);
          Object.assign(assignment, asg);
        }
        setBlocks(shapes.length ? { key, shapes, assignment } : null);
        setBlockState(shapes.length ? "idle" : "none");
      })
      .catch(() => { if (live) { setBlocks(null); setBlockState("none"); } });
    return () => { live = false; };
  }, [blockRunId, blockSeed, wantBlocks, blockKey]);

  const onOver = (e) => {
    const n = e.target?.dataset?.name;
    if (n) setHover(n);
  };

  // In pick mode the unit under the cursor stands for its county, since a
  // county is what gets redrawn. Only counties a district boundary runs
  // through can be, so the rest stay inert rather than looking clickable and
  // then doing nothing.
  const countyAt = (name) =>
    geom.shapes.find((sh) => sh.name === name)?.county ?? null;
  const canPick = (name) => {
    if (!pickMode || !splitCounties) return false;
    const c = countyAt(name);
    return !!c && splitCounties.includes(c);
  };
  const hoverCounty = pickMode && hover ? countyAt(hover) : null;
  const onPick = (e) => {
    if (!pickMode || !onPickCounty) return;
    // elementFromPoint as a fallback: any pointer capture in play retargets
    // the event, and the thing that matters is what is under the cursor.
    let name = e.target?.dataset?.name;
    if (!name && e.clientX != null) {
      const under = document.elementFromPoint(e.clientX, e.clientY);
      name = under?.dataset?.name;
    }
    const c = name && countyAt(name);
    if (!c) return;
    // A county no district boundary runs through has nothing to redraw.
    // Saying so beats a click that silently does nothing, which is what more
    // than half the counties on a k=100 map used to do.
    onPickCounty(c, splitCounties?.includes(c) === true);
  };
  // One merged path per district, exactly as the precinct fills do it: two
  // adjacent paths sharing an edge leave a hairline where the rasteriser
  // blends each against the background, and inside one path there is nothing
  // to blend against.
  const blockFills = useMemo(() => {
    if (!blocks || !geom || !outlines) return null;
    const [minx, miny, maxx, maxy] = outlines.bounds;
    const sc = (W - PAD * 2) / (maxx - minx);
    const px = (x) => PAD + (x - minx) * sc;
    const py = (y) => PAD + (maxy - y) * sc;
    const byDistrict = new Map();
    for (const b of blocks.shapes) {
      const d = blocks.assignment[b.name];
      if (d == null) continue;
      let path = byDistrict.get(d) || "";
      for (const ring of b.rings) {
        path += "M" + ring.map(([x, y]) => `${px(x).toFixed(1)},${py(y).toFixed(1)}`).join("L") + "Z";
      }
      byDistrict.set(d, path);
    }
    return [...byDistrict.entries()].map(([d, path]) => ({ d, path, color: districtColor(d) }));
  }, [blocks, geom, outlines]);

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
        {/* The real block boundaries for the county in view, over the
            precinct rollup they were flattened into. */}
        {blockFills ? (
          <g className="block-fills" pointerEvents="none">
            {blockFills.map((f) => (
              <path key={f.d} d={f.path} fill={f.color} stroke={f.color}
                    strokeWidth={GAP_COVER} strokeLinejoin="round" />
            ))}
          </g>
        ) : null}
        {/* Precincts stay as invisible paths so hover still names the one
            under the cursor. pointerEvents="all" makes an unpainted path
            hit-testable across its interior. */}
        <g onMouseOver={onOver} onClick={onPick}
           className={`precinct-hits${pickMode ? " is-picking" : ""}`}>
          {geom.shapes.map((c) => {
            const inHovered = pickMode && hoverCounty && c.county === hoverCounty;
            const pickable = pickMode && splitCounties?.includes(c.county);
            const busy = busyCounty && c.county === busyCounty;
            let cls = "county";
            if (pickMode) {
              if (busy) cls += " is-busy";
              else if (inHovered && pickable) cls += " is-target";
              else if (pickable) cls += " is-pickable";
              else cls += " is-inert";
            } else if (hover === c.name) {
              cls += " is-hover";
            }
            return (
              <path key={c.name} data-name={c.name} d={c.d} fill="none"
                    pointerEvents="all" className={cls} />
            );
          })}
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
          <DistrictOutline shapes={geom.shapes} assignment={assignment} px={px} />
        )}
        {/* Picking a county means naming one, so the names come back for the
            duration whatever the label toggle says. With them hidden the mode
            still worked and was unusable: every county an anonymous shape. */}
        {countyLabels && (showLabels || pickMode) ? (
          <g className="county-labels" pointerEvents="none">
            {geom.counties.map((c) => (
              <text key={c.name} x={c.cx} y={c.cy} textAnchor="middle"
                    // One fixed size on screen at every zoom. Dividing by the
                    // zoom is what holds it there, since the number is in
                    // viewBox units and the viewBox is what shrinks.
                    dominantBaseline="middle" style={{ fontSize: COUNTY_LABEL_PX }}>
                {c.name}
              </text>
            ))}
          </g>
        ) : null}
        {/* Past a couple of dozen districts the badges collide into noise, so
            they shrink to the number alone and the population moves to hover.
            The Aa button clears these along with the county names — hiding the
            overlay is a request to see the map, and district badges cover it
            as thoroughly as anything else does. */}
        {showLabels ? (
          <g className={`district-labels${districts.length > 20 ? " is-dense" : ""}`} pointerEvents="none">
            {/* Counter-scaled by the zoom, as the county labels already were.
                These are sized in viewBox units, and the viewBox shrinks as
                you zoom, so a 9-unit disc at 15x covered most of Polk and
                every district under it. */}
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
        ) : null}
      </svg>
      {wantBlocks && blocksTooWide ? (
        <div className="map-pick-readout is-inert">
          Zoom in to draw blocks — {countiesInView.length} counties in view
        </div>
      ) : wantBlocks && blockState === "loading" ? (
        <div className="map-pick-readout is-inert">
          Loading blocks for {blockCounties.length}{" "}
          count{blockCounties.length === 1 ? "y" : "ies"}…
        </div>
      ) : wantBlocks && blockState === "none" ? (
        <div className="map-pick-readout is-inert">
          No block outlines for this county — run files/export_block_geojson.py
        </div>
      ) : wantBlocks && blocks ? (
        <div className="map-pick-readout">
          Census blocks · {blocks.shapes.length.toLocaleString()} in view
        </div>
      ) : null}
      {pickMode && hoverCounty ? (
        <div className={`map-pick-readout${
          splitCounties?.includes(hoverCounty) ? "" : " is-inert"}`}>
          {hoverCounty}
          {splitCounties?.includes(hoverCounty) ? "" : " — not divided"}
        </div>
      ) : null}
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
          // A square glyph rather than the word "Reset", which was wider than
          // the buttons above it and made the column ragged.
          <button type="button" onClick={() => setView(null)}
                  title="Back to the whole state">⤢</button>
        ) : null}
        {blockSource ? (
          <button
            type="button"
            onClick={() => setWantBlocks((v) => !v)}
            className={`map-toggle-blocks${wantBlocks ? " is-on" : ""}`}
            title={
              wantBlocks
                ? "Showing real census blocks for the county in view. Turn off to show the precinct rollup."
                : "Draw the county in view from its real census blocks. The map is normally the precinct rollup, which is wrong wherever a precinct is split between districts."
            }
          >▦</button>
        ) : null}
        <button type="button" onClick={() => setShowLabels(s => !s)}
                title={showLabels
                  ? "Hide the county names and district numbers"
                  : "Show the county names and district numbers"}
                className="map-toggle-labels">
          Aa
        </button>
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
