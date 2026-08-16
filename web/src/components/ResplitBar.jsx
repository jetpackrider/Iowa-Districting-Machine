import { useState } from "react";
import { int } from "../format.js";

// "1 county" / "47 counties". Appending "s" gives "countys", which is what it
// did.
const counties = (n) => `${n} count${n === 1 ? "y" : "ies"}`;

/**
 * Redraw the district boundary inside one county, leaving the rest alone.
 *
 * A finished map sometimes divides a county along a line that is legal and
 * balanced and still wrong to look at. Redrawing the whole map to fix it moves
 * every other county too, so this changes one county and nothing else.
 *
 * It only appears once the run has finished. Mid-run the seed's plan is still
 * being written, and redrawing from a file the solver is about to overwrite
 * would lose the work either way round.
 */
export default function ResplitBar({
  seed, splitCounties = [], busy, error, note,
  picking, setPicking, onUndo, onRedo,
}) {
  const [showHelp, setShowHelp] = useState(false);

  const versions = seed?.versions?.length ?? 1;
  const at = seed?.version ?? 0;
  const canUndo = at > 0;
  const canRedo = at < versions - 1;

  // Whole-county maps split nothing, so there is nothing here to offer.
  if (!splitCounties.length && !canUndo) return null;

  return (
    <div className="resplit-bar">
      <button
        type="button"
        className={picking ? "is-on" : ""}
        disabled={busy || !splitCounties.length}
        onClick={() => setPicking(!picking)}
        title={
          splitCounties.length
            ? "Redraw the district boundary inside one county. Everything outside it stays exactly as it is, and the population each district draws from the county is held to the window the map was drawn to."
            : "No county on this map is divided between districts, so there is nothing to redraw."
        }
      >
        {picking ? "Pick a county…" : "Redraw a county split"}
      </button>

      <button type="button" className="step" disabled={busy || !canUndo}
              onClick={onUndo} title="Undo the last redraw">↶</button>
      <button type="button" className="step" disabled={busy || !canRedo}
              onClick={onRedo} title="Redo">↷</button>

      <span className="grow">
        {busy ? (
          <span className="resplit-note">
            Redrawing <strong>{busy}</strong>… this takes about a minute.
          </span>
        ) : error ? (
          <span className="resplit-note is-bad">{error}</span>
        ) : note ? (
          <span className="resplit-note">
            <strong>{note.county}</strong>: boundary{" "}
            {int(note.before?.cut_km)} km → <strong>{int(note.after?.cut_km)} km</strong>
            {note.improvement_pct ? ` (${note.improvement_pct}% shorter)` : ""}
            {", "}{int(note.moved_units)} units moved
          </span>
        ) : picking ? (
          <span className="resplit-note">
            {counties(splitCounties.length)} on this map{" "}
            {splitCounties.length === 1 ? "is" : "are"} divided between
            districts. Click one.
          </span>
        ) : (
          <span className="resplit-note">
            {at > 0
              ? `Showing version ${at} of ${versions - 1}: ${seed?.versionLabel ?? ""}`
              : `${counties(splitCounties.length)} divided`}
          </span>
        )}
      </span>

      <button type="button" onClick={() => setShowHelp((v) => !v)}
              title="What this does">?</button>

      {showHelp ? (
        <p className="resplit-note" style={{ flexBasis: "100%" }}>
          The county is redrawn twice over: once from precincts, which finds a
          clean shape but cannot land the population exactly, then from census
          blocks, which hold that shape and trim it back to the population the
          county was contributing before. Nothing outside the county moves, and
          a district that reaches the county in two separate pieces is kept
          joined, so the redraw cannot sever one somewhere else on the map.
        </p>
      ) : null}
    </div>
  );
}
