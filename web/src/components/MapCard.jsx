import { useEffect, useState } from "react";
import MapView from "./MapView.jsx";
import { loadOutlines, loadAssignment } from "../outlines.js";
import { duration } from "../format.js";

export default function MapCard({ record, seed, countyLabels = true }) {
  const [outlines, setOutlines] = useState(null);
  const [assignment, setAssignment] = useState(null);
  const [error, setError] = useState(null);

  const running = record?.status === "running";
  const csv = seed?.files?.csv;
  const png = seed?.files?.png;

  useEffect(() => {
    let live = true;
    loadOutlines()
      .then((o) => live && setOutlines(o))
      .catch((e) => live && setError(e.message));
    return () => {
      live = false;
    };
  }, []);

  useEffect(() => {
    if (!csv) {
      setAssignment(null);
      return;
    }
    let live = true;
    loadAssignment(csv)
      .then((a) => live && setAssignment(a))
      .catch((e) => live && setError(e.message));
    return () => {
      live = false;
    };
  }, [csv]);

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

  const ready = outlines && assignment && seed?.metrics;

  return (
    <section className="panel map-card">
      <div className="panel-head">
        <h2 className="panel-title">
          {seed ? `Map — seed ${seed.seed}` : "Map"}
          {seed && seed.seed === record.bestSeed && record.seeds.length > 1 ? (
            <span className="badge-best inline">best of {record.seeds.length}</span>
          ) : null}
        </h2>
        <span className="panel-meta">
          {seed?.elapsedMs ? duration(seed.elapsedMs) : null}
          {csv ? (
            <a href={csv} download>
              CSV
            </a>
          ) : null}
          {seed?.files?.json ? (
            <a href={seed.files.json} download>
              metrics
            </a>
          ) : null}
          {png ? (
            <a href={png} target="_blank" rel="noreferrer">
              PNG
            </a>
          ) : null}
        </span>
      </div>

      {error ? <div className="alert alert-bad">{error}</div> : null}

      {ready ? (
        <MapView
          outlines={outlines}
          assignment={assignment}
          pops={seed.metrics.pops}
          countyLabels={countyLabels}
        />
      ) : png ? (
        // Runs made before the SVG map still have their rendered PNG.
        <a href={png} target="_blank" rel="noreferrer" className="map-frame">
          <img src={png} alt={`Iowa districts, seed ${seed.seed}`} />
        </a>
      ) : (
        <div className={`map-placeholder${running ? " is-working" : ""}`}>
          <p>
            {running
              ? "Drawing… the map appears once a seed finishes its search."
              : "No map produced for this seed."}
          </p>
        </div>
      )}
    </section>
  );
}
