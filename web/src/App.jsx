import { useCallback, useEffect, useMemo, useState } from "react";
import ParamsPanel from "./components/ParamsPanel.jsx";
import SeedStrip from "./components/SeedStrip.jsx";
import MapCard from "./components/MapCard.jsx";
import Metrics from "./components/Metrics.jsx";
import RatchetPanel from "./components/RatchetPanel.jsx";
import LogPane from "./components/LogPane.jsx";
import HistorySidebar from "./components/HistorySidebar.jsx";
import { cancelRun, deleteRun, getHealth, getRun, listRuns, startRun } from "./api.js";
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
        setParams((p) => ({ ...p, ...rec.params }));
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
