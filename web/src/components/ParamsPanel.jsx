import { IOWA_TOTAL, preflight, int } from "../format.js";

function Field({ label, hint, children }) {
  return (
    <label className="field">
      <span className="field-label">{label}</span>
      {children}
      {hint ? <span className="field-hint">{hint}</span> : null}
    </label>
  );
}

export default function ParamsPanel({ params, setParams, onRun, onCancel, running }) {
  const set = (key) => (e) =>
    setParams((p) => ({
      ...p,
      [key]: e.target.type === "checkbox" ? e.target.checked : e.target.value,
    }));

  const k = Number(params.k) || 1;
  const ideal = IOWA_TOTAL / k;
  const onePct = Math.floor(0.01 * ideal);
  const pf = preflight(k, Number(params.maxDeviation) || 0, params.deviationMode);
  const seeds = Number(params.seedCount) || 1;

  const preset = (patch) => () => setParams((p) => ({ ...p, ...patch }));

  return (
    <form
      className="panel params"
      onSubmit={(e) => {
        e.preventDefault();
        if (!running && pf.ok) onRun();
      }}
    >
      <h2 className="panel-title">Parameters</h2>

      <Field label="Districts (k)" hint={`ideal population ${int(ideal)} per district`}>
        <input type="number" min="1" max="99" value={params.k} onChange={set("k")} />
      </Field>

      <Field
        label="Max deviation (people)"
        hint={`Iowa's statutory 1% ceiling at k=${k} is ${int(onePct)}`}
      >
        <input
          type="number"
          min="0"
          step="1"
          value={params.maxDeviation}
          onChange={set("maxDeviation")}
        />
      </Field>

      <div className="presets">
        <button type="button" onClick={preset({ maxDeviation: 100, deviationMode: "range" })}>
          Tight (100)
        </button>
        <button type="button" onClick={preset({ maxDeviation: onePct, deviationMode: "range" })}>
          Iowa 1% rule
        </button>
      </div>

      <Field
        label="Deviation measured as"
        hint={
          params.deviationMode === "range"
            ? "largest district minus smallest"
            : "largest departure from ideal"
        }
      >
        <select value={params.deviationMode} onChange={set("deviationMode")}>
          <option value="range">Range (max − min)</option>
          <option value="ideal">Deviation from ideal</option>
        </select>
      </Field>

      <div className="row-2">
        <Field label="Time limit (s)" hint="per seed">
          <input
            type="number"
            min="5"
            max="900"
            step="5"
            value={params.timeLimit}
            onChange={set("timeLimit")}
          />
        </Field>
        <Field label="Band radius" hint="CP-SAT repair width">
          <input
            type="number"
            min="1"
            max="4"
            value={params.bandRadius}
            onChange={set("bandRadius")}
          />
        </Field>
      </div>

      <div className="row-2">
        <Field label="First seed">
          <input type="number" min="0" value={params.seed} onChange={set("seed")} />
        </Field>
        <Field label="Seeds to try">
          <input
            type="number"
            min="1"
            max="12"
            value={params.seedCount}
            onChange={set("seedCount")}
          />
        </Field>
      </div>

      {seeds > 1 ? (
        <p className="note">
          Runs seeds <strong>{Number(params.seed) || 0}</strong>–
          <strong>{(Number(params.seed) || 0) + seeds - 1}</strong> and ranks every legal map by
          Polsby-Popper, then Reock. This is the compactness reroll, automated.
        </p>
      ) : null}

      <Field label="Parallel processes" hint="CP-SAT runs single-threaded; 8 cores available">
        <input
          type="number"
          min="1"
          max="8"
          value={params.concurrency}
          onChange={set("concurrency")}
        />
      </Field>

      <label className="check">
        <input type="checkbox" checked={params.countyLabels} onChange={set("countyLabels")} />
        <span>Label counties on the map</span>
      </label>

      {!pf.ok ? <p className="alert alert-bad">{pf.message}</p> : null}

      <div className="actions">
        {running ? (
          <button type="button" className="btn btn-stop" onClick={onCancel}>
            Stop run
          </button>
        ) : (
          <button type="submit" className="btn btn-go" disabled={!pf.ok}>
            {seeds > 1 ? `Generate ${seeds} maps` : "Generate map"}
          </button>
        )}
      </div>

      <p className="footnote">
        Runs entirely on this machine: Python, OR-Tools and matplotlib. No network calls.
      </p>
    </form>
  );
}
