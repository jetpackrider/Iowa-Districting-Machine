// Orchestrates local runs of files/iowa_redistrict.py.
//
// Everything here is plain subprocess work: no network calls, no model calls.
// A "run" is one parameter set evaluated over N seeds; each seed is its own
// python process, and they execute in parallel up to a concurrency cap.

import { spawn, spawnSync } from "node:child_process";
import { EventEmitter } from "node:events";
import fs from "node:fs";
import path from "node:path";
import os from "node:os";
import { randomUUID } from "node:crypto";
import { fileURLToPath } from "node:url";
import { generateThumbnail } from "./thumbnail.js";

const HERE = path.dirname(fileURLToPath(import.meta.url));
export const REPO = path.resolve(HERE, "../..");
export const OUT_ROOT = path.join(REPO, "web", "out");

const SCRIPT = path.join(REPO, "files", "iowa_redistrict.py");
const DATA_DIR = path.join(REPO, "files");
const IS_WINDOWS = process.platform === "win32";

// Windows venvs put the interpreter in Scripts\python.exe, POSIX ones in
// bin/python. Fall back to whatever is on PATH so a global install works too;
// on Windows that usually means the `py` launcher rather than `python`.
const VENV_PYTHONS = [
  path.join(REPO, ".venv", "Scripts", "python.exe"),
  path.join(REPO, ".venv", "bin", "python"),
  path.join(REPO, ".venv", "Scripts", "python"),
  path.join(REPO, ".venv", "bin", "python3"),
];
const PATH_PYTHONS = IS_WINDOWS
  ? [["py", ["-3"]], ["python", []], ["python3", []]]
  : [["python3", []], ["python", []]];

let cachedPython = null;

function hasOrtools(cmd, args) {
  try {
    const r = spawnSync(cmd, [...args, "-c", "import ortools"], {
      encoding: "utf8",
      timeout: 20000,
      windowsHide: true,
    });
    return r.status === 0;
  } catch {
    return false;
  }
}

/** The interpreter to run the solver with, or null if none has ortools. */
export function findPython({ refresh = false } = {}) {
  if (cachedPython && !refresh) return cachedPython;
  for (const file of VENV_PYTHONS) {
    if (fs.existsSync(file) && hasOrtools(file, [])) {
      cachedPython = { cmd: file, args: [], source: "venv" };
      return cachedPython;
    }
  }
  for (const [cmd, args] of PATH_PYTHONS) {
    if (hasOrtools(cmd, args)) {
      cachedPython = { cmd, args, source: "path" };
      return cachedPython;
    }
  }
  cachedPython = null;
  return null;
}

export function setupHint() {
  return IS_WINDOWS
    ? "py -3 -m venv .venv && .venv\\Scripts\\python -m pip install ortools"
    : "python3 -m venv .venv && .venv/bin/python -m pip install ortools";
}

// Exit codes from iowa_redistrict.py:main()
const EXIT_LEGAL = 0;
const EXIT_NO_LEGAL_MAP = 1;
const EXIT_IMPOSSIBLE = 2; // preflight proved it; a different seed cannot help
const EXIT_MISSING_DATA = 3;

const mean = (xs) => (xs && xs.length ? xs.reduce((s, x) => s + x, 0) / xs.length : null);

export function checkEnvironment() {
  const problems = [];
  if (!findPython()) {
    problems.push(
      `No Python with OR-Tools found. Looked in .venv and on PATH. Set one up with:  ${setupHint()}`
    );
  }
  if (!fs.existsSync(SCRIPT)) problems.push(`generator missing at ${SCRIPT}`);
  // The solver needs only these three. geopandas/matplotlib are optional and
  // used solely by --png, which the web UI does not ask for.
  for (const f of ["iowa_counties.csv", "iowa_adjacency.json", "iowa_counties.geojson"]) {
    if (!fs.existsSync(path.join(DATA_DIR, f))) {
      problems.push(
        f === "iowa_counties.geojson"
          ? `files/iowa_counties.geojson missing — rebuild with: python files/export_geojson.py --datadir files`
          : `data file missing: files/${f}`
      );
    }
  }
  return problems;
}

// ---------------------------------------------------------------- params ---

const clamp = (n, lo, hi) => Math.min(hi, Math.max(lo, n));

