import { useEffect, useState } from "react";
import MapView from "./MapView.jsx";
import { loadAssignment } from "../outlines.js";
import { duration } from "../format.js";

// Outlines come from the app rather than being fetched here, because which
// set is correct depends on the run: congressional maps are drawn on 99
// counties, legislative maps on 2,536 precincts.
export default function MapCard({ record, seed, countyLabels = true, outlines,
                                  countyOutlines, resplit = null,
                                  onExportDRA = null, blockSource = null }) {
  const [assignment, setAssignment] = useState(null);
  const [error, setError] = useState(null);

  const running = record?.status === "running";
  const png = seed?.files?.png;
  // A block plan is 175,199 rows keyed to geometry the browser cannot draw,
  // so the map reads the precinct rollup the solver writes alongside it. The
  // download link still offers the block plan, which is the real one.
  const csv = seed?.files?.mapCsv || seed?.files?.csv;
  const download = seed?.files?.csv;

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
            Set the parameters on the left and generate. Congressional maps are
            a partition of the 99 counties, which Iowa's constitution does not
            let you split. Legislative maps are drawn from precincts or census
            blocks, where counties may be split and §42.4(3) asks for as few
            divided counties and cities as possible.
          </p>
        </div>
      </section>
    );
  }

  const ready = outlines && assignment && seed?.metrics
    // A block plan CSV has 175,199 block rows; parsed as a precinct assignment
    // nothing matches and the map draws blank. Old runs that predate the
    // rollup (mapCsv) only have the block CSV, so they cannot be drawn at
    // precinct resolution.
    && (!seed?.files?.mapCsv || Object.keys(assignment).length > 0);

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
          {download ? (
            <a href={download} download>
              CSV
            </a>
          ) : null}
          {seed?.files?.json ? (
            <a href={seed.files.json} download>
              metrics
            </a>
          ) : null}
          {onExportDRA ? (
            <button
              type="button"
              className="panel-meta-button"
              onClick={onExportDRA}
              title="Download a block assignment file (GEOID20,District) that Dave's Redistricting can import. Every census block gets its district, whatever the map was drawn from."
            >
              Dave's
            </button>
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
        <>
          <MapView
            outlines={outlines}
            countyOutlines={countyOutlines}
            assignment={assignment}
            pops={seed.metrics.pops}
            countyLabels={countyLabels}
            pickMode={resplit?.picking ?? false}
            splitCounties={resplit?.splitCounties ?? null}
            busyCounty={resplit?.busyCounty ?? null}
            onPickCounty={resplit?.onPick ?? null}
            blockSource={blockSource}
          />
          {resplit?.bar ?? null}
        </>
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
