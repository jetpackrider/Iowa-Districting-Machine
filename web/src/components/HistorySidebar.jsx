import { ago, dec, int } from "../format.js";

export default function HistorySidebar({ runs, currentId, onOpen, onDelete }) {
  return (
    <aside className="panel history">
      <div className="panel-head">
        <h2 className="panel-title">History</h2>
        <span className="panel-meta">{runs.length}</span>
      </div>

      {runs.length === 0 ? (
        <p className="history-empty">Past runs collect here, so you can compare seeds.</p>
      ) : (
        <ul className="history-list">
          {runs.map((r) => (
            <li key={r.id} className={r.id === currentId ? "is-current" : ""}>
              <button type="button" className="history-item" onClick={() => onOpen(r.id)}>
                <div className="history-thumb">
                  {r.thumb ? (
                    <img src={r.thumb} alt="" loading="lazy" />
                  ) : r.best?.ppMin != null ? (
                    <span className="thumb-pp" title="worst-district Polsby-Popper">
                      {dec(r.best.ppMin, 2)}
                    </span>
                  ) : (
                    <span>—</span>
                  )}
                </div>
                <div className="history-body">
                  <div className="history-line1">
                    <strong>k = {r.params?.k}</strong>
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
          ))}
        </ul>
      )}
    </aside>
  );
}
