# Iowa Districting Machine

Draws legal Iowa congressional maps from whole counties, for any number of
districts. Iowa is the rare state where this is a clean combinatorial problem:
the constitution forbids splitting counties, so a map is just a partition of the
99 of them.

## Running it

**Windows** — double-click **`Start Windows.cmd`**
**macOS** — double-click **`Start Mac.command`**

That is the whole thing. The launcher installs anything missing, starts the app,
and opens your browser at <http://localhost:5175>. Leave the black window open
while you use it; closing it stops the app. Running it again is safe — it skips
whatever is already done.

You need **Python** and **Node.js** installed first. The launcher checks for both
and tells you where to get them if either is missing:

- Python — <https://www.python.org/downloads/> (on Windows, tick *Add python.exe
  to PATH* in the installer)
- Node.js — <https://nodejs.org/>, the LTS build

> On macOS the first double-click may need `chmod +x "Start Mac.command"` once.

## What you get

Set the number of districts, the population tolerance and how long to search,
then generate. The map is drawn in the browser — hover a county to see which
district it landed in. Every run is saved and listed in the sidebar so you can
compare seeds.

Two things worth finding:

**Best of N** — set *Seeds to try* above 1 and it runs that many searches in
parallel, keeps every legal map, and ranks them on shape.

**The compactness ratchet** — establishes that a legal map is possible at all
(escalating to an exact solver that can *prove* impossibility, not merely fail to
find one), then improves compactness over widening boundary neighbourhoods, then
proves the result cannot be bettered along its boundary. The slider under it runs
from *whole plan* to *worst district*, which matters because Iowa Code §42.4(4)
judges districts individually — three round districts and one snake fails on the
snake.

## Dependencies

The solver needs **OR-Tools and nothing else**. Everything geometric —
Polsby-Popper, Reock, the map — is computed from county areas, shared border
lengths and a small outline file, so there is no GDAL or GEOS stack to install.

`geopandas` and `matplotlib` are optional, and only for `--png`, which renders a
static image of a map the web UI already draws.

## Command line

The web UI is a front end for `files/iowa_redistrict.py`, which runs standalone:

```bash
python files/iowa_redistrict.py -k 4 --datadir files
python files/iowa_redistrict.py -k 4 --ratchet --time-limit 400 --datadir files
python files/iowa_redistrict.py -k 6 --max-deviation 8000 --datadir files
```

See [`files/README.md`](files/README.md) for the rules it enforces, the method,
and the district counts that are provably impossible. See
[`web/README.md`](web/README.md) for the interface and its API.

## Layout

```
Start Windows.cmd / Start Mac.command   double-click launchers
files/                                  solver, data, CLI
web/                                    React UI + Express server
requirements.txt                        ortools
```
