import { useEffect, useRef, useState } from "react";

export default function LogPane({ log, running }) {
  const boxRef = useRef(null);
  const stickRef = useRef(true);
  const [open, setOpen] = useState(true);

  useEffect(() => {
    const box = boxRef.current;
    if (box && open && stickRef.current) box.scrollTop = box.scrollHeight;
  }, [log, open]);

  const onScroll = () => {
    const box = boxRef.current;
    if (!box) return;
    stickRef.current = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
  };

  return (
    <section className="panel">
      <div className="panel-head">
        <h2 className="panel-title">Solver log</h2>
        <div className="panel-meta">
          {running ? <span className="live">live</span> : null}
          <button type="button" className="link-btn" onClick={() => setOpen((v) => !v)}>
            {open ? "Hide" : "Show"}
          </button>
        </div>
      </div>
      {open ? (
        <div className="log" ref={boxRef} onScroll={onScroll}>
          {log.length === 0 ? (
            <div className="log-line log-empty">stdout from iowa_redistrict.py appears here…</div>
          ) : (
            log.map((e, i) => (
              <div className="log-line" key={i}>
                {e.seed !== null && e.seed !== undefined ? (
                  <span className="log-seed">seed {e.seed}</span>
                ) : (
                  <span className="log-seed log-seed-sys">run</span>
                )}
                <span className="log-text">{e.line}</span>
              </div>
            ))
          )}
        </div>
      ) : null}
    </section>
  );
}
