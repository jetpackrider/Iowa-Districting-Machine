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
import { duration } from "./format.js";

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
  const [outlines, setOutlines] = useState(null);

  useEffect(() => {
    loadOutlines().then(setOutlines).catch(() => {});
  }, []);

  const [dark, setDark] = useState(() => {
    try { return localStorage.getItem("idm-theme") === "dark"; } catch { return false; }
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
      const rec = await startRun(params);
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
            Legal congressional maps from whole counties · Iowa Code ch. 42 · rook contiguity · no
            political data
          </p>
        </div>
        <div className="status">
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
          {record?.error ? (
            <div className="alert alert-bad">
              <pre>{record.error}</pre>
            </div>
          ) : null}

          <SeedStrip record={record} selectedSeed={shown?.seed ?? null} onSelect={setSelectedSeed} />
          <MapCard record={record} seed={shown} countyLabels={params.countyLabels} />
          <Metrics seed={shown} />
          <RatchetPanel seed={shown} />
          <LogPane log={log} running={running} />
        </div>

        <HistorySidebar
          runs={history}
          currentId={record?.id ?? null}
          onOpen={onOpenHistory}
          onDelete={onDeleteHistory}
          outlines={outlines}
        />
      </main>
    </div>
  );
}
