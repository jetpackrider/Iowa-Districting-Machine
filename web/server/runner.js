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
import zlib from "node:zlib";

const HERE = path.dirname(fileURLToPath(import.meta.url));
export const REPO = path.resolve(HERE, "../..");
export const OUT_ROOT = path.join(REPO, "web", "out");

const SCRIPT = path.join(REPO, "files", "iowa_redistrict.py");
const RESPLIT = path.join(REPO, "files", "resplit_county.py");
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

// The largest map whole counties can make. Above this Polk County alone
// exceeds one district's ideal population and no legal whole-county map
// exists at any tolerance, which the solver proves at preflight.
export const COUNTY_LIMIT = 6;

// Precinct files are only required for legislative runs, so their absence is
// reported when one is attempted rather than at startup.
export function checkUnitData(unit) {
  if (unit === "counties") return [];
  const need = ["iowa_precincts.csv", "iowa_precincts_adjacency.json",
                "iowa_precincts.geojson"];
  // Block data is 24 MB and not shipped, so it is checked only when asked
  // for, and the message says how to make it.
  if (unit === "blocks") need.push("iowa_blocks.csv", "iowa_blocks_adjacency.json");
  const missing = need.filter((f) => !fs.existsSync(path.join(DATA_DIR, f)));
  if (!missing.length) return [];
  const blocky = missing.some((f) => f.startsWith("iowa_blocks"));
  return [
    `Missing data for ${unit}: ${missing.join(", ")}. Rebuild with: ` +
      (blocky
        ? `python files/build_block_data.py --blocks <tabblock20.shp> ` +
          `--precinct-csv files/iowa_precincts.csv --vtd <vtd.shp> --outdir files`
        : `python files/build_precinct_data.py --vtd <vtd.shp> ` +
          `--county-csv files/iowa_counties.csv --outdir files`),
  ];
}

