// Local-only HTTP server for the Iowa districting generator.
// Binds to 127.0.0.1; talks to nothing but the filesystem and python.

import express from "express";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { spawn } from "node:child_process";
import { RunManager, OUT_ROOT, REPO, normalizeParams, checkEnvironment, checkUnitData, summarize, findPython, blockAssignmentFile, blockOutlines, blockAssignment} from "./runner.js";

const PORT = Number(process.env.PORT || 5175);
const app = express();
const runs = new RunManager();

app.use(express.json());

// Generated maps, CSVs and metrics.
app.use("/out", express.static(OUT_ROOT, { maxAge: "1h", index: false }));

app.get("/api/health", (req, res) => {
  const py = findPython();
  res.json({
    ok: true,
    problems: checkEnvironment(),
    platform: process.platform,
    python: py ? { command: [py.cmd, ...py.args].join(" "), source: py.source } : null,
  });
});

// Outlines in EPSG:5070, shared by the browser map and the solver's Reock
// calculation. Static and immutable, so cache it hard. Legislative maps are
// drawn on precincts, so which file to send depends on the run.
app.get("/api/outlines", (req, res) => {
  const precincts = req.query.unit === "precincts";
  const name = precincts ? "iowa_precincts.geojson" : "iowa_counties.geojson";
  const file = path.join(REPO, "files", name);
  if (!fs.existsSync(file)) {
    return res.status(404).json({
      error: precincts
        ? `${name} missing — run: python files/build_precinct_data.py --vtd <vtd.shp> --county-csv files/iowa_counties.csv --outdir files`
        : `${name} missing — run: python files/export_geojson.py --datadir files`,
    });
  }
  if (!precincts) {
    res.setHeader("Cache-Control", "public, max-age=86400");
    return res.sendFile(file);
  }
  // Precinct maps need the adjacency graph for island detection — a ring
  // whose district touches nothing around it reads as an island. Segment
  // matching in the browser fails on ~16% of borders where the two sides
  // disagree about their vertices, so the solver's shapely-computed edges
  // are shipped alongside the geometry.
  const adjFile = path.join(REPO, "files", "iowa_precincts_adjacency.json");
  let adjacency = null;
  try { adjacency = JSON.parse(fs.readFileSync(adjFile, "utf8")); } catch {}
  const blob = JSON.parse(fs.readFileSync(file, "utf8"));
  blob.adjacency = adjacency;
  res.setHeader("Cache-Control", "public, max-age=86400");
  res.json(blob);
});

app.get("/api/runs", (req, res) => {
  res.json(runs.list());
});

app.post("/api/runs", (req, res) => {
  const problems = checkEnvironment();
  if (problems.length) return res.status(503).json({ error: problems.join("\n") });
  const params = normalizeParams(req.body);
  // Precinct and block data are checked here rather than at startup, so a
  // congressional run never fails over data it does not use.
  const dataProblems = checkUnitData(params.unit);
  if (dataProblems.length) return res.status(503).json({ error: dataProblems.join("\n") });
  const record = runs.start(params);
  res.status(201).json(record);
});

app.get("/api/runs/:id", (req, res) => {
  const record = runs.get(req.params.id);
  if (!record) return res.status(404).json({ error: "no such run" });
  res.json({ record, log: runs.logOf(req.params.id) ?? [] });
});

app.post("/api/runs/:id/cancel", (req, res) => {
  res.json({ cancelled: runs.cancel(req.params.id) });
});

// Block outlines for one county, so a block plan can be drawn as it is.
// Absent unless files/export_block_geojson.py has been run; the map falls
// back to precincts on a 404 rather than failing.
app.get("/api/blocks/:county/outlines", (req, res) => {
  const body = blockOutlines(req.params.county);
  if (!body) return res.status(404).json({ error: "no block outlines for that county" });
  res.setHeader("Content-Type", "application/json");
  res.setHeader("Content-Encoding", "gzip");
  res.setHeader("Cache-Control", "public, max-age=86400");
  res.send(body);
});

// That county's slice of a seed's block plan.
app.get("/api/runs/:id/blocks/:county", (req, res) => {
  try {
    const asg = blockAssignment(req.params.id, req.query.seed, req.params.county);
    if (!asg) return res.status(404).json({ error: "no block plan for that county" });
    res.json(asg);
  } catch (e) {
    res.status(400).json({ error: e.message });
  }
});

// A block assignment file, which is what Dave's Redistricting imports.
app.get("/api/runs/:id/blocks.csv", (req, res) => {
  try {
    const { csv, rows, unassigned } = blockAssignmentFile(req.params.id, req.query.seed);
    res.setHeader("Content-Type", "text/csv; charset=utf-8");
    res.setHeader("X-Block-Rows", String(rows));
    res.setHeader("X-Unassigned", String(unassigned));
    res.send(csv);
  } catch (e) {
    res.status(400).json({ error: e.message });
  }
});

// Redraw one county inside a finished seed. Slow enough to be a request the
// UI waits on, but far quicker than drawing the map again.
app.post("/api/runs/:id/resplit", async (req, res) => {
  try {
    const { record, log } = await runs.resplit(req.params.id, req.body?.seed, req.body || {});
    res.json({ record, log });
  } catch (e) {
    res.status(400).json({ error: e.message });
  }
});

