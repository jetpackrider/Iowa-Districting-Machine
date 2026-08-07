import { dec, int } from "../format.js";

const FEASIBILITY = {
  feasible: { tone: "good", label: "Legal map exists" },
  infeasible: { tone: "bad", label: "Proven impossible" },
  unknown: { tone: "warn", label: "Undecided" },
};

const PROOF = {
  optimal: { tone: "good", label: "Band-optimal" },
  improved: { tone: "good", label: "Proof found a better map" },
  unknown: { tone: "warn", label: "Not proven" },
};

const RUNG = {
  improved: { tone: "chip-good", icon: "✓", label: "improved" },
  optimal: { tone: "chip-muted", icon: "=", label: "optimal here" },
  "no gain": { tone: "chip-muted", icon: "–", label: "no gain" },
  timeout: { tone: "chip-warn", icon: "?", label: "timed out" },
};

// Older runs predate the status field; derive it from what they do have.
function status(x) {
  if (x.status && RUNG[x.status]) return x.status;
  if (x.accepted) return "improved";
  if (x.verdict === "optimal") return "optimal";
  return x.verdict === "improved" ? "no gain" : "timeout";
}

export default function RatchetPanel({ seed }) {
  const r = seed?.metrics?.ratchet;
  if (!r) return null;

  const feas = FEASIBILITY[r.feasibility?.verdict] ?? FEASIBILITY.unknown;
  const proof = r.proof ? PROOF[r.proof.verdict] ?? PROOF.unknown : null;
  const accepted = r.rungs.filter((x) => x.accepted).length;
  const gain =
    r.start_cost && r.final_cost ? (1 - r.final_cost / r.start_cost) * 100 : 0;

  return (
    <section className="panel">
      <div className="panel-head">
        <h2 className="panel-title">Ratchet</h2>
        <span className="panel-meta">
          power {dec(r.power, 1)} · {accepted} of {r.rungs.length} rungs improved
        </span>
      </div>

      <div className="verdicts">
        <div className={`verdict verdict-${feas.tone}`}>
          <span className="verdict-head">
            Phase 1 · Feasibility
            {r.feasibility?.proved ? <em className="proved">proved</em> : null}
          </span>
          <strong>{feas.label}</strong>
          <p>{r.feasibility?.message}</p>
        </div>
        {proof ? (
          <div className={`verdict verdict-${proof.tone}`}>
            <span className="verdict-head">Phase 3 · Optimality</span>
            <strong>{proof.label}</strong>
            <p>{r.proof.message}</p>
          </div>
        ) : null}
      </div>

      {r.rungs.length ? (
        <>
          <div className="ladder-summary">
            Shape cost <b>{dec(r.start_cost, 4)}</b> → <b>{dec(r.final_cost, 4)}</b>
            {gain > 0.005 ? <span className="gain"> ({dec(gain, 1)}% tighter)</span> : null}
          </div>
          <table className="districts ladder">
            <thead>
              <tr>
                <th>Rung</th>
                <th className="num">Band radius</th>
                <th className="num">Shape cost</th>
                <th className="num">Worst PP</th>
                <th className="num">Perimeter</th>
                <th className="num">Range</th>
                <th>Result</th>
              </tr>
            </thead>
            <tbody>
              {r.rungs.map((x) => (
                <tr key={x.rung} className={x.accepted ? "rung-ok" : "rung-no"}>
                  <td className="num">{x.rung}</td>
                  <td className="num">{x.radius ?? "—"}</td>
                  <td className="num">{dec(x.cost, 4)}</td>
                  <td className="num">{dec(x.min_pp)}</td>
                  <td className="num">{int(x.perimeter_km)}</td>
                  <td className="num">{int(x.range)}</td>
                  <td>
                    <span className={`chip ${RUNG[status(x)].tone}`} title={x.message || ""}>
                      <i aria-hidden="true">{RUNG[status(x)].icon}</i>
                      {RUNG[status(x)].label}
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="table-note">
            Shape cost is a power mean of 1/Polsby-Popper across districts; lower is more compact.
            Each rung hands the counties within its band radius to CP-SAT and takes the exact
            optimum. <b>Optimal here</b> means that radius is exhausted, so the next rung widens
            the band — the neighbourhood grows and the standard gets stricter.
          </p>
        </>
      ) : (
        <p className="table-note">No rungs ran — the budget went to establishing feasibility.</p>
      )}
    </section>
  );
}