export function normalizeParams(raw = {}) {
  const int = (v, dflt) => {
    const n = Number.parseInt(v, 10);
    return Number.isFinite(n) ? n : dflt;
  };
  const num = (v, dflt) => {
    const n = Number.parseFloat(v);
    return Number.isFinite(n) ? n : dflt;
  };
  return {
    k: clamp(int(raw.k, 4), 1, 99),
    maxDeviation: clamp(int(raw.maxDeviation, 100), 0, 500000),
    deviationMode: raw.deviationMode === "ideal" ? "ideal" : "range",
    timeLimit: clamp(num(raw.timeLimit, 600), 5, 1800),
    patience: clamp(int(raw.patience, 5), 1, 20),
    diminishingReturns: raw.diminishingReturns === true,
    bandRadius: clamp(int(raw.bandRadius, 1), 1, 4),
    seed: clamp(int(raw.seed, 1), 0, 1e9),
    seedCount: clamp(int(raw.seedCount, 1), 1, 12),
    countyLabels: raw.countyLabels !== false,
    concurrency: clamp(int(raw.concurrency, 4), 1, 8),
    ratchet: raw.ratchet === true,
    queen: raw.queen === true,
    blocks: raw.blocks === true,
    // exponent of the power mean over per-district Polsby-Popper:
    // 1 = tidy the whole plan, high = fix the worst district
    shapePower: clamp(num(raw.shapePower, 3), 1, 16),
    proveEachRung: raw.proveEachRung === true,
  };
}

// CP-SAT threads for one seed process. Divided among concurrent seeds and
// floored at 1, so a single-core machine behaves exactly as it did before.
export function workersFor(concurrency) {
  let cores = 1;
  try {
    cores = os.availableParallelism?.() ?? os.cpus().length ?? 1;
  } catch {
    cores = 1;
  }
  return Math.max(1, Math.floor(cores / Math.max(1, concurrency)));
}

function tagFor(p, seed) {
  return `k${p.k}_dev${p.maxDeviation}_seed${seed}`;
}

// ---------------------------------------------------------------- scoring ---

// The whole point of best-of-N is compactness: population equality is already
// solved by the CP-SAT repair stage, so legal maps are ranked on shape.
function derive(metrics) {
  if (!metrics) return null;
  const pp = metrics.polsby_popper || [];
  const reock = metrics.reock || [];
  const r = metrics.ratchet || null;
  return {
    range: metrics.range,
    maxDev: metrics.max_dev,
    maxDevPct: metrics.max_dev_pct,
    perimeterKm: metrics.perimeter_km,
    lwTotalKm: metrics.lw_total_km,
    ppMean: mean(pp),
    ppMin: pp.length ? Math.min(...pp) : null,
    reockMean: mean(reock),
    reockMin: reock.length ? Math.min(...reock) : null,
    shapeCost: metrics.shape_cost ?? null,
    shapePower: metrics.shape_power ?? null,
    compactnessFloor: metrics.compactness_floor ?? null,
    meetsFloor: metrics.meets_floor ?? null,
    ratchet: r && {
      rungs: r.rungs?.length ?? 0,
      accepted: r.rungs?.filter((x) => x.accepted).length ?? 0,
      startCost: r.start_cost ?? null,
      finalCost: r.final_cost ?? null,
      feasibility: r.feasibility ?? null,
      proof: r.proof ?? null,
    },
  };
}

function pickBest(seeds) {
  const legal = seeds.filter((s) => s.status === "legal" && s.derived);
  const pool = legal.length ? legal : seeds.filter((s) => s.derived);
  if (!pool.length) return null;
  const sorted = [...pool].sort((a, b) => {
    if (legal.length) {
      // Rank on whatever the run was actually optimising. With the ratchet on
      // that is shape_cost, which already encodes the whole-plan/worst-district
      // slider; otherwise fall back to mean Polsby-Popper.
      const ac = a.derived.shapeCost, bc = b.derived.shapeCost;
      if (ac != null && bc != null && Math.abs(ac - bc) > 1e-12) return ac - bc;
      const d = (b.derived.ppMean ?? -1) - (a.derived.ppMean ?? -1);
      if (Math.abs(d) > 1e-12) return d;
      const dm = (b.derived.ppMin ?? -1) - (a.derived.ppMin ?? -1);
      if (Math.abs(dm) > 1e-12) return dm;
      return (a.derived.perimeterKm ?? Infinity) - (b.derived.perimeterKm ?? Infinity);
    }
    // nothing legal — closest to legal wins
    return (a.derived.range ?? Infinity) - (b.derived.range ?? Infinity);
  });
  return sorted[0].seed;
}