export function normalizeParams(raw = {}) {
  const int = (v, dflt) => {
    const n = Number.parseInt(v, 10);
    return Number.isFinite(n) ? n : dflt;
  };
  const num = (v, dflt) => {
    const n = Number.parseFloat(v);
    return Number.isFinite(n) ? n : dflt;
  };
  const k = clamp(int(raw.k, 4), 1, 100);
  // Whole counties cannot make more than six districts — Polk alone outgrows
  // one at k=7, which the solver proves rather than guesses. Past that the map
  // has to be drawn from precincts, so the unit follows k unless the caller
  // says otherwise. Without this the app answers "impossible" to any k above
  // six, which is true of the county solver and useless to the person asking.
  // Legislative runs can go finer still. Precincts average 1,258 people
  // against a House district of 31,904, so at k=100 a cut has to land in a
  // window narrower than one precinct and often cannot; blocks average 18.
  const precision = raw.precision === "blocks" ? "blocks" : "precincts";
  // The unit is derived from k, never taken from the caller. It used to be
  // honoured when given, and the server stores it on every run -- so opening a
  // k=100 block run from history put unit:"blocks" into the panel's params,
  // and the next congressional run was drawn from census blocks and split
  // counties. Iowa's constitution does not allow that for congressional
  // districts, and nothing in the UI said it had happened.
  //
  // Below the county limit the answer is whole counties unless the caller
  // asks otherwise in as many words, which is a study option rather than a
  // legal one.
  const allowCountySplits = raw.allowCountySplits === true;
  const unit = k >= COUNTY_LIMIT + 1 || allowCountySplits ? precision : "counties";

  // Both are legislative-only. Cities are known to the block table alone, and
  // nesting is a rule about the two legislative chambers, so neither is
  // offered for a congressional map.
  const legislative = unit !== "counties";
  return {
    k,
    unit,
    precision,
    allowCountySplits,
    // Cities are known to the block table and, at precincts, derived from it by
// majority vote -- so protection is offered at both legislative precisions.
// A congressional map is whole counties and never sees this.
keepCitiesWhole: legislative && unit !== "counties" && raw.keepCitiesWhole === true,
    // Always on where it applies, never a caller's choice. Art. III §35 makes
    // it a requirement rather than a preference, and it is also what makes the
    // search work: nested, k=100 solves in 300 seconds, and without it the
    // bisection dies at depth 4 no matter how large the budget. A run that
    // picked up nested:false — by reopening an older run from history, say —
    // failed for a reason nobody could see in the panel.
    nested: legislative && k % 2 === 0,
    // Opt in, not out. This defaulted to on, so a caller that simply did not
    // mention it — which is every caller now that the checkbox is hidden
    // behind the LAB switch — got the experimental builder and a map 65,000
    // people out of balance.
    buildUpward: legislative && unit === "blocks" && raw.buildUpward === true,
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

// Canonical partition key: identical for two maps that partition counties
// the same way, regardless of which district label each partition gets.
function canonicalKey(asg) {
  const districts = new Map();
  for (let i = 0; i < asg.length; i++) {
    const d = asg[i];
    if (!districts.has(d)) districts.set(d, []);
    districts.get(d).push(i);
  }
  return [...districts.values()]
    .map((m) => m.sort((a, b) => a - b).join(","))
    .sort()
    .join("|");
}

// CP-SAT threads for one seed process. Divided among concurrent seeds and
// floored at 1, so a single-core machine behaves exactly as it did before.
let cachedCores = null;

/**
 * Cores worth scheduling solver threads onto.
 *
 * Apple Silicon reports every core to availableParallelism(), but half of an
 * M2 Air's eight are efficiency cores that run this work at a fraction of the
 * speed. Dividing eight by a concurrency of four gave two threads per seed and
 * eight threads in total against four performance cores -- oversubscribed 2x
 * at every concurrency setting the panel offers. On a passively cooled machine
 * that is also how the heat gets made: sustained all-core load, then thermal
 * throttling, then a seed that reports "no legal map" because its wall-clock
 * budget bought less work than the same budget buys cold.
 */
export function performanceCores() {
  if (cachedCores !== null) return cachedCores;
  let cores = 0;
  if (process.platform === "darwin") {
    try {
      const r = spawnSync("sysctl", ["-n", "hw.perflevel0.physicalcpu"],
                          { encoding: "utf8", timeout: 2000 });
      cores = Number.parseInt((r.stdout || "").trim(), 10) || 0;
    } catch { /* fall through */ }
  }
  if (!cores) {
    try {
      cores = os.availableParallelism?.() ?? os.cpus().length ?? 1;
    } catch {
      cores = 1;
    }
  }
  cachedCores = Math.max(1, cores);
  return cachedCores;
}

export function workersFor(concurrency) {
  return Math.max(1, Math.floor(performanceCores() / Math.max(1, concurrency)));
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
  // Skip duplicates — only rank unique legal maps
  const sorted = [...pool.filter((s) => s.status !== "duplicate")].sort((a, b) => {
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

  /** Backfill assignment data for runs that predate inline thumbnails. */
  _backfillThumbs(rec) {
    const dir = path.join(OUT_ROOT, rec.id);
    for (const slot of rec.seeds ?? []) {
      if (slot.assignment) continue;
      const tag = tagFor(rec.params, slot.seed);
      const csvPath = path.join(dir, `plan_${tag}.csv`);
      if (!fs.existsSync(csvPath)) continue;
      try {
        slot.assignment = [];
        for (const line of fs.readFileSync(csvPath, "utf8").trim().split("\n").slice(1)) {
          const parts = line.split(",");
          slot.assignment.push(parts[1] ? Number(parts[1]) : 0);
        }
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
    // One retry per duplicate, and a retry that is itself a duplicate does not
    // get another. Four attempts per seed meant a 12-seed run could grow to
    // fifty, which is mostly the same map found again: when seeds keep
    // colliding the search has run out of distinct answers, and spending
    // fifteen more minutes proving that helps nobody.
    const maxAttempts = params.seedCount * 2;
    let nextSeedNum = params.seed + params.seedCount;
    const seenKeys = new Set(); // canonical partition keys of unique legal maps

    const cores = performanceCores();
    const threads = width * workersFor(params.concurrency);
    this._append(held, null,
      `starting ${queue.length} seed${queue.length > 1 ? "s" : ""} ` +
      `(k=${params.k}, ${params.deviationMode} deviation <= ${params.maxDeviation.toLocaleString()}, ` +
      `${params.timeLimit}s each, ${width} at a time, ` +
      `${threads} solver thread${threads > 1 ? "s" : ""} on ${cores} fast core${cores > 1 ? "s" : ""})`);
    // The time limit is wall clock, and wall clock buys less work on a hot
    // machine than a cold one. On a passively cooled laptop a long run at full
    // width throttles, and the seeds that lose the race report "no legal map"
    // for a reason that is not about the map. Saying so beats leaving someone
    // to wonder why the same settings answered differently yesterday.
    if (threads >= cores && queue.length * params.timeLimit > 600) {
      this._append(held, null,
        `note: this uses every fast core for a while. On a fanless machine ` +
        `expect throttling, which costs search progress against the same ` +
        `clock — lower "at a time" if results look worse than usual.`);
    }
    this._push(held);

    let fatal = null;

    const worker = async () => {
      while (queue.length && !held.cancelled && !fatal) {
        const slot = queue.shift();
        const result = await this._runSeed(held, slot, dir);
        if (result.fatal) fatal = result.fatal;

        // Duplicate detection: if this seed produced the same map as an
        // earlier one, mark it and try another seed — unless we've already
        // spent too many attempts.
        if (slot.status === "legal" && slot.assignment) {
          const key = canonicalKey(slot.assignment);
          if (seenKeys.has(key)) {
            slot.status = "duplicate";
            this._append(held, slot.seed,
              `duplicate of an earlier map — trying another seed`);
          } else {
            seenKeys.add(key);
          }
        }

        // If we lost a seed to a duplicate and haven't hit the attempt cap,
        // queue a replacement so the user gets the variety they asked for.
        const uniqueLegal = record.seeds.filter(
          (s) => s.status === "legal"
        ).length;
        const totalDone = record.seeds.filter(
          (s) => s.status !== "queued" && s.status !== "running"
        ).length;

        if (slot.status === "duplicate" && !slot.isRetry &&
            uniqueLegal < params.seedCount &&
            totalDone < maxAttempts && !held.cancelled) {
          const newSlot = {
            seed: nextSeedNum++,
            status: "queued",
            isRetry: true,
            exitCode: null,
            elapsedMs: null,
            derived: null,
            metrics: null,
            files: {},
          };
          record.seeds.push(newSlot);
          queue.push(newSlot);
          this._push(held);
        }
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
    if (params.unit !== "counties") args.push("--unit", params.unit);
    if (params.keepCitiesWhole) args.push("--keep-cities-whole");
    if (params.nested) args.push("--nested");
    if (params.buildUpward && params.unit === "blocks") args.push("--build-upward");
    if (!params.countyLabels) args.push("--no-county-labels");
    // The ratchet tightens compactness around an existing whole-county plan.
    // Precinct runs go through bisection instead, which would ignore the flag
    // silently, so it is dropped here where the reason can be seen.
    if (params.ratchet && params.unit !== "precincts") {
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

        // A block plan has 175,199 rows and no drawable geometry, so the
        // solver also writes a precinct rollup. That is what the map and the
        // thumbnails use; the block CSV above stays the plan of record and
        // is still what the download link points at.
        const rollup = path.join(dir, `plan_${tag}_precincts.csv`);
        if (params.unit === "blocks" && fs.existsSync(rollup)) {
          slot.files.mapCsv = `/out/${held.record.id}/plan_${tag}_precincts.csv`;
        }

        // Store the assignment for duplicate detection and inline thumbnails.
        const csvPath = slot.files.mapCsv ? rollup : path.join(dir, `plan_${tag}.csv`);
        if (fs.existsSync(csvPath)) {
          try {
            slot.assignment = [];
            for (const line of fs.readFileSync(csvPath, "utf8").trim().split("\n").slice(1)) {
              const parts = line.split(",");
              slot.assignment.push(parts[1] ? Number(parts[1]) : 0);
            }
          } catch { /* fine */ }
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
  /** Redraw one county in a finished seed, keeping the rest of its map. */
  async resplit(id, seedNum, opts = {}) {
    const record = this.get(id);
    if (!record) throw new Error("no such run");
    const slot = (record.seeds || []).find((s) => s.seed === Number(seedNum));
    if (!slot) throw new Error("no such seed");
    if (!slot.files?.csv) throw new Error("that seed has no plan to redraw");

    const county = String(opts.county || "").trim();
    if (!county) throw new Error("no county given");

    const py = findPython();
    if (!py) throw new Error("no python with ortools");

    const dir = path.join(OUT_ROOT, id);
    const versions = versionsOf(slot);
    // Branch from whatever is showing: redrawing a second county after an undo
    // should build on what is on screen, not on a version the user stepped off.
    versions.length = slot.version + 1;
    const n = versions.length;
    const source = path.join(dir, path.basename(versions[slot.version].files.csv));
    const stem = `plan_resplit_${n}`;

    const args = [
      RESPLIT,
      "--plan", source,
      "--county", county,
      "--datadir", DATA_DIR,
      "--unit", opts.unit === "precincts" ? "precincts" : "blocks",
      "--seconds", String(clamp(Number(opts.seconds) || 60, 5, 600)),
      "--out", path.join(dir, `${stem}.csv`),
      "--metrics-out", path.join(dir, `${stem}.json`),
    ];
    if (opts.maxRange != null) args.push("--max-range", String(Math.max(0, Number(opts.maxRange))));
    if (opts.coarseRange != null) args.push("--coarse-range", String(Math.max(0, Number(opts.coarseRange))));
    if (opts.unit !== "precincts") args.push("--rollup-out", path.join(dir, `${stem}_precincts.csv`));

    const out = await new Promise((resolve, reject) => {
      const child = spawn(py.cmd, [...py.args, ...args], { windowsHide: true });
      let text = "";
      child.stdout.on("data", (b) => { text += b; });
      child.stderr.on("data", (b) => { text += b; });
      child.on("error", reject);
      child.on("close", (code) =>
        code === 0 ? resolve(text) : reject(new Error(text.trim().split("\n").slice(-3).join(" ") || `exit ${code}`)));
    });

    const metrics = readJson(path.join(dir, `${stem}.json`));
    if (!metrics) throw new Error("the re-split produced no metrics");
    const files = { ...versions[slot.version].files, csv: `/out/${id}/${stem}.csv` };
    const rollup = path.join(dir, `${stem}_precincts.csv`);
    if (fs.existsSync(rollup)) files.mapCsv = `/out/${id}/${stem}_precincts.csv`;
    else delete files.mapCsv;
    // The PNG and SVG belong to the plan that produced them, and that plan is
    // no longer what is on screen.
    delete files.png;
    delete files.svg;

    versions.push({
      label: `${county} redrawn`,
      county,
      files,
      metrics,
      derived: derive(metrics),
      assignment: readAssignment(files.mapCsv
        ? rollup : path.join(dir, `${stem}.csv`)),
      note: metrics.resplit || null,
    });
    applyVersion(slot, versions.length - 1);
    slot.status = metrics.max_dev <= 0.01 * metrics.ideal ? slot.status : slot.status;
    record.bestSeed = record.bestSeed ?? slot.seed;

    const held = this.live.get(id);
    if (held) this._push(held);
    else persist(record, null);
    return { record, log: out.trim().split("\n") };
  }

  /** Step through the versions a seed has accumulated. */
  step(id, seedNum, direction) {
    const record = this.get(id);
    if (!record) throw new Error("no such run");
    const slot = (record.seeds || []).find((s) => s.seed === Number(seedNum));
    if (!slot) throw new Error("no such seed");
    const versions = versionsOf(slot);
    const target = slot.version + (direction === "redo" ? 1 : -1);
    if (target < 0 || target >= versions.length) return { record, moved: false };
    applyVersion(slot, target);
    const held = this.live.get(id);
    if (held) this._push(held);
    else persist(record, null);
    return { record, moved: true };
  }
}

// --------------------------------------------------------------- re-split ---

// Redrawing one county rewrites the plan, so every version is kept and the
// seed points at one of them. Undo is then moving the pointer, not running
// anything again -- which matters because a re-split takes half a minute and
// a user who dislikes the result should not wait that long to be rid of it.
function versionsOf(slot) {
  if (!slot.versions) {
    slot.versions = [{
      label: "original",
      files: { ...slot.files },
      metrics: slot.metrics,
      derived: slot.derived,
      assignment: slot.assignment,
    }];
    slot.version = 0;
  }
  return slot.versions;
}

function applyVersion(slot, i) {
  const v = versionsOf(slot)[i];
  if (!v) return false;
  slot.files = { ...v.files };
  slot.metrics = v.metrics;
  slot.derived = v.derived;
  slot.assignment = v.assignment;
  slot.version = i;
  slot.versionLabel = v.label;
  return true;
}

function readAssignment(file) {
  try {
    const rows = fs.readFileSync(file, "utf8").trim().split("\n").slice(1);
    return rows.map((line) => {
      const parts = line.split(",");
      return parts[1] ? Number(parts[1]) : 0;
    });
  } catch {
    return null;
  }
}

// ------------------------------------------------------------ block detail ---

// The map draws precincts. A block plan is rolled up to them, so wherever a
// precinct is genuinely divided the picture is wrong -- and always wrong in
// the direction of looking tidier than the plan is. Given block outlines for
// one county, that county can be drawn as it actually is.
//
// One county at a time, because the state is 175,199 shapes and 49 MB while a
// county is a few thousand and under two.
// Gzipped once and kept. A county's outlines are 2 MB of JSON that shrink
// 5.5x, and measured in the browser the fetch was 237 ms against 25 ms to
// parse and draw it -- so the transfer was the whole cost and none of it was
// computation. Compressing on every request would trade that for CPU; these
// files never change, so it is done once.
const gzipCache = new Map();

export function blockOutlines(county) {
  if (!/^[A-Za-z' .-]+$/.test(county)) return null;
  const hit = gzipCache.get(county);
  if (hit) return hit;
  const file = path.join(DATA_DIR, "blocks", `${county}.json`);
  if (!fs.existsSync(file)) return null;
  const gz = zlib.gzipSync(fs.readFileSync(file), { level: 6 });
  gzipCache.set(county, gz);
  return gz;
}

/** That county's slice of a seed's block plan: geoid -> district. */
export function blockAssignment(id, seedNum, county) {
  const record = readRunFromDisk(id);
  if (!record) throw new Error("no such run");
  const slot = (record.seeds || []).find((s) => s.seed === Number(seedNum));
  if (!slot?.files?.csv) throw new Error("that seed has no plan");
  const planPath = path.join(OUT_ROOT, id, path.basename(slot.files.csv));
  if (!fs.existsSync(planPath)) throw new Error("the plan file is missing");

  // Which blocks belong to this county, from the table rather than by parsing
  // the geoid, so it agrees with everything else keyed on county.
  const wanted = new Set();
  const rows = fs.readFileSync(path.join(DATA_DIR, "iowa_blocks.csv"), "utf8")
    .trim().split("\n");
  for (const line of rows.slice(1)) {
    const parts = line.split(",");
    if (parts[2] === county) wanted.add(parts[0]);
  }
  if (!wanted.size) return null;

  const out = {};
  const plan = fs.readFileSync(planPath, "utf8").trim().split("\n");
  for (const line of plan.slice(1)) {
    const c = line.indexOf(",");
    const key = line.slice(0, c);
    if (!wanted.has(key)) continue;
    const rest = line.slice(c + 1);
    const end = rest.indexOf(",");
    out[key] = Number(end < 0 ? rest : rest.slice(0, end));
  }
  // A precinct-drawn plan has no block rows at all, so there is nothing finer
  // to show and the caller should keep drawing precincts.
  return Object.keys(out).length ? out : null;
}

// ----------------------------------------------------------------- export ---

// Dave's Redistricting imports a block assignment file: one row per 2020
// census block, its 15-digit GEOID against a district number. Every plan this
// program produces can be expressed that way, whatever it was drawn from --
// a county or precinct plan just gives all of its blocks the same district --
// so one exporter covers all three units and DRA always receives the finest
// description of the map that exists.
export function blockAssignmentFile(id, seedNum) {
  const record = readRunFromDisk(id) || null;
  if (!record) throw new Error("no such run");
  const slot = (record.seeds || []).find((s) => s.seed === Number(seedNum));
  if (!slot?.files?.csv) throw new Error("that seed has no plan");

  const planPath = path.join(OUT_ROOT, id, path.basename(slot.files.csv));
  if (!fs.existsSync(planPath)) throw new Error("the plan file is missing");

  const district = new Map();
  const planRows = fs.readFileSync(planPath, "utf8").trim().split("\n");
  for (const line of planRows.slice(1)) {
    const comma = line.indexOf(",");
    if (comma < 0) continue;
    const rest = line.slice(comma + 1);
    district.set(line.slice(0, comma), rest.slice(0, rest.indexOf(",")) || rest);
  }

  const blocks = fs.readFileSync(path.join(DATA_DIR, "iowa_blocks.csv"), "utf8")
    .trim().split("\n");

  // Which column of the block table the plan is keyed by is decided by trying
  // them, not by the run's parameters. A county redrawn from blocks leaves the
  // seed holding a block-keyed plan while the run still says it was drawn from
  // precincts, and trusting that produced a file with all 175,199 rows
  // unassigned.
  const sample = blocks.slice(1, 400).map((line) => line.split(","));
  let column = 0, bestHits = -1;
  for (const c of [0, 1, 2]) {
    const hits = sample.filter((parts) => district.has(parts[c])).length;
    if (hits > bestHits) { bestHits = hits; column = c; }
  }
  if (bestHits === 0) throw new Error("the plan does not key onto census blocks");
  const unit = ["blocks", "precincts", "counties"][column];
  const out = ["GEOID20,District"];
  let unassigned = 0;
  for (const line of blocks.slice(1)) {
    const parts = line.split(",");
    const d = district.get(parts[column]);
    // A block with no district would be a hole in the plan, so it is counted
    // and left out rather than written as zero, which DRA reads as a real
    // district and would draw as a gap in the map.
    if (d === undefined) { unassigned++; continue; }
    out.push(`${parts[0]},${d}`);
  }
  return { csv: out.join("\n") + "\n", rows: out.length - 1, unassigned, unit };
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
  return {
    id: rec.id,
    createdAt: rec.createdAt,
    status: rec.status,
    params: rec.params,
    bestSeed: rec.bestSeed,
    legalCount: rec.seeds?.filter((s) => s.status === "legal").length ?? 0,
    seedCount: rec.seeds?.length ?? 0,
    assignment: best?.assignment ?? null,
    best: best?.derived ?? null,
  };
}
