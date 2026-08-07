// Local-only HTTP server for the Iowa districting generator.
// Binds to 127.0.0.1; talks to nothing but the filesystem and python.

import express from "express";
import fs from "node:fs";
import path from "node:path";
import { RunManager, OUT_ROOT, REPO, normalizeParams, checkEnvironment, summarize } from "./runner.js";

const PORT = Number(process.env.PORT || 5175);
const app = express();
const runs = new RunManager();

app.use(express.json());

// Generated maps, CSVs and metrics.
app.use("/out", express.static(OUT_ROOT, { maxAge: "1h", index: false }));

app.get("/api/health", (req, res) => {
  res.json({ ok: true, problems: checkEnvironment() });
});

app.get("/api/runs", (req, res) => {
  res.json(runs.list());
});

app.post("/api/runs", (req, res) => {
  const problems = checkEnvironment();
  if (problems.length) return res.status(503).json({ error: problems.join("\n") });
  const params = normalizeParams(req.body);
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

app.listen(PORT, "127.0.0.1", () => {
  const problems = checkEnvironment();
  if (SERVE_DIST && fs.existsSync(dist)) {
    console.log(`iowa districting  →  http://127.0.0.1:${PORT}`);
  } else {
    console.log(`api on ${PORT} · open the UI at  →  ${UI_URL}`);
    if (SERVE_DIST) console.log("  (no dist/ found — run `npm run build` first)");
  }
  if (problems.length) {
    console.log("environment problems:");
    for (const p of problems) console.log(`  - ${p}`);
  }
});