// ------------------------------------------------------------------- runs ---

export class RunManager {
  constructor() {
    this.live = new Map(); // id -> { record, emitter, log, children, cancelled }
    fs.mkdirSync(OUT_ROOT, { recursive: true });
  }

  get(id) {
    const held = this.live.get(id);
    if (held) return held.record;
    const rec = readRunFromDisk(id);
    // Marked running but untracked => it died with a previous server process.
    if (rec && rec.status === "running") rec.status = "interrupted";
    return rec;
  }

  logOf(id) {
    const held = this.live.get(id);
    if (held) return held.log;
    const rec = readRunFromDisk(id);
    if (!rec) return null;
    try {
      return JSON.parse(fs.readFileSync(path.join(OUT_ROOT, id, "log.json"), "utf8"));
    } catch {
      return [];
    }
  }

  emitter(id) {
    return this.live.get(id)?.emitter ?? null;
  }

  /** Generate SVG thumbnails for runs that predate the feature. */
  _backfillThumbs(rec) {
    const dir = path.join(OUT_ROOT, rec.id);
    for (const slot of rec.seeds ?? []) {
      if (slot.files?.svg) continue;
      const tag = tagFor(rec.params, slot.seed);
      const csvPath = path.join(dir, `plan_${tag}.csv`);
      if (!fs.existsSync(csvPath)) continue;
      try {
        const assignment = {};
        for (const line of fs.readFileSync(csvPath, "utf8").trim().split("\n").slice(1)) {
          const [county, district] = line.split(",");
          if (county && district) assignment[county] = Number(district);
        }
        const svgPath = path.join(dir, `plan_${tag}.svg`);
        generateThumbnail(DATA_DIR, assignment, svgPath);
        slot.files = slot.files || {};
        slot.files.svg = `/out/${rec.id}/plan_${tag}.svg`;
      } catch { /* nice-to-have */ }
    }
  }

  list() {
    let dirs = [];
    try {
      dirs = fs.readdirSync(OUT_ROOT, { withFileTypes: true })
        .filter((d) => d.isDirectory())
        .map((d) => d.name);
    } catch {
      return [];
    }
    const out = [];
    for (const id of dirs) {
      const rec = readRunFromDisk(id);
      if (!rec) continue;
      if (rec.status === "running" && !this.live.has(id)) rec.status = "interrupted";
      // Backfill SVG thumbnails for runs made before the feature existed.
      this._backfillThumbs(rec);
      out.push(summarize(rec));
    }
    return out.sort((a, b) => b.createdAt.localeCompare(a.createdAt));
  }

  start(params) {
    const id = `${new Date().toISOString().replace(/[:.]/g, "-")}_${randomUUID().slice(0, 6)}`;
    const dir = path.join(OUT_ROOT, id);
    fs.mkdirSync(dir, { recursive: true });

    const record = {
      id,
      createdAt: new Date().toISOString(),
      finishedAt: null,
      status: "running",
      params,
      error: null,
      bestSeed: null,
      seeds: Array.from({ length: params.seedCount }, (_, i) => ({
        seed: params.seed + i,
        status: "queued",
        exitCode: null,
        elapsedMs: null,
        derived: null,
        metrics: null,
        files: {},
      })),
    };

    const held = {
      record,
      emitter: new EventEmitter(),
      log: [],
      children: new Set(),
      cancelled: false,
    };
    held.emitter.setMaxListeners(0);
    this.live.set(id, held);
    persist(record, held.log);

    this._execute(held).catch((err) => {
      record.status = "failed";
      record.error = String(err?.message || err);
      this._finish(held);
    });

    return record;
  }

  cancel(id) {
    const held = this.live.get(id);
    if (!held || held.record.status !== "running") return false;
    held.cancelled = true;
    for (const child of held.children) child.kill("SIGTERM");
    this._append(held, null, "run cancelled by user");
    return true;
  }

