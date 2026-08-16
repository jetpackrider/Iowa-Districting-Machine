import { useCallback, useEffect, useMemo, useState } from "react";
import ParamsPanel from "./components/ParamsPanel.jsx";
import SeedStrip from "./components/SeedStrip.jsx";
import MapCard from "./components/MapCard.jsx";
import ResplitBar from "./components/ResplitBar.jsx";
import Metrics from "./components/Metrics.jsx";
import RatchetPanel from "./components/RatchetPanel.jsx";
import LogPane from "./components/LogPane.jsx";
import HistorySidebar from "./components/HistorySidebar.jsx";
import { cancelRun, deleteRun, getHealth, getRun, listRuns, startRun,
         resplitCounty, undoResplit, redoResplit } from "./api.js";
import { loadOutlines } from "./outlines.js";
import { duration, unitForK, outlineUnitFor, budgetFor } from "./format.js";

const DEFAULTS = {
  k: 4,
  maxDeviation: 100,
  deviationMode: "range",
  timeLimit: 300,
  bandRadius: 1,
  seed: 1,
  seedCount: 3,
  countyLabels: true,
  concurrency: 4,
  ratchet: true,
  shapePower: 3,
  proveEachRung: false,
  queen: false,
  patience: 5,
  diminishingReturns: false,
  blocks: false,
  precision: "precincts",
  // The server decides this now — it is required wherever it applies, not a
  // caller's choice — so this is only what the panel reports. Reopening an
  // older run can still drop a stale nested:false in here, and it no longer
  // changes what gets drawn.
  nested: true,
  keepCitiesWhole: false,
  allowCountySplits: false,
  buildUpward: false,
  experimental: false,
};

