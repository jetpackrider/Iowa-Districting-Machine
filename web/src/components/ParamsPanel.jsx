import { IOWA_TOTAL, preflight, int } from "../format.js";

// The power-mean exponent is not self-explanatory; say what it does instead.
function shapeLabel(p) {
  if (p <= 1.5) return "every district evenly";
  if (p <= 4) return "balanced";
  if (p <= 9) return "mostly the worst district";
  return "the worst district only";
}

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

      <div className="divider" />

      <label className="check">
        <input type="checkbox" checked={params.ratchet} onChange={set("ratchet")} />
        <span>Compactness ratchet</span>
      </label>

      {params.ratchet ? (
        <div className="sub-block">
          <p className="note">
            Confirms a legal map is possible first — escalating to an exact solver if the quick
            search finds nothing — then tightens a compactness cap rung by rung until it stops
            improving, and proves the result can't be bettered along its boundary.
          </p>

          <Field
            label={`Optimise for: ${shapeLabel(Number(params.shapePower))}`}
            hint="Power mean over per-district Polsby-Popper. Low tidies every district a little; high spends everything on the worst one."
          >
            <input
              type="range"
              min="1"
              max="16"
              step="0.5"
              value={params.shapePower}
              onChange={set("shapePower")}
            />
          </Field>
          <div className="slider-ends">
            <span>whole plan</span>
            <span className="slider-value">p = {Number(params.shapePower).toFixed(1)}</span>
            <span>worst district</span>
          </div>

          <label className="check">
            <input
              type="checkbox"
              checked={params.proveEachRung}
              onChange={set("proveEachRung")}
            />
            <span>Prove each radius before widening</span>
          </label>
          {params.proveEachRung ? (
            <p className="note note-warn">
              A rung that runs out of time is retried rather than skipped, so the band only widens
              once the current radius is provably exhausted. Stronger guarantee at every step;
              expect the run to take minutes rather than seconds.
            </p>
          ) : null}
        </div>
      ) : null}

      <Field label="Parallel processes" hint="CP-SAT threads are split across these">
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

      <label className="check">
        <input type="checkbox" checked={params.queen} onChange={set("queen")} />
        <span>Allow corner contiguity</span>
      </label>
      {params.queen ? (
        <p className="note note-warn">
          Counties meeting only at a corner will count as contiguous. Iowa Code
          §42.4(2) says they don't, so the resulting maps are not strictly legal —
          but this unlocks configurations that rook contiguity forbids, which
          matters at high district counts.
        </p>
      ) : null}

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
