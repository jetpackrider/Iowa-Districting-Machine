# Web interface

A local React UI for `files/iowa_redistrict.py`: edit the parameters, watch the
solver work, and compare the maps it produces.

Everything runs on this machine — a Vite/React frontend, an Express server, and
the existing Python generator. No network calls, no external services.

Most people should just double-click `Start Windows.cmd` or `Start Mac.command`
in the repo root — see the [top-level README](../README.md). What follows is for
working on the code.

```bash
cd web
npm install     # once
npm run dev     # http://localhost:5174
```

`npm run dev` starts both processes: Express on **5175** (runs python, serves
generated files) and Vite on **5174** (the UI, proxying `/api` and `/out`).
Opening 5175 in a browser redirects to the UI rather than 404ing.

`npm start` instead serves the built UI and the API from **5175** alone, which is
what the launchers use. Add `--open` to open a browser on boot.

Requires a Python with OR-Tools. The server looks for `.venv\Scripts\python.exe`,
`.venv/bin/python`, then `py -3` / `python3` on PATH, and reports what it found
at `/api/health` rather than failing mid-run:

```bash
python3 -m venv .venv                       # py -3 -m venv .venv on Windows
.venv/bin/python -m pip install ortools     # .venv\Scripts\python on Windows
```

`geopandas` and `matplotlib` are not needed — the UI draws the map itself from
`files/iowa_counties.geojson`.

## What the UI does

**Parameters** — districts, max deviation, deviation mode, time limit, band
radius, seed, seed count, parallelism, county labels. Two presets: a 100-person
range and Iowa's statutory 1% ceiling (recomputed for the current *k*).

Impossible district counts are caught before anything is spawned. The panel runs
the same check as `preflight()` in the Python: at k=7 Polk County alone overflows
a district, so the Generate button is disabled with an explanation instead of
burning two minutes on a search that cannot succeed.

**Best of N** — set *Seeds to try* above 1 and the server runs that many searches
in parallel, one process per seed. Every legal map is kept and ranked by mean
Polsby-Popper, then by minimum Polsby-Popper, then by perimeter. Population
equality is already solved by the CP-SAT repair stage, so the seeds are
competing purely on shape — it automates the manual reroll for a better map.

Because CP-SAT is configured with `num_workers = 1`, seeds scale cleanly across
cores. Four at a time on an 8-core machine costs roughly the wall time of one.

**Compactness ratchet** — the *Compactness ratchet* toggle switches the run to
the three-phase pipeline: establish feasibility (escalating to an exact solver
that can *prove* impossibility, not just fail to find a map), then tighten
compactness over widening boundary neighbourhoods, then prove the result cannot
be improved along its boundary.

The slider under it runs from **whole plan** to **worst district**. It sets the
exponent of a power mean over per-district Polsby-Popper: low tidies every
district a little, high spends the entire budget on the ugliest one. That
matters because §42.4(4) judges districts individually — three round districts
and one snake fails on the snake.

The ratchet wants a bigger time budget than a plain run; 300s and up is
realistic, since each rung is an exact CP-SAT solve over a growing neighbourhood.
*Prove optimality at every rung* adds one solve per rung and is slower again.

Results appear in the **Ratchet** panel: the feasibility verdict (flagged
`proved` when it is a real proof), the rung ladder with the cap and what each
rung reached, and the final optimality verdict with its exact scope.

**Live log** — stdout is streamed over SSE and tagged by seed, so the
attempt-by-attempt progress from `generate()` shows up as it happens.

**Metrics** — range, deviation as a percentage of ideal, Polsby-Popper and
perimeter, plus a per-district table. Swatches use the same colors and district
numbers as the PNG, so the table and the map read together.

**History** — every run is written to `web/out/<run-id>/` with its maps, CSVs,
metrics and full log, and listed in the sidebar. Runs survive a server restart;
one that was interrupted is labelled as such rather than shown as still running.

## Layout

```
web/
├── server/
│   ├── index.js     Express: /api/runs, SSE stream, static /out
│   └── runner.js    spawns python, parallel seeds, ranking, persistence
├── src/
│   ├── App.jsx      state, SSE wiring, layout
│   ├── components/  ParamsPanel, SeedStrip, MapCard, Metrics, LogPane, HistorySidebar
│   ├── palette.js   mirrors PALETTE in iowa_redistrict.py
│   └── format.js    number formatting + the client-side preflight check
├── scripts/smoke.jsx   renders every component against a real run record
└── out/             generated runs (gitignored)
```

## API

| Route | Purpose |
|---|---|
| `GET /api/health` | missing venv / data files |
| `GET /api/runs` | history, newest first |
| `POST /api/runs` | start a run; body is the parameter set |
| `GET /api/runs/:id` | one run plus its full log |
| `GET /api/runs/:id/stream` | SSE: `snapshot`, `log`, `state`, `end` |
| `POST /api/runs/:id/cancel` | SIGTERM the seed processes |
| `DELETE /api/runs/:id` | remove a run and its files |

Exit codes from the generator map to seed status: `0` legal, `1` over budget
(outputs still written), `2` provably impossible, `3` data files missing. A `2`
or `3` cancels the remaining seeds, since no other seed can do better.

## Checks

```bash
npm run build     # compiles the frontend
npm run smoke     # renders every component against a real run in out/
npm run domcheck  # builds, then executes the bundle in jsdom and asserts it mounts
npm run mapcheck  # mounts MapCard with fetch answering from the real files and
                  # asserts the SVG has 99 county paths plus one per district
```

`npm run smoke` needs at least one completed run in `web/out/`. `domcheck` is the
one that catches client-only runtime errors — a blank page — which neither the
build nor the server-side smoke test can see.

## Ports

The UI is on **5174**. Port **5175** is the API; opening it in a browser
redirects to the UI rather than showing a bare 404.
