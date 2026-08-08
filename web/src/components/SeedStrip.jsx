import { dec, int, duration } from "../format.js";

const LABELS = {
  queued: "queued",
  running: "running",
  legal: "legal",
  duplicate: "duplicate",
  illegal: "over budget",
  error: "error",
  cancelled: "stopped",
  skipped: "skipped",
};

export default function SeedStrip({ record, selectedSeed, onSelect }) {
  if (!record || record.seeds.length < 2) return null;
  const legal = record.seeds.filter((s) => s.status === "legal").length;
  const done = record.seeds.filter((s) => s.status !== "queued" && s.status !== "running").length;

  return (
    <section className="panel">
      <div className="panel-head">
        <h2 className="panel-title">Best of {record.seeds.length}</h2>
        <span className="panel-meta">
          {done}/{record.seeds.length} finished · {legal} legal
        </span>
      </div>
      <div className="seed-strip">
        {record.seeds.map((s) => {
          const isBest = s.seed === record.bestSeed;
          const isSel = s.seed === selectedSeed;
          return (
            <button
              key={s.seed}
              type="button"
              className={`seed-card status-${s.status}${isSel ? " is-selected" : ""}`}
              onClick={() => onSelect(s.seed)}
              disabled={!s.files?.csv}
            >
              <div className="seed-card-top">
                <span className="seed-name">seed {s.seed}</span>
                {isBest ? <span className="badge-best">best</span> : null}
              </div>
              <div className="seed-status">
                <i className="dot" aria-hidden="true" />
                {LABELS[s.status] ?? s.status}
              </div>
              <dl className="seed-stats">
                <div>
                  <dt>range</dt>
                  <dd>{s.derived ? int(s.derived.range) : "—"}</dd>
                </div>
                <div>
                  <dt>Polsby-Popper</dt>
                  <dd>{s.derived ? dec(s.derived.ppMean) : "—"}</dd>
                </div>
                <div>
                  <dt>time</dt>
                  <dd>{duration(s.elapsedMs)}</dd>
                </div>
              </dl>
            </button>
          );
        })}
      </div>
    </section>
  );
}