// Undo and redo are pointer moves over the versions a seed has collected, so
// they answer immediately rather than re-running anything. Two routes rather
// than one pattern: Express 5 no longer takes an inline regex in a param.
for (const direction of ["undo", "redo"]) {
  app.post(`/api/runs/:id/${direction}`, (req, res) => {
    try {
      const { record, moved } = runs.step(req.params.id, req.body?.seed, direction);
      res.json({ record, moved });
    } catch (e) {
      res.status(400).json({ error: e.message });
    }
  });
}

app.delete("/api/runs/:id", (req, res) => {
  const { id } = req.params;
  if (!/^[\w.:-]+$/.test(id)) return res.status(400).json({ error: "bad id" });
  runs.cancel(id);
  fs.rmSync(path.join(OUT_ROOT, id), { recursive: true, force: true });
  res.json({ deleted: true });
});

// Live stdout + state changes. Replays everything buffered, then streams.
app.get("/api/runs/:id/stream", (req, res) => {
  const { id } = req.params;
  const record = runs.get(id);
  if (!record) return res.status(404).json({ error: "no such run" });

  res.writeHead(200, {
    "Content-Type": "text/event-stream",
    "Cache-Control": "no-cache, no-transform",
    Connection: "keep-alive",
    "X-Accel-Buffering": "no",
  });
  const send = (payload) => res.write(`data: ${JSON.stringify(payload)}\n\n`);

  const emitter = runs.emitter(id);
  // Snapshot and listener attach in the same tick, so nothing slips between.
  send({ type: "snapshot", record, log: runs.logOf(id) ?? [] });
  if (!emitter) {
    send({ type: "end", record });
    return res.end();
  }

  const onEvent = (payload) => send(payload);
  emitter.on("event", onEvent);
  const beat = setInterval(() => res.write(": ping\n\n"), 20_000);

  const stop = () => {
    clearInterval(beat);
    emitter.off("event", onEvent);
  };
  req.on("close", stop);
  res.on("close", stop);
});

// `npm start` (--serve-dist) serves the production build from this one port.
// `npm run dev` does not: Vite owns the UI, and serving a stale dist here would
// quietly show an old build. Redirect instead, so this port is never a dead end.
const UI_URL = process.env.UI_URL || "http://localhost:5174";
const SERVE_DIST =
  process.argv.includes("--serve-dist") || process.env.NODE_ENV === "production";
const dist = path.join(REPO, "web", "dist");

if (SERVE_DIST && fs.existsSync(dist)) {
  app.use(express.static(dist));
  app.get(/^\/(?!api|out).*/, (req, res) => res.sendFile(path.join(dist, "index.html")));
} else {
  app.get(/^\/(?!api|out).*/, (req, res) => res.redirect(302, UI_URL + req.originalUrl));
}

// Opening a browser is per-platform and not worth a dependency.
function openBrowser(url) {
  const [cmd, args] =
    process.platform === "win32"
      ? ["cmd", ["/c", "start", "", url]]
      : process.platform === "darwin"
      ? ["open", [url]]
      : ["xdg-open", [url]];
  try {
    spawn(cmd, args, { stdio: "ignore", detached: true, windowsHide: true }).unref();
  } catch {
    /* the URL is printed anyway */
  }
}

// A crash here used to take the launcher window with it, leaving nothing to
// read. Say what happened, on stderr, which the launcher captures to a file.
process.on("uncaughtException", (err) => {
  console.error(`\nThe server hit an unexpected error and stopped:\n${err?.stack || err}\n`);
  process.exit(1);
});

function start(port, attemptsLeft) {
  // Handlers are attached before listen() so a bind failure cannot race the
  // success message. app.listen(port, host, cb) binds immediately and only
  // registers the error handler a tick later, which announces the wrong port.
  const server = http.createServer(app);

  server.on("listening", () => {
    const bound = server.address().port;
    const problems = checkEnvironment();
    const serving = SERVE_DIST && fs.existsSync(dist);
    const url = serving ? `http://localhost:${bound}` : UI_URL;

    if (serving) {
      console.log(`iowa districting  →  ${url}`);
    } else {
      console.log(`api on ${bound} · open the UI at  →  ${UI_URL}`);
      if (SERVE_DIST) console.log("  (no dist/ found — run `npm run build` first)");
    }
    if (problems.length) {
      console.log("environment problems:");
      for (const p of problems) console.log(`  - ${p}`);
    }
    if (process.argv.includes("--open")) openBrowser(url);
  });

  server.on("error", (err) => {
    if (err.code === "EADDRINUSE" && attemptsLeft > 0) {
      // Almost always another copy still running in a window someone left open.
      console.log(`port ${port} is busy, trying ${port + 1}...`);
      start(port + 1, attemptsLeft - 1);
      return;
    }
    if (err.code === "EADDRINUSE") {
      console.error(
        `\nCould not start: ports ${PORT}-${port} are all in use.\n` +
        `The app is probably already running in another window. Close it and try again.\n`
      );
    } else if (err.code === "EACCES") {
      console.error(`\nCould not start: not allowed to open port ${port}.\n`);
    } else {
      console.error(`\nCould not start the server:\n${err?.stack || err}\n`);
    }
    process.exit(1);
  });

  server.listen(port, "127.0.0.1");
}

start(PORT, 10);
