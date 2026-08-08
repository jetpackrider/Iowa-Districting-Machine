import { IOWA_TOTAL, preflight, int } from "../format.js";

function shapeLabel(p) {
  if (p <= 1.5) return "every district evenly";
  if (p <= 4) return "balanced";
  if (p <= 9) return "mostly the worst district";
  return "the worst district only";
}

function Field({ label, hint, tooltip, children }) {
  return (
    <label className="field" title={tooltip}>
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

      <Field
        label="Districts (k)"
        hint={`ideal population ${int(ideal)} per district`}
        tooltip="How many congressional districts to draw. Iowa currently has 4. Each district must have roughly equal population."
      >
        <input type="number" min="1" max="99" value={params.k} onChange={set("k")} />
      </Field>

      <Field
        label="Max deviation (people)"
        hint={`Iowa's statutory 1% ceiling at k=${k} is ${int(onePct)}`}
        tooltip="The largest allowed population difference between districts. 100 means no district can be more than 100 people apart from any other. Iowa law allows up to 1% of the ideal (about 7,976 at k=4)."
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
        tooltip='"Range" means the difference between the biggest and smallest district. "Deviation from ideal" means how far any single district is from the target population.'
      >
        <select value={params.deviationMode} onChange={set("deviationMode")}>
          <option value="range">Range (max − min)</option>
          <option value="ideal">Deviation from ideal</option>
        </select>
      </Field>

      <div className="row-2">
        <Field
          label="Patience"
          hint="stops early if stalled"
          tooltip="How many attempts in a row can fail to improve the best map before the search gives up. Lower is faster but may miss good maps; higher is more thorough."
        >
          <input
            type="number"
            min="1"
            max="20"
            value={params.patience}
            onChange={set("patience")}
          />
        </Field>
        <Field
          label="Max time (s)"
          hint="safety ceiling"
          tooltip="A hard limit so the search can never run forever. The search normally stops well before this via the patience setting."
        >
          <input
            type="number"
            min="30"
            max="1800"
            step="30"
            value={params.timeLimit}
            onChange={set("timeLimit")}
          />
        </Field>
      </div>

      <Field
        label="Band radius"
        hint="CP-SAT repair width"
        tooltip="How many counties deep the exact solver can reach when fixing district boundaries. Higher is slower but more thorough. 1 is usually enough."
      >
        <input
          type="number"
          min="1"
          max="4"
          value={params.bandRadius}
          onChange={set("bandRadius")}
        />
      </Field>

      <label
        className="check"
        title="Stop even earlier if improvements become tiny — the search has hit the point of diminishing returns and there is little to gain from waiting."
      >
        <input
          type="checkbox"
          checked={params.diminishingReturns}
          onChange={set("diminishingReturns")}
        />
        <span>Stop on diminishing returns</span>
      </label>

      <label
        className="check"
        title="Use accumulated memory to pre-merge counties that tend to land in the same district, for faster seeding. Off by default because it reduces map diversity — the memory builds up regardless, this only controls whether it is used. Turn on when you want one good map fast; leave off when comparing seeds."
      >
        <input type="checkbox" checked={params.blocks} onChange={set("blocks")} />
        <span>Use block memory (faster, less diverse)</span>
      </label>

      <div className="row-2">
        <Field
          label="First seed"
          tooltip="Starting point for the random search. The same seed always produces the same map. Change this to get a different map."
        >
          <input type="number" min="0" value={params.seed} onChange={set("seed")} />
        </Field>
        <Field
          label="Seeds to try"
          tooltip="How many independent searches to run. More seeds = more chances of finding a compact map. They run in parallel."
        >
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
          compactness. This is the reroll, automated.
        </p>
      ) : null}

      <div className="divider" />

      <label className="check" title="After finding a legal map, automatically improve its shape by tightening compactness step by step. Slower but produces tidier, more defensible districts.">
        <input type="checkbox" checked={params.ratchet} onChange={set("ratchet")} />
        <span>Compactness ratchet</span>
      </label>

      {params.ratchet ? (
        <div className="sub-block">
          <p className="note">
            Confirms a legal map is possible first, then tightens compactness over widening
            boundary neighborhoods, and proves the result can't be bettered along its boundary.
          </p>

          <Field
            label={`Optimise for: ${shapeLabel(Number(params.shapePower))}`}
            hint="Low tidies every district; high fixes the worst one."
            tooltip="Where to focus shape improvement. 'Whole plan' makes every district a bit rounder. 'Worst district' spends the entire budget on the ugliest shape, which matters because Iowa law judges districts individually."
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

          <label
            className="check"
            title="Prove each step is optimal before moving to the next. Much slower — one extra solve per step — but guarantees nothing is missed."
          >
            <input
              type="checkbox"
              checked={params.proveEachRung}
              onChange={set("proveEachRung")}
            />
            <span>Prove each radius before widening</span>
          </label>
          {params.proveEachRung ? (
            <p className="note note-warn">
              Each step is fully exhausted before widening. Expect minutes rather than seconds.
            </p>
          ) : null}
        </div>
      ) : null}

      <Field
        label="Parallel processes"
        hint="CP-SAT threads are split across these"
        tooltip="How many searches to run at once. Each uses one CPU core. If your computer has 8 cores and you run 4 seeds, each seed gets 2 cores."
      >
        <input
          type="number"
          min="1"
          max="8"
          value={params.concurrency}
          onChange={set("concurrency")}
        />
      </Field>

      <label
        className="check"
        title="Show county names on the map. Turn off for a cleaner look."
      >
        <input type="checkbox" checked={params.countyLabels} onChange={set("countyLabels")} />
        <span>Label counties on the map</span>
      </label>

      <label
        className="check"
        title="Count counties that touch only at a corner as connected. Iowa law says they aren't, so maps made this way aren't strictly legal. But this unlocks options when you have many districts."
      >
        <input type="checkbox" checked={params.queen} onChange={set("queen")} />
        <span>Allow corner contiguity</span>
      </label>
      {params.queen ? (
        <p className="note note-warn">
          Counties meeting only at a corner will count as contiguous. Iowa Code §42.4(2) says they
          don't, so the resulting maps are not strictly legal — but this unlocks configurations that
          rook contiguity forbids, which matters at high district counts.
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
        Runs entirely on this machine: Python and OR-Tools. No network calls, no data sent
        anywhere.
      </p>
    </form>
  );
}