export default function App() {
  const [params, setParams] = useState(DEFAULTS);
  const [runId, setRunId] = useState(null);
  const [record, setRecord] = useState(null);
  const [log, setLog] = useState([]);
  const [history, setHistory] = useState([]);
  const [problems, setProblems] = useState([]);
  const [error, setError] = useState(null);
  const [selectedSeed, setSelectedSeed] = useState(null);
  const [now, setNow] = useState(Date.now());
  const [outlinesByUnit, setOutlinesByUnit] = useState({});
  const [outlineError, setOutlineError] = useState(null);
  const [picking, setPicking] = useState(false);
  const [resplitBusy, setResplitBusy] = useState(null);
  const [resplitError, setResplitError] = useState(null);
  const [resplitNote, setResplitNote] = useState(null);

  // The unit follows the district count, and so does which outline file the
  // map needs. Precinct outlines are 741 KB against 86 KB for counties, so
  // they are only fetched once something actually asks for them — either the
  // current run or a legislative run sitting in history.
  const shownUnit = outlineUnitFor(record?.params?.unit || unitForK(params.k));
  const needed = useMemo(() => {
    // Counties are always wanted: they are 86 KB, and a precinct map draws
    // county lines from the real county polygons rather than deriving them
    // from precinct borders, which come out broken where neighbouring VTDs
    // disagree about the vertices along a shared edge.
    const s = new Set([shownUnit, "counties"]);
    for (const r of history) s.add(outlineUnitFor(r.params?.unit));
    return [...s];
  }, [shownUnit, history]);

  useEffect(() => {
    for (const unit of needed) {
      if (outlinesByUnit[unit]) continue;
      loadOutlines(unit)
        .then((o) => setOutlinesByUnit((prev) => ({ ...prev, [unit]: o })))
        .catch((e) => { if (unit === shownUnit) setOutlineError(e.message); });
    }
  }, [needed, outlinesByUnit, shownUnit]);

  const outlines = outlinesByUnit[shownUnit] || null;

  const [dark, setDark] = useState(() => {
    // Dark by default: the map is the point of the screen, and district
    // colours read better against a dark ground than a white one.
    try { return localStorage.getItem("idm-theme") !== "light"; } catch { return true; }
  });

  useEffect(() => {
    document.documentElement.classList.toggle("dark", dark);
    try { localStorage.setItem("idm-theme", dark ? "dark" : "light"); } catch {}
  }, [dark]);

  const running = record?.status === "running";

  const refreshHistory = useCallback(() => {
    listRuns().then(setHistory).catch(() => {});
  }, []);

  useEffect(() => {
    getHealth()
      .then((h) => setProblems(h.problems || []))
      .catch((e) => setProblems([e.message]));
    refreshHistory();
  }, [refreshHistory]);

  // Live stdout + state. Historical runs replay their whole log, then end.
  useEffect(() => {
    if (!runId) return;
    const es = new EventSource(`/api/runs/${runId}/stream`);
    es.onmessage = (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.type === "snapshot") {
        setRecord(msg.record);
        setLog(msg.log || []);
      } else if (msg.type === "log") {
        setLog((prev) => [...prev, msg.entry]);
      } else if (msg.type === "state") {
        setRecord(msg.record);
      } else if (msg.type === "end") {
        setRecord(msg.record);
        es.close();
        refreshHistory();
      }
    };
    es.onerror = () => es.close();
    return () => es.close();
  }, [runId, refreshHistory]);

  useEffect(() => {
    if (!running) return;
    const t = setInterval(() => setNow(Date.now()), 200);
    return () => clearInterval(t);
  }, [running]);

  const onRun = async () => {
    setError(null);
    setSelectedSeed(null);
    setLog([]);
    try {
      // Last guard on the time budget. The panel raises it whenever a control
      // switches to block precision, but params also arrive by other routes —
      // reopening a run saved before this floor existed restores its old
      // 300-second limit, and re-running it would time out for that reason
      // alone and report "no legal map".
      const effective = {
        ...params,
        timeLimit: budgetFor(params.precision, params.timeLimit),
      };
      setParams(effective);
      const rec = await startRun(effective);
      setRecord(rec);
      setRunId(rec.id);
      refreshHistory();
    } catch (e) {
      setError(e.message);
    }
  };

  const onCancel = () => runId && cancelRun(runId).catch(() => {});

  const onOpenHistory = async (id) => {
    setError(null);
    setSelectedSeed(null);
    try {
      const { record: rec, log: entries } = await getRun(id);
      setRecord(rec);
      setLog(entries);
      // Bring the panel to the settings that produced this map. Without it the
      // panel keeps whatever was last typed, so opening a k=100 legislative
      // run from history leaves "Congress, k=4" selected beside a hundred-
      // district map — and pressing Generate would draw something else again.
      if (rec?.params) {
        // `unit` is derived from k, not chosen, and the server records it on
        // every run. Copying it back turned the next congressional run into a
        // block-drawn map that split counties, because a k=100 run had left
        // unit:"blocks" behind. Only settings come back.
        const { unit, ...settings } = rec.params;
        setParams((p) => ({ ...p, ...settings }));
      }
      // Paint immediately from the fetch, then attach the stream: live runs keep
      // updating, finished ones just replay and close.
      setRunId(id);
    } catch (e) {
      setError(e.message);
    }
  };

  const onDeleteHistory = async (id) => {
    await deleteRun(id).catch(() => {});
    if (record?.id === id) {
      setRecord(null);
      setRunId(null);
      setLog([]);
    }
    refreshHistory();
  };

  const shown = useMemo(() => {
    if (!record) return null;
    const seeds = record.seeds || [];
    const find = (n) => seeds.find((s) => s.seed === n);
    // User selection always wins, even mid-run as the record updates
    if (selectedSeed !== null) {
      const s = find(selectedSeed);
      if (s) return s;
    }
    return (
      (record.bestSeed !== null && find(record.bestSeed)) ||
      seeds.find((s) => s.files?.csv) ||
      seeds[0] ||
      null
    );
  }, [record, selectedSeed]);

  // Memoised: handed straight into an effect dependency, and as a fresh
  // object each render it restarted that effect every time the elapsed-time
  // timer ticked.
  const blockSource = useMemo(
    () => (record?.params?.unit === "blocks" && shown?.files?.csv
      ? { runId: record.id, seed: shown.seed } : null),
    [record?.params?.unit, record?.id, shown?.files?.csv, shown?.seed]);

  // Which counties a district boundary runs through, and so which ones there
  // is anything to redraw. The seed's stored assignment is written in the
  // outline file's own row order precisely so the two line up here.
  const splitCountyNames = useMemo(() => {
    const asg = shown?.assignment;
    const shapes = outlines?.shapes;
    if (!asg || !shapes || asg.length !== shapes.length) return [];
    const seen = new Map();
    shapes.forEach((shape, i) => {
      const county = shape.county || shape.name;
      const set = seen.get(county) || new Set();
      set.add(asg[i]);
      seen.set(county, set);
    });
    return [...seen.entries()]
      .filter(([, ds]) => ds.size > 1)
      .map(([c]) => c)
      .sort();
  }, [shown, outlines]);

  // Redrawing is only offered once the run has finished. Mid-run the seed's
  // plan is still being written, and redrawing from a file the solver is about
  // to overwrite loses one of the two either way round.
  const canResplit = !!record && record.status !== "running"
    && !!shown?.files?.csv && (record.params?.unit ?? "counties") !== "counties";

  const applyRecord = (rec) => {
    setRecord(rec);
    setHistory((h) => h.map((r) => (r.id === rec.id ? { ...r, status: rec.status } : r)));
  };

  const onPickCounty = async (county, eligible = true) => {
    if (!record || !shown || resplitBusy) return;
    if (!eligible) {
      // Stay in pick mode: they are hunting for a county to click, and
      // dropping out of it on a miss makes the tool feel broken.
      setResplitNote(null);
      setResplitError(`${county} is not divided between districts — nothing to redraw there.`);
      return;
    }
    setPicking(false);
    setResplitError(null);
    setResplitNote(null);
    setResplitBusy(county);
    try {
      const { record: rec } = await resplitCounty(record.id, {
        seed: shown.seed,
        county,
        unit: "blocks",
        // Hold the map to the spread it already has, and let the coarse pass
        // roam wider than that -- the block pass trims it back afterwards.
        // Without the wider coarse budget the good shape never gets proposed.
        maxRange: shown.derived?.range ?? undefined,
        coarseRange: Math.max(1500, (shown.derived?.range ?? 0) * 4),
        seconds: 90,
      });
      applyRecord(rec);
      const slot = rec.seeds?.find((s) => s.seed === shown.seed);
      setResplitNote(slot?.versions?.[slot.version]?.note ?? null);
    } catch (e) {
      setResplitError(e.message);
    } finally {
      setResplitBusy(null);
    }
  };

  const onStep = (fn) => async () => {
    if (!record || !shown) return;
    setResplitError(null);
    setResplitNote(null);
    try {
      const { record: rec } = await fn(record.id, shown.seed);
      applyRecord(rec);
    } catch (e) {
      setResplitError(e.message);
    }
  };

  // Dave's Redistricting takes a block assignment file: one row per census
  // block, its 15-digit 2020 GEOID against a district number. Any plan can be
  // expressed that way whatever it was drawn from, so the one export serves
  // county, precinct and block runs. The name is asked for rather than
  // generated because it becomes the map's name in DRA, where "plan_k7" says
  // nothing a week later.
  const onExportDRA = async () => {
    if (!record || !shown?.files?.csv) return;
    const k = record.params?.k ?? "?";
    const fallback = `Iowa k=${k} seed ${shown.seed}`;
    const answer = window.prompt(
      "Name this map for Dave\u2019s Redistricting:", fallback);
    if (!answer || !answer.trim()) return;
    const name = answer.trim().replace(/[/\\?%*:|"<>.]/g, "-").replace(/-+$/, "");
    try {
      const res = await fetch(`/api/runs/${record.id}/blocks.csv?seed=${shown.seed}`);
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body.error || `${res.status} ${res.statusText}`);
      }
      const blob = new Blob([await res.text()], { type: "text/csv" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = name.endsWith(".csv") ? name : `${name}.csv`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (e) {
      setError(e.message);
    }
  };

  const elapsed = record ? now - new Date(record.createdAt).getTime() : 0;

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <h1>Iowa Districting Machine</h1>
          <p>
            {shownUnit === "precincts"
              ? "Legal state legislative maps from precincts"
              : "Legal congressional maps from whole counties"}{" "}
            · Iowa Code ch. 42 · rook contiguity · no political data
          </p>
        </div>
        <div className="status">
          {/* Experimental options are hidden by default. They are research
              switches — build_upward cannot reach a legal map on its own —
              and a panel that offers them beside the real settings invites
              someone to turn one on and wonder why the map broke. */}
          <button
            type="button"
            className={`lab-toggle${params.experimental ? " is-on" : ""}`}
            onClick={() => setParams((p) => ({ ...p, experimental: !p.experimental }))}
            title={params.experimental
              ? "Hide experimental options"
              : "Show experimental options. These are research switches: they can produce maps that are not legal."}
          >
            lab
          </button>
          <button
            type="button"
            className="theme-toggle"
            onClick={() => setDark((d) => !d)}
            title="Toggle light/dark"
          >
            {dark ? "☀" : "☾"}
          </button>
          {record ? (
            <>
              <span className={`tag tag-${record.status}`}>{record.status}</span>
              {running ? <span className="elapsed">{duration(elapsed)}</span> : null}
            </>
          ) : (
            <span className="tag tag-idle">idle</span>
          )}
        </div>
      </header>

      {problems.length > 0 ? (
        <div className="alert alert-bad banner">
          <strong>Environment problem.</strong>
          <ul>
            {problems.map((p) => (
              <li key={p}>{p}</li>
            ))}
          </ul>
        </div>
      ) : null}

      <main className="layout">
        <ParamsPanel
          params={params}
          setParams={setParams}
          onRun={onRun}
          onCancel={onCancel}
          running={running}
        />

        <div className="results">
          {error ? <div className="alert alert-bad">{error}</div> : null}
          {outlineError ? <div className="alert alert-bad">{outlineError}</div> : null}
          {record?.error ? (
            <div className="alert alert-bad">
              <pre>{record.error}</pre>
            </div>
          ) : null}

          <SeedStrip record={record} selectedSeed={shown?.seed ?? null} onSelect={setSelectedSeed} />
          <MapCard
            record={record}
            seed={shown}
            countyLabels={params.countyLabels}
            outlines={outlines}
            countyOutlines={outlinesByUnit.counties || null}
            blockSource={blockSource}
            onExportDRA={record && record.status !== "running" && shown?.files?.csv
              ? onExportDRA : null}
            resplit={canResplit ? {
              picking,
              busyCounty: resplitBusy,
              onPick: onPickCounty,
              splitCounties: splitCountyNames,
              bar: (
                <ResplitBar
                  record={record}
                  seed={shown}
                  assignment={null}
                  outlines={outlines}
                  splitCounties={splitCountyNames}
                  busy={resplitBusy}
                  error={resplitError}
                  note={resplitNote}
                  picking={picking}
                  setPicking={setPicking}
                  onUndo={onStep(undoResplit)}
                  onRedo={onStep(redoResplit)}
                />
              ),
            } : null}
          />
          <Metrics seed={shown} unit={record?.params?.unit} />
          <RatchetPanel seed={shown} />
          <LogPane log={log} running={running} />
        </div>

        <HistorySidebar
          runs={history}
          currentId={record?.id ?? null}
          onOpen={onOpenHistory}
          onDelete={onDeleteHistory}
          outlinesByUnit={outlinesByUnit}
        />
      </main>
    </div>
  );
}
