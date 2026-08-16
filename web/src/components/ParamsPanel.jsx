import { IOWA_TOTAL, preflight, int, unitForK, COUNTY_LIMIT, budgetFor } from "../format.js";

// Iowa's three real districting jobs. Picking one sets the district count and
// a legal tolerance together, because the two are not independent: the 1%
// ceiling is a percentage of an ideal that k determines.
//
// Each mode also names its own precision. Only State House used to, so the
// other two inherited whatever was left behind: picking State House and then
// State Senate ran on 175,199 blocks while the panel and the history entries
// both said precincts. These are starting values, not locks -- the Precision
// dropdown still overrides whichever mode you came from.
const MODES = [
  {
    id: "congress", label: "Congress", k: 4, timeLimit: 300,
    precision: "precincts",
    blurb: "4 US House districts from whole counties",
  },
  {
    id: "senate", label: "State Senate", k: 50, timeLimit: 300,
    precision: "precincts",
    blurb: "50 districts, drawn from precincts",
  },
  {
    // Blocks, not precincts. A House district holds 31,904 people and a
    // senate district must halve into two of them; at precinct resolution
    // that repeatedly has no contiguous half near the window, and nesting
    // fails outright however many senate maps are tried.
    id: "house", label: "State House", k: 100, precision: "blocks",
    timeLimit: 900,
    blurb: "100 districts, two per Senate district, drawn from census blocks",
  },
];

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
  const unit = unitForK(k);
  const precinct = unit === "precincts";
  const pf = preflight(k, Number(params.maxDeviation) || 0, params.deviationMode, unit);
  const seeds = Number(params.seedCount) || 1;

  const preset = (patch) => () => setParams((p) => ({ ...p, ...patch }));
  // Choosing a job sets its district count and the matching 1% ceiling at
  // once, so the panel never sits in a state that is legal for neither.
  const chooseMode = (m) => () =>
    setParams((p) => ({
      ...p,
      k: m.k,
      maxDeviation: Math.floor(0.01 * (IOWA_TOTAL / m.k)),
      deviationMode: "range",
      // Each job needs a different budget, and the wrong one reads as
      // failure. The State House senate pass alone takes 190-240 seconds
      // over 175,199 blocks, so a 300-second limit put it on a knife edge:
      // the same settings succeeded or reported "no legal map" depending on
      // the seed. Congressional maps finish in seconds and do not need this.
      timeLimit: budgetFor(m.precision ?? p.precision, m.timeLimit ?? p.timeLimit),
      ...(m.precision ? { precision: m.precision } : {}),
      // Cities are only visible at block precision, so a mode that drops back
      // to precincts drops the option that depends on them.
      ...(m.id === "congress" ? { keepCitiesWhole: false } : {}),
    }));
  const activeMode = MODES.find((m) => m.k === k)?.id ?? null;

  return (
    <form
      className="panel params"
      onSubmit={(e) => {
        e.preventDefault();
        if (!running && pf.ok) onRun();
      }}
    >
      <h2 className="panel-title">Parameters</h2>

      <div className="modes" role="group" aria-label="What to draw">
        {MODES.map((m) => (
          <button
            key={m.id}
            type="button"
            className={`mode${activeMode === m.id ? " is-active" : ""}`}
            onClick={chooseMode(m)}
            title={m.blurb}
          >
            <span className="mode-label">{m.label}</span>
            <span className="mode-k">k = {m.k}</span>
          </button>
        ))}
      </div>

      <Field
        label="Districts (k)"
        hint={`ideal population ${int(ideal)} per district`}
        tooltip="How many districts to draw. Iowa has 4 US House seats, 50 state Senate seats and 100 state House seats. Every district must hold roughly the same number of people."
      >
        <input
          type="number" min="1" max="100" value={params.k}
          onChange={(e) =>
            setParams((p) => {
              const nk = Number.parseInt(e.target.value, 10);
              if (!Number.isFinite(nk) || nk <= COUNTY_LIMIT) {
                return { ...p, k: e.target.value };
              }
              // Above six districts the map is legislative, and 100 people is
              // a target the statute does not ask for: §42.4(1) allows 1% of
              // ideal, which at k=100 is 319 against 100. Chasing the tighter
              // number costs search time that buys nothing legal, so the
              // ceiling follows k. Anyone who wants tighter can type it.
              return { ...p, k: e.target.value,
                       maxDeviation: Math.floor(0.01 * (IOWA_TOTAL / nk)) };
            })
          }
        />
      </Field>

      {/* The unit is not a setting. Above six districts Polk County alone
          outgrows a district, so whole-county maps stop existing and the
          program has to draw from precincts. Saying so here is what keeps
          "impossible" from looking like a bug. */}
      <div className={`unit-note${precinct ? " is-precinct" : ""}`}>
        {precinct ? (
          <>
            <strong>
              Drawing from {params.precision === "blocks" ? "census blocks" : "precincts"}.
            </strong>{" "}
            Above {COUNTY_LIMIT} districts no whole-county map exists — Polk
            County alone is bigger than one district — so counties get split,
            as Iowa law allows for legislative districts. Drawn by recursive
            bisection.
          </>
        ) : (
          <>
            <strong>Drawing from whole counties.</strong> All 99 stay intact, as
            the Iowa Constitution requires for congressional districts.
          </>
        )}
      </div>

      {/* Legislative maps satisfy the statute's arithmetic but not its
          judgement, and the difference is worth stating plainly rather than
          letting a "LEGAL MAP FOUND" banner imply more than it means. */}
      {precinct ? (
        <div className="unit-note is-caution">
          <strong>These maps would not be adopted as drawn.</strong> They meet
          the population, contiguity and compactness tests in Iowa Code §42.4,
          but they divide far more counties than a real plan does — the statute
          asks for as few divided counties and cities "as possible", and this
          program has no way to know when it has reached that point.
          <details>
            <summary>How Iowa actually does it</summary>
            The Legislative Services Agency draws these by hand in mapping
            software, building districts up from whole counties and splitting
            one only when the population will not balance otherwise. A person
            can see that a county is nearly whole and nudge a boundary two
            blocks to finish it; the program cannot, because "nearly whole"
            is not something it can measure against the alternatives. The
            resulting plan then goes to the legislature, which may reject it
            twice before the Supreme Court steps in. Every stage of that is
            human judgement about communities the data does not describe.
          </details>
        </div>
      ) : null}

      {!precinct ? (
        <>
          <label
            className="check"
            title="Congressional districts must be built from whole counties — the Iowa Constitution does not allow splitting them — so this is off and should stay off for any map you mean to take seriously. It exists because the arithmetic is worth being able to look at: at six districts or fewer, what does allowing a split buy?"
          >
            <input
              type="checkbox"
              checked={!!params.allowCountySplits}
              onChange={set("allowCountySplits")}
            />
            <span>Allow county splits <em>(not legal here)</em></span>
          </label>
          {params.allowCountySplits ? (
            <p className="note note-warn">
              A congressional map that divides a county is not one Iowa could
              adopt. This draws from {params.precision === "blocks" ? "census blocks" : "precincts"} instead
              of whole counties.
            </p>
          ) : null}
        </>
      ) : null}

      {precinct ? (
        <>
          {/* Not a choice. Art. III §35 requires each senate district to be
              exactly two house districts, so a k=100 map without nesting is
              not a lesser Iowa House map — it is not one at all. It is also
              what makes the search work: nested, k=100 lands in 300 seconds;
              unnested it dies at bisection depth 4 whatever the budget. As a
              checkbox it could be turned off, or silently inherited as off
              from a run reopened out of history, and the failure that
              followed looked like the map was impossible. */}
          {k % 2 === 0 ? (
            <p className="note">
              Districts are drawn in nested pairs: the {k / 2} senate districts
              first, then each halved. Iowa Const. art. III §35 requires every
              senate district to be exactly two house districts.
            </p>
          ) : (
            <p className="note note-warn">
              Nesting needs an even number of districts, so {k} is drawn
              without it. Iowa Const. art. III §35 requires each senate
              district to be exactly two house districts, which {k} cannot
              form — this map would not line up with any senate map.
            </p>
          )}

          {params.experimental ? (
            <>
              <label
                className="check"
                title="Builds districts up from whole counties, the way Iowa's Legislative Services Agency does, instead of splitting the state downward. It divides far fewer counties — around 15 rather than 49 — but it does not reach a legal map on its own: roughly 25 districts end up outside the population window and would need fixing by hand. Turn it on to see how few counties a plan could divide, not to draw one you intend to use."
              >
                <input
                  type="checkbox"
                  checked={params.buildUpward}
                  onChange={(e) =>
                    setParams((p) => ({
                      ...p,
                      buildUpward: e.target.checked,
                      ...(e.target.checked
                        ? { precision: "blocks",
                            timeLimit: budgetFor("blocks", p.timeLimit) }
                        : {}),
                    }))
                  }
                />
                <span>Build from counties <em>(experimental)</em></span>
              </label>
              {params.buildUpward ? (
                <p className="note note-warn">
                  This will not produce a legal map. It divides about 15
                  counties instead of 49, but leaves roughly 25 districts
                  outside the population window.
                </p>
              ) : null}
            </>
          ) : null}

          <label
            className="check"
            title="Iowa Code 42.4(3) says as few counties and cities as possible should be divided between districts. This tries to keep every city that fits inside one district whole. A city bigger than a district must still be split — Des Moines has 214,133 people and cannot fit in one. If holding every city whole leaves no legal map, the program falls back to splitting as few as it can and tells you. Needs census block precision, since only blocks know where city limits are."
          >
            {/* Ticking this switches to blocks rather than sitting disabled
                until the user works out why. City limits are only known to
                the block table, so the option and the precision are one
                choice, not two. */}
            <input
              type="checkbox"
              checked={params.keepCitiesWhole}
              onChange={(e) =>
                setParams((p) => ({
                  ...p,
                  keepCitiesWhole: e.target.checked,
                  precision: e.target.checked ? "blocks" : p.precision,
                  timeLimit: budgetFor(
                    e.target.checked ? "blocks" : p.precision, p.timeLimit),
                }))
              }
            />
            <span>Keep cities whole where possible</span>
          </label>
          {params.keepCitiesWhole ? (
            <p className="note">
              At census block precision this holds every city that fits in one
              district whole. At precinct precision it holds whole the city
              holding the majority of each precinct\u2019s people, which keeps
              most of a city together but cannot follow a city limit exactly.
            </p>
          ) : null}
        </>
      ) : null}

      {precinct ? (
        <Field
          label="Precision"
          hint={
            params.precision === "blocks"
              ? "175,199 blocks · ~18 people each · tightest maps"
              : "2,536 precincts · ~1,258 people each · faster to load"
          }
          tooltip="What the map is built out of. Precincts are the normal voting units. Census blocks are much smaller, so districts can be balanced far more precisely — at k=100 blocks reach a 67-person spread where precincts stall around 315 — but the map is then shown at precinct resolution, since 175,199 shapes cannot be drawn in a browser. Iowa's own Legislative Services Agency draws from blocks."
        >
          <select
            value={params.precision}
            onChange={(e) =>
              setParams((p) => ({
                ...p,
                precision: e.target.value,
                keepCitiesWhole: p.keepCitiesWhole,
                timeLimit: budgetFor(e.target.value, p.timeLimit),
              }))
            }
          >
            <option value="precincts">Precincts (2,536)</option>
            <option value="blocks">Census blocks (175,199)</option>
          </select>
        </Field>
      ) : null}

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
        {/* "Tight (100)" is offered only where it is cheap. On a legislative
            map it asks for a precision the statute does not require and the
            search pays for in time it could have spent on shape. */}
        {precinct ? null : (
          <button type="button" onClick={preset({ maxDeviation: 100, deviationMode: "range" })}>
            Tight (100)
          </button>
        )}
        <button type="button" onClick={preset({ maxDeviation: onePct, deviationMode: "range" })}>
          Iowa 1% rule{precinct ? ` (${int(onePct)})` : ""}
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
        hint="how deep the exact solver reaches"
        tooltip={`How far in from a district boundary the exact solver may redraw, counted in ${precinct ? "precincts or blocks" : "counties"}. Higher is slower but more thorough. 1 is usually enough; legislative maps use at least 2, since a seam needs a ring on either side to have anything to trade.`}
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

      {precinct ? null : (
        <label
          className="check"
          title="Use accumulated memory to pre-merge counties that tend to land in the same district, for faster seeding. Off by default because it reduces map diversity — the memory builds up regardless, this only controls whether it is used. Turn on when you want one good map fast; leave off when comparing seeds."
        >
          <input type="checkbox" checked={params.blocks} onChange={set("blocks")} />
          <span>Use block memory (faster, less diverse)</span>
        </label>
      )}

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

      {/* The ratchet tightens compactness around an existing whole-county
          plan. Precinct maps are drawn by bisection, which does not have the
          rungs it works on, so the control is hidden rather than left to be
          ticked and silently ignored. */}
      {precinct ? (
        <p className="note">
          The compactness ratchet and corner contiguity apply to whole-county
          maps only. Precinct maps are drawn by recursive bisection, which
          keeps cuts on county lines where the population allows.
        </p>
      ) : (
      <label className="check" title="After finding a legal map, automatically improve its shape by tightening compactness step by step. Slower but produces tidier, more defensible districts.">
        <input type="checkbox" checked={params.ratchet} onChange={set("ratchet")} />
        <span>Compactness ratchet</span>
      </label>
      )}

      {params.ratchet && !precinct ? (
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
        title="Show county names on the map. The Aa button on the map itself hides and shows them too, without redrawing anything."
      >
        <input type="checkbox" checked={params.countyLabels} onChange={set("countyLabels")} />
        <span>Label counties on the map</span>
      </label>

      {precinct ? null : (
        <label
          className="check"
          title="Count counties that touch only at a corner as connected. Iowa law says they aren't, so maps made this way aren't strictly legal. But this unlocks options when you have many districts."
        >
          <input type="checkbox" checked={params.queen} onChange={set("queen")} />
          <span>Allow corner contiguity</span>
        </label>
      )}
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
