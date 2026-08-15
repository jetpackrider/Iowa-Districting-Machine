import { districtColor } from "../palette.js";
import { dec, int, signed } from "../format.js";

function Tile({ label, value, unit, sub, floor, meets }) {
  return (
    <div className="tile">
      <span className="tile-label">{label}</span>
      <span className="tile-value">
        {value}
        {unit ? <em className="tile-unit">{unit}</em> : null}
      </span>
      {sub ? <span className="tile-sub">{sub}</span> : null}
      {floor != null ? (
        <span className={`tile-floor ${meets ? "pass" : "fail"}`}>
          {meets ? "✓" : "⚠"} floor {dec(floor, 2)}
        </span>
      ) : null}
    </div>
  );
}

function Chip({ pass, children }) {
  return (
    <span className={`chip ${pass ? "chip-good" : "chip-bad"}`}>
      <i aria-hidden="true">{pass ? "✓" : "✕"}</i>
      {children}
    </span>
  );
}

export default function Metrics({ seed, unit }) {
  const m = seed?.metrics;
  const d = seed?.derived;
  if (!m || !d) return null;

  const k = m.k;
  const legal = seed.status === "legal";
  const withinOnePct = m.max_dev <= 0.01 * m.ideal;
  const order = Array.from({ length: k }, (_, i) => i).sort((a, b) => m.pops[b] - m.pops[a]);
  // Polsby-Popper now comes from county areas and shared borders, so it is
  // always present. Reock still needs a bounding circle from geopandas.
  const hasShape = Array.isArray(m.polsby_popper);
  const hasReock = Array.isArray(m.reock);
  // Dispersion: how tightly a district sits around its own centre. Polsby-
  // Popper is a boundary measure and is nearly blind to a district that is
  // smooth but drawn out, which is the shape recursive bisection produces.
  const hasMoment = Array.isArray(m.moment);
  // A legislative map's building block is the precinct, so the per-district
  // member count and the length-width note both describe precincts, not
  // counties. Older runs have no unit recorded and were all county maps.
  // Runs saved before metrics carried a unit fall back to the run's own
  // parameters. Ninety-one runs in the history predate the field, and
  // without this they render as county maps: wrong column heading, and no
  // note saying the map would not be adopted.
  const runUnit = m.unit || unit || "counties";
  const precinct = runUnit === "precincts" || runUnit === "blocks";
  const blocks = runUnit === "blocks";

  return (
    <section className="panel">
      <div className="panel-head">
        <h2 className="panel-title">Metrics</h2>
        <div className="chips">
          <Chip pass={legal}>{legal ? "Within target" : "Over target"}</Chip>
          <Chip pass={withinOnePct}>Statutory 1%</Chip>
          {/* Read the measured value. Older runs predate the field, and for
              those the claim is dropped rather than guessed at. */}
          {m.contiguous === undefined ? null : (
            <Chip pass={m.contiguous}>
              {m.contiguous ? "Rook contiguity" : "Not contiguous"}
            </Chip>
          )}
          {/* Whole-county maps split nothing by construction. Precinct maps
              do split counties, and §42.4(3) prefers they did not, so the
              real count is reported rather than a constant zero. */}
          {precinct ? (
            <Chip pass={m.county_splits === 0}>
              {int(m.county_splits)} of {int(m.counties_total)} counties split
            </Chip>
          ) : (
            <Chip pass>0 county splits</Chip>
          )}
          {/* A city bigger than a district cannot be whole, so the honest
              comparison is against that floor, not against zero. */}
          {m.city_splits != null ? (
            <Chip pass={m.city_pieces === m.city_pieces_floor}>
              {int(m.city_splits)} of {int(m.cities_total)} cities split
            </Chip>
          ) : null}
        </div>
      </div>

      <div className="tiles">
        <Tile
          label="Overall range"
          value={int(d.range)}
          unit="people"
          sub="largest district − smallest"
        />
        <Tile
          label="Max deviation"
          value={dec(d.maxDevPct, 4)}
          unit="%"
          sub={`${int(d.maxDev)} people from ideal`}
        />
        <Tile
          label="Worst district"
          value={hasShape ? dec(d.ppMin) : "—"}
          sub={hasShape ? `Polsby-Popper · mean ${dec(d.ppMean)}` : "unavailable"}
          floor={hasShape ? d.compactnessFloor : null}
          meets={hasShape ? d.meetsFloor : null}
        />
        <Tile
          label="Perimeter"
          value={int(d.perimeterKm)}
          unit="km"
          sub="§42.4(4)(b), lower is better"
        />
      </div>

      <table className="districts">
        <thead>
          <tr>
            <th>District</th>
            <th className="num">Population</th>
            <th className="num">Dev from ideal</th>
            <th className="num">{blocks ? "Blocks" : precinct ? "Precincts" : "Counties"}</th>
            <th className="num">L−W km</th>
            {hasShape ? <th className="num">Polsby-Popper</th> : null}
            {hasMoment ? <th className="num">Dispersion</th> : null}
            {hasReock ? <th className="num">Reock</th> : null}
          </tr>
        </thead>
        <tbody>
          {order.map((i) => (
            <tr key={i}>
              <td>
                <span className="swatch" style={{ background: districtColor(i + 1) }} />
                <span className="district-name">District {i + 1}</span>
              </td>
              <td className="num">{int(m.pops[i])}</td>
              <td className="num">{signed(m.pops[i] - m.ideal)}</td>
              <td className="num">{m.counties[i]}</td>
              <td className="num">{dec(m.lw_km[i], 1)}</td>
              {hasShape ? (
                <td className={`num${m.polsby_popper[i] === d.ppMin ? " is-worst" : ""}`}>
                  {dec(m.polsby_popper[i])}
                </td>
              ) : null}
              {hasMoment ? <td className="num">{dec(m.moment[i])}</td> : null}
              {hasReock ? <td className="num">{dec(m.reock[i])}</td> : null}
            </tr>
          ))}
        </tbody>
      </table>
      {precinct && !hasReock ? (
        <p className="table-note">
          Reock is not shown for these maps. It needs a bounding circle around
          each district's outline, and there is no outline file at this
          resolution — 175,199 census block shapes is not something a browser
          can hold. Polsby-Popper is computed from areas and shared borders
          instead, so it is exact either way.
        </p>
      ) : null}
      {m.city_splits != null ? (
        <p className="table-note">
          §42.4(3) asks for as few divided counties and cities as possible.
          This map cuts cities <strong>{int(m.city_pieces)}</strong> times
          against an arithmetic floor of <strong>{int(m.city_pieces_floor)}</strong>
          {" "}— the floor is not zero because a city larger than a district
          cannot fit in one, and Des Moines alone must touch several.
        </p>
      ) : null}
      {/* The passes above are all objective; this one is not, and a reader
          looking at a green "within target" chip deserves to know which is
          which before treating the map as adoptable. */}
      {precinct ? (
        <p className="table-note note-warn">
          The tests above are the measurable parts of §42.4. What no program
          checks is the "as few as possible" in §42.4(3): Iowa's Legislative
          Services Agency builds districts up from whole counties by hand and
          splits one only when nothing else balances, which is why their plans
          divide far fewer than this. Treat these maps as a study of what the
          arithmetic allows, not as a plan anyone would adopt.
        </p>
      ) : null}
      {blocks ? (
        <p className="table-note">
          Drawn from {int(m.k && m.units ? m.units.reduce((a, b) => a + b, 0) : 0)} census
          blocks. The map above is shown at precinct resolution because
          175,199 shapes cannot be drawn in a browser, so the{" "}
          <strong>{int(m.split_precincts)}</strong> precincts that straddle a
          district boundary are coloured by whichever district holds most of
          their people. The downloadable CSV is the exact block-level plan.
        </p>
      ) : null}
      <p className="table-note">
        Length−width is the east−west spread of {blocks ? "block" : precinct ? "precinct" : "county"} centroids against the north−south spread,
        as §42.4(4)(a) defines it — not a bounding box.
      </p>
    </section>
  );
}