  _append(held, seed, line) {
    const entry = { t: Date.now(), seed, line };
    held.log.push(entry);
    if (held.log.length > 8000) held.log.splice(0, held.log.length - 8000);
    held.emitter.emit("event", { type: "log", entry });
  }

  _push(held) {
    held.emitter.emit("event", { type: "state", record: held.record });
    persist(held.record, held.log);
  }

  _finish(held) {
    const { record } = held;
    record.finishedAt = new Date().toISOString();
    if (record.status === "running") {
      record.status = held.cancelled ? "cancelled" : "done";
    }
    record.bestSeed = pickBest(record.seeds);
    persist(record, held.log);
    held.emitter.emit("event", { type: "state", record });
    held.emitter.emit("event", { type: "end", record });
    // Keep finished runs briefly so late SSE readers still get the tail.
    setTimeout(() => this.live.delete(record.id), 60_000).unref?.();
  }

  async _execute(held) {
    const { record } = held;
    const { params } = record;
    const dir = path.join(OUT_ROOT, record.id);
    const queue = [...record.seeds];
    const width = Math.min(params.concurrency, queue.length);

    this._append(held, null,
      `starting ${queue.length} seed${queue.length > 1 ? "s" : ""} ` +
      `(k=${params.k}, ${params.deviationMode} deviation <= ${params.maxDeviation.toLocaleString()}, ` +
      `${params.timeLimit}s each, ${width} at a time)`);
    this._push(held);

    let fatal = null;

    const worker = async () => {
      while (queue.length && !held.cancelled && !fatal) {
        const slot = queue.shift();
        const result = await this._runSeed(held, slot, dir);
        if (result.fatal) fatal = result.fatal;
      }
    };

    await Promise.all(Array.from({ length: width }, worker));

    if (fatal) {
      record.status = "failed";
      record.error = fatal;
      for (const s of record.seeds) if (s.status === "queued") s.status = "skipped";
      for (const child of held.children) child.kill("SIGTERM");
    }
    this._finish(held);
  }

