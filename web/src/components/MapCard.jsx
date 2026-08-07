import { duration } from "../format.js";

export default function MapCard({ record, seed }) {
  const running = record?.status === "running";
  const png = seed?.files?.png;

  if (!record) {
    return (
      <section className="panel map-card">
        <div className="map-empty">
          <h2>No map yet</h2>
          <p>
            Set the parameters on the left and generate. Iowa never splits counties, so every map
            is a partition of the 99 counties.
          </p>
        </div>
      </section>
    );
  }

  return (
    <section className="panel map-card">
      <div className="panel-head">
        <h2 className="panel-title">
          {seed ? `Map — seed ${seed.seed}` : "Map"}
          {seed && seed.seed === record.bestSeed && record.seeds.length > 1 ? (
            <span className="badge-best inline">best of {record.seeds.length}</span>
          ) : null}
        </h2>
        {seed?.elapsedMs ? <span className="panel-meta">{duration(seed.elapsedMs)}</span> : null}
      </div>

      {png ? (
        <>
          <a href={png} target="_blank" rel="noreferrer" className="map-frame">
            <img src={png} alt={`Iowa districts, seed ${seed.seed}`} />
          </a>
          <div className="map-links">
            <a href={png} target="_blank" rel="noreferrer">
              Open full size
            </a>
            {seed.files.csv ? (
              <a href={seed.files.csv} download>
                Download assignments (CSV)
              </a>
            ) : null}
            {seed.files.json ? (
              <a href={seed.files.json} download>
                Download metrics (JSON)
              </a>
            ) : null}
          </div>
        </>
      ) : (
        <div className={`map-placeholder${running ? " is-working" : ""}`}>
          <p>
            {running
              ? "Drawing… the map is written once a seed finishes its search."
              : "No map produced for this seed."}
          </p>
        </div>
      )}
    </section>
  );
}
