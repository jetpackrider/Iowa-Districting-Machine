# Iowa Redistricting Generator — Project Summary

A command-line tool that draws legal Iowa congressional maps from whole counties
for any district count, based on Wang & Merrill 2025 (arXiv:2508.05848).

---

## What was built

| File | Purpose |
|---|---|
| `iowa_redistrict.py` | The generator. Takes `-k`, produces a map + CSV + metrics JSON |
| `build_data.py` | Rebuilds the data bundle from the Census PDF and shapefile |
| `data/iowa_counties.csv` | Population, centroid, area, perimeter for 99 counties |
| `data/iowa_adjacency.json` | 222 rook edges with shared border lengths (km) |
| `data/iowa_counties.gpkg` | County polygons, EPSG:5070 |
| `README.md` | Full documentation |

Packaged as `iowa_redistricting.zip`, verified to run standalone in a clean
directory.

---

## Data

- **Population** — parsed from the uploaded 2020 Census PL 94-171 county table.
  The parser checksums against the published statewide total of **3,190,369**
  and refuses to proceed on mismatch.
- **Geography** — Census `cb_2020_us_county_500k` cartographic boundary file,
  reprojected to Conus Albers (EPSG:5070) for area/perimeter and UTM 15N
  (EPSG:26915) for the north-up length-width test.

---

## Rules enforced

| Rule | Authority | Implementation |
|---|---|---|
| Whole counties | Iowa Const. art. III | Counties are atomic; splitting is structurally impossible |
| Contiguity | Iowa Code §42.4(2) | **Rook** adjacency |
| Population equality | §42.4(1) | Statutory ceiling 1% of ideal; default target is a 100-person range |
| Compactness | §42.4(4)(a),(b) | Length-width and perimeter as the statute defines them; Reock and Polsby-Popper also reported |
| No political data | §42.4(5) | No election or registration data is loaded |

### The rook contiguity trap

Iowa's counties touch at **294** pairs, but **72 are corner-only**. §42.4(2)
says areas meeting only at adjoining corners are not contiguous, so the legal
graph has **222 edges**. Building it with queen adjacency produces maps that
look perfectly fine and are illegal.

### Length-width detail

§42.4(4)(a) measures the east-west spread of the **county centroids** against
the north-south spread — not a bounding box.

---

## Method

1. **Seed** — 99 single-county districts; repeatedly merge a random district
   into its nearest neighbour by centroid distance until *k* remain (Chen &
   Rodden).
2. **Anneal** — simulated annealing over contiguity-preserving moves, scoring
   `1000 × excess_deviation + total_perimeter_km`.
3. **Polish** — deterministic best-improvement over single transfers plus
   1-for-1 and 1-for-2 county exchanges.
4. **Repair** — freeze district interiors, hand the boundary band to CP-SAT,
   which minimises deviation exactly subject to contiguity. Warm-started from
   the annealed plan.
5. **Compactness pass** — once legal, re-polish to trade perimeter down while
   staying inside the population window.

### Why step 4 was necessary

The published algorithm deliberately stops at 1%. Steps 1–3 stall in the low
hundreds because 1-for-1 exchanges shift the balance between two districts by
only `2 × (difference of two county populations)` — too coarse a resolution to
land inside 100 people. CP-SAT boundary repair closes the gap.

**Measured progression on k=4:** 1,841 → 195 (adding 1-for-2 moves) → **94**
(adding CP-SAT repair), the last matching the 2021 enacted map's range exactly,
in 49 seconds.

---

## Impossible district counts

**k ≥ 7 — provably impossible, detected instantly.** Polk County has 492,401
people and cannot be split; at k=7 the ideal is 455,767, so Polk alone overflows
any district. The preflight check reports this rather than searching.

**k = 6 — passes preflight, but zero legal maps exist within 100 people.**
Proven by exhaustive CP-SAT search (flow-based contiguity, canonical district
labelling) in 38 seconds. Polk's district must absorb ~39,300 more people and no
connected combination lands in the window. Works fine at Iowa's real 1%
tolerance (`--max-deviation 8000`).

> When the program reports "no legal map within budget," that is a statement
> about the search, not a proof of impossibility — except in the preflight case.

---

## Usage

```bash
python iowa_redistrict.py -k 4                      # default: 100-person range, 120s
python iowa_redistrict.py -k 3 --seed 7             # different map, same rules
python iowa_redistrict.py -k 4 --time-limit 400     # more time → better shapes
python iowa_redistrict.py -k 6 --max-deviation 8000 # Iowa's real 1% rule
python iowa_redistrict.py -k 5 --no-map             # skip geopandas entirely
```

Output lands in `out/plan_k{k}_dev{deviation}_seed{seed}.{png,csv,json}`.
On Windows use `python`, not `python3`.

**Dependencies:** `ortools` (drives the repair stage — near-essential),
`geopandas` + `matplotlib` (PNG and Reock/Polsby-Popper only; `--no-map` skips
both).

---

## Open issue: compactness

Population equality is solved. Shape quality is not consistently good.

A recent k=4 run achieved a **56-person range** — better than the enacted map —
but with **Polsby-Popper 0.089**, driven by a district snaking from Allamakee in
the northeast to Montgomery in the southwest, wrapping three other districts.
§42.4(4) requires districts be "square, rectangular, or hexagonal... and not
irregularly shaped." That map would not survive LSA review.

**Workaround:** rerun with different `--seed` values, or raise `--time-limit`.
Once a map is legal on population, all remaining search time goes into pulling
perimeter down.

**Note on metrics:** the boundary file is generalised, so Polsby-Popper scores
run slightly higher than on full-resolution TIGER/Line geometry. Relative
comparisons between plans are unaffected.

---

## Proposed next step (not yet built)

A Tkinter GUI (`gui.py`, no new dependencies) with input fields, a live log
pane, and the map displayed in-window. The feature worth adding alongside it is
a **best-of-N-seeds mode** — run N searches, keep every legal map, surface the
most compact one ranked by Polsby-Popper and Reock. That automates the manual
reroll loop the compactness issue currently forces.

Estimated ~20–30 minutes of work. Caveat: this environment has no display, so
the GUI can be verified to construct and launch but not visually inspected —
expect one round of layout fixes.
