# Iowa congressional redistricting generator

Draws a legal Iowa congressional map from whole counties for any district count
you ask for. Iowa is the rare state where this is a clean combinatorial problem:
counties are never split, so a map is just a partition of the 99 counties.

```bash
python3 iowa_redistrict.py -k 4
python3 iowa_redistrict.py -k 3 --max-deviation 50 --seed 7
python3 iowa_redistrict.py -k 6 --max-deviation 8000        # Iowa's actual 1% rule
python3 iowa_redistrict.py -k 4 --time-limit 300 --no-county-labels
python3 iowa_redistrict.py -k 4 --ratchet --time-limit 400  # compactness ratchet
```

## The ratchet

`--ratchet` replaces the one-shot search with three phases.

**Phase 1 — is this even possible?** A short heuristic search answers yes
quickly. If it finds nothing, the question escalates to an exhaustive CP-SAT
model over whole-county partitions, with single-commodity-flow contiguity and
canonical district labelling. That model can return a *proof* of impossibility
rather than "not found": `k = 6` at a 100-person range comes back INFEASIBLE in
under two minutes. A heuristic can never tell you that.

**Phase 2 — tighten.** Each rung hands the counties within *r* rings of a
district boundary to CP-SAT and takes the exact optimum of a perimeter objective
weighted by `--shape-power`. When a radius can no longer improve, the radius
grows: the neighbourhood widens, the standard gets stricter, and each success
re-weights the objective around the new map.

`--shape-power` is the exponent of a power mean over per-district
Polsby-Popper. At 1 every district counts equally; as it rises the worst
district dominates. It is one dial from "tidy plan" to "no bad shapes", and it
matters because §42.4(4) judges districts individually — a plan with three
round districts and one snake fails on the snake.

The weights linearise that power mean. CP-SAT cannot optimise a power mean
directly, but a district's contribution is proportional to `(1/PP)^power`, so
weighting each district's perimeter by that spends the solver's effort where the
dial says it should.

**Phase 3 — how good is it, provably?** One last solve on total perimeter, the
statutory 42.4(4)(b) measure. An `optimal` verdict means no county within the
band can be moved to lower perimeter while staying legal. That is a *local*
proof — a different partition elsewhere in the space is not ruled out. Global
optimality over all connected, balanced 99-county partitions is out of reach and
the program does not claim it.

`--prove-each-rung` makes the band widen only once the current radius is
provably exhausted: a rung that hits its time limit without proving anything is
retried rather than skipped. Without it, a rung that merely runs out of time
widens anyway, so the ladder can step past improvements it never had time to
find.

## Threads

`--workers` sets CP-SAT threads, defaulting to one per detected core. Runs stop
being bit-for-bit reproducible above 1, so pass `--workers 1` when a given seed
must always yield the identical map. Machines that report no core count fall
back to 1 and behave exactly as before.

Every run writes a `county,district,population` CSV and a JSON metrics file.
Add `--png` for a rendered image; the web UI draws its own map from the same
data, so the image is optional.

## Rules enforced

| Rule | Authority | How |
|---|---|---|
| Whole counties | Iowa Const. art. III | Counties are the atomic unit; splitting is structurally impossible |
| Contiguity | Iowa Code §42.4(2) | **Rook** adjacency. Counties meeting only at a corner point are *not* contiguous. 72 of Iowa's 294 touching county pairs are corner-only, so the legal graph has 222 edges, not 294. Getting this wrong lets you draw illegal maps that look fine. |
| Population equality | §42.4(1) | Statutory ceiling is 1% of ideal, but the default target is a 100-person overall range — the 2021 enacted map's range is 94 |
| Compactness | §42.4(4)(a),(b) | Length-width and perimeter, computed as the statute defines them; Reock and Polsby-Popper also reported |
| No political data | §42.4(5) | No election or registration data is loaded, so none can be used |

`--deviation-mode range` (default) measures largest minus smallest district.
`--deviation-mode ideal` measures the largest departure from the ideal.
The statute's length-width test uses the **county centroids**, not a bounding
box: the east-west spread of the unit centres versus the north-south spread.

## Method

