import { ago, dec, int, outlineUnitFor } from "../format.js";
import MiniMap from "./MiniMap.jsx";

function bestPerK(runs) {
  const best = new Map();
  for (const r of runs) {
    if (r.status !== "done" || !r.best) continue;
    const k = r.params?.k;
    if (!best.has(k) || r.best.ppMin > best.get(k).best.ppMin) {
      best.set(k, r);
    }
  }
  return [...best.entries()].sort((a, b) => a[0] - b[0]);
}

export default function HistorySidebar({ runs, currentId, onOpen, onDelete, outlinesByUnit }) {
  const registry = bestPerK(runs);

  return (
    <aside className="panel history">
      <div className="panel-head">
        <h2 className="panel-title">History</h2>
        <span className="panel-meta">{runs.length}</span>
      </div>

      {registry.length > 0 ? (
        <div className="registry">
          <div className="registry-title">Best results</div>
          {registry.map(([k, r]) => (
            <button
              key={k}
              type="button"
              className={`registry-item${r.id === currentId ? " is-current" : ""}`}
              onClick={() => onOpen(r.id)}
              title={`k=${k}: worst-district PP ${dec(r.best.ppMin, 3)}, range ${int(r.best.range)}`}
            >
              <span className="registry-k">k={k}</span>
              <span className="registry-pp">{dec(r.best.ppMin, 3)}</span>
              <span className="registry-range">{int(r.best.range)}</span>
            </button>
          ))}
        </div>
      ) : null}

      {runs.length === 0 ? (
        <p className="history-empty">Past runs collect here, so you can compare seeds.</p>
      ) : (
        <ul className="history-list">
          {runs.map((r) => {
            // Each run's thumbnail has to use the outlines it was drawn on.
            const ol = outlinesByUnit?.[outlineUnitFor(r.params?.unit)];
            return (
            <li key={r.id} className={r.id === currentId ? "is-current" : ""}>
              <button type="button" className="history-item" onClick={() => onOpen(r.id)}>
                <div className="history-thumb">
                  {r.assignment && ol ? (
                    <MiniMap outlines={ol} assignment={r.assignment} />
                  ) : r.best?.ppMin != null ? (
                    <span className="thumb-pp">{dec(r.best.ppMin, 2)}</span>
                  ) : (
                    <span>—</span>
                  )}
                </div>
                <div className="history-body">
                  <div className="history-line1">
                    <strong>k = {r.params?.k}</strong>
                    {r.params?.unit && r.params.unit !== "counties" ? (
                      <span className="tag tag-unit">{r.params.unit}</span>
                    ) : null}
                    <span className={`tag tag-${r.status}`}>{r.status}</span>
                  </div>
                  <div className="history-line2">
                    {r.seedCount > 1 ? `${r.legalCount}/${r.seedCount} legal · ` : ""}
                    {r.best ? `range ${int(r.best.range)}` : "no result"}
                    {r.best?.ppMean ? ` · PP ${dec(r.best.ppMean, 2)}` : ""}
                  </div>
                  <div className="history-line3">{ago(r.createdAt)}</div>
                </div>
              </button>
              <button
                type="button"
                className="history-del"
                title="Delete this run"
                onClick={() => onDelete(r.id)}
              >
                ×
              </button>
            </li>
            );
          })}
        </ul>
      )}
    </aside>
  );
}