  _runSeed(held, slot, dir) {
    const { params } = held.record;
    const args = [
      SCRIPT,
      "-k", String(params.k),
      "--max-deviation", String(params.maxDeviation),
      "--deviation-mode", params.deviationMode,
      "--time-limit", String(params.timeLimit),
      "--patience", String(params.patience),
      "--band-radius", String(params.bandRadius),
      "--seed", String(slot.seed),
      "--workers", String(workersFor(params.concurrency)),
      "--datadir", DATA_DIR,
      "--outdir", dir,
    ];
    if (!params.countyLabels) args.push("--no-county-labels");
    if (params.ratchet) {
      args.push("--ratchet", "--shape-power", String(params.shapePower));
      if (params.proveEachRung) args.push("--prove-each-rung");
    }
    if (params.queen) args.push("--queen");
    if (params.diminishingReturns) args.push("--diminishing-returns");
    if (params.blocks) args.push("--blocks");
    // Only the first seed gets the bank hint; the rest explore independently
    // so best-of-N actually produces diverse maps.
    if (slot.seed !== params.seed) args.push("--no-bank");

    slot.status = "running";
    slot.startedAt = new Date().toISOString();
    this._push(held);

    const t0 = Date.now();
    const py = findPython();
    if (!py) {
      slot.status = "error";
      slot.elapsedMs = 0;
      this._push(held);
      return Promise.resolve({ fatal: `No Python with OR-Tools found. ${setupHint()}` });
    }

    return new Promise((resolve) => {
      const child = spawn(py.cmd, [...py.args, ...args], {
        cwd: REPO,
        env: { ...process.env, PYTHONUNBUFFERED: "1", MPLBACKEND: "Agg" },
        windowsHide: true,
      });
      held.children.add(child);

      let tail = "";
      const captured = [];
      const consume = (chunk) => {
        tail += chunk;
        const lines = tail.split("\n");
        tail = lines.pop();
        for (const raw of lines) {
          const line = raw.replace(/\s+$/, "");
          if (!line) continue;
          captured.push(line);
          this._append(held, slot.seed, line);
        }
      };
      child.stdout.setEncoding("utf8");
      child.stderr.setEncoding("utf8");
      child.stdout.on("data", consume);
      child.stderr.on("data", consume);

      child.on("error", (err) => {
        held.children.delete(child);
        slot.status = "error";
        slot.elapsedMs = Date.now() - t0;
        this._append(held, slot.seed, `failed to launch python: ${err.message}`);
        this._push(held);
        resolve({ fatal: `Could not launch ${py.cmd}: ${err.message}` });
      });

      child.on("close", (code, signal) => {
        held.children.delete(child);
        if (tail.trim()) {
          captured.push(tail.trim());
          this._append(held, slot.seed, tail.trim());
        }
        slot.elapsedMs = Date.now() - t0;
        slot.exitCode = code;

        if (signal || held.cancelled) {
          slot.status = "cancelled";
          this._push(held);
          return resolve({});
        }

        if (code === EXIT_IMPOSSIBLE || code === EXIT_MISSING_DATA) {
          slot.status = "error";
          this._push(held);
          const msg = captured.join("\n").trim();
          return resolve({ fatal: msg || `generator exited ${code}` });
        }

        const tag = tagFor(params, slot.seed);
        slot.metrics = readJson(path.join(dir, `plan_${tag}.json`));
        slot.derived = derive(slot.metrics);
        slot.files = {};
        for (const [key, ext] of [["png", "png"], ["csv", "csv"], ["json", "json"]]) {
          const f = path.join(dir, `plan_${tag}.${ext}`);
          if (fs.existsSync(f)) slot.files[key] = `/out/${held.record.id}/plan_${tag}.${ext}`;
        }

        // Generate a thumbnail SVG from the assignment CSV.
        const csvPath = path.join(dir, `plan_${tag}.csv`);
        if (fs.existsSync(csvPath)) {
          try {
            const assignment = {};
            for (const line of fs.readFileSync(csvPath, "utf8").trim().split("\n").slice(1)) {
              const [county, district] = line.split(",");
              if (county && district) assignment[county] = Number(district);
            }
            const thumbPath = path.join(dir, `plan_${tag}.svg`);
            generateThumbnail(DATA_DIR, assignment, thumbPath);
            slot.files.svg = `/out/${held.record.id}/plan_${tag}.svg`;
          } catch { /* thumbnail is nice-to-have, not critical */ }
        }

        if (code === EXIT_LEGAL) slot.status = "legal";
        else if (code === EXIT_NO_LEGAL_MAP) slot.status = "illegal";
        else slot.status = "error";

        // running best, so the UI can highlight a winner mid-run
        held.record.bestSeed = pickBest(held.record.seeds);
        this._push(held);
        resolve({});
      });
    });
  }
}

// ------------------------------------------------------------- persistence ---

function readJson(file) {
  try {
    return JSON.parse(fs.readFileSync(file, "utf8"));
  } catch {
    return null;
  }
}

function persist(record, log) {
  const dir = path.join(OUT_ROOT, record.id);
  try {
    fs.writeFileSync(path.join(dir, "run.json"), JSON.stringify(record, null, 2));
    if (log) fs.writeFileSync(path.join(dir, "log.json"), JSON.stringify(log));
  } catch {
    /* a failed history write should never kill a run */
  }
}

function readRunFromDisk(id) {
  if (!/^[\w.:-]+$/.test(id)) return null;
  return readJson(path.join(OUT_ROOT, id, "run.json"));
}

export function summarize(rec) {
  const best = rec.seeds?.find((s) => s.seed === rec.bestSeed) ?? null;
  // Include the raw assignment so the frontend can render an inline SVG
  // thumbnail without depending on a separate file fetch.
  let assignment = null;
  if (best?.files?.csv) {
    const csvPath = path.join(OUT_ROOT, rec.id, path.basename(best.files.csv));
    try {
      assignment = [];
      for (const line of fs.readFileSync(csvPath, "utf8").trim().split("\n").slice(1)) {
        const parts = line.split(",");
        assignment.push(parts[1] ? Number(parts[1]) : 0);
      }
    } catch { /* fine */ }
  }
  return {
    id: rec.id,
    createdAt: rec.createdAt,
    status: rec.status,
    params: rec.params,
    bestSeed: rec.bestSeed,
    legalCount: rec.seeds?.filter((s) => s.status === "legal").length ?? 0,
    seedCount: rec.seeds?.length ?? 0,
    assignment,
    best: best?.derived ?? null,
  };
}