Follows Wang & Merrill 2025 (arXiv:2508.05848), which extends Chen & Rodden,
with one addition at the end.

1. **Seed** — start from 99 single-county districts; repeatedly merge a random
   district into its nearest neighbour by centroid distance until *k* remain.
   Compact and contiguous, but badly unbalanced.
2. **Anneal** — simulated annealing over contiguity-preserving moves (single
   county transfers and 1-for-1 exchanges), scoring
   `1000 × excess_deviation + total_perimeter_km`. Once inside the population
   window, only perimeter matters, so the search stops fighting itself.
3. **Polish** — deterministic best-improvement over single transfers plus
   1-for-1 and 1-for-2 county exchanges. The 1-for-2 moves matter: 1-for-1
   exchanges only shift the balance between two districts by
   `2 × (difference of two county populations)`, and among boundary counties
   that resolution is too coarse to land inside 100 people.
4. **Repair** — the published algorithm stops at 1%. To get down to tens of
   people, freeze each district's interior and hand the narrow band of counties
   along the district boundaries to a CP-SAT solver, which minimises the
   deviation exactly, subject to contiguity. Contiguity is encoded with a
   level rule: every re-assignable county must have a same-district neighbour
   that is either frozen or has a strictly lower level, forcing a path back to
   its district's frozen core. Warm-started from the annealed plan, so a partial
   solve still helps.
5. If the result is legal, run polish once more to trade perimeter down while
   staying inside the population window.

Steps 1–3 typically reach a few hundred people; step 4 closes the gap. Example
run: `-k 4 --seed 3` found a 94-person range in 49 seconds.

## Some district counts are impossible

Polk County has 492,401 people and cannot be split. At `k = 7` the ideal is
455,767, so Polk alone overflows any district and the program proves this
instantly rather than searching:

```
PROVABLY IMPOSSIBLE: Polk County has 492,401 people, above the 455,853 ceiling
for one district at k=7. Counties cannot be split, so no legal map exists.
Try a smaller k, or raise --max-deviation to at least 42,740.
```

`k = 6` is subtler. It passes that check, but a separate exhaustive CP-SAT
search (flow-based contiguity, canonical district labelling) proved there are
**exactly zero** legal 6-district maps within a 100-person range — Polk's
district must pick up about 39,300 more people from its neighbours and no
connected combination lands in the window. At Iowa's real 1% tolerance, `k = 6`
is fine (`--max-deviation 8000` works). So if a tight run fails, the tolerance
may be the binding problem, not the search.

Note that when the program cannot find a map it reports "no legal map within
budget" — that is a statement about the search, not a proof of impossibility,
except in the preflight case above.

## Files

- `iowa_redistrict.py` — the generator
- `build_data.py` — rebuilds the data bundle from primary sources
- `export_geojson.py` — turns the geopackage into the outline file, once
- `iowa_counties.csv` — population, centroid, area, perimeter per county
- `iowa_adjacency.json` — rook edge list with shared border lengths in km
- `iowa_counties.geojson` — county outlines, EPSG:5070, used by the browser map
  and by Reock
- `iowa_counties.gpkg` — source polygons; only `--png` and `export_geojson.py`
  read this

## Dependencies

**`ortools` and nothing else.** Areas and shared border lengths come from the
county table, so Polsby-Popper is exact without any geometry library; Reock uses
a minimum enclosing circle over the outline vertices, in pure Python.

`geopandas` and `matplotlib` are optional and needed only for `--png`.

## Data

Populations parsed from the 2020 Census PL 94-171 county table; the parser
checksums against the published statewide total of 3,190,369 and refuses to
proceed if it does not match. Geography is the Census `cb_2020_us_county_500k`
cartographic boundary file, reprojected to Conus Albers (EPSG:5070) for area and
perimeter and UTM 15N (EPSG:26915) for the north-up length-width test.

To rebuild:

```bash
python3 build_data.py --pdf iowa_county_population.pdf --outdir data
```

Because the boundary file is generalised, Polsby-Popper scores run slightly
higher than they would on full-resolution TIGER/Line geometry. Relative
comparisons between plans are unaffected.
