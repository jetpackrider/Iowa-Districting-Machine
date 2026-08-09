# Iowa redistricting generator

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

## Legislative maps

Impossible *with whole counties*, that is. Iowa's constitution protects counties
for congressional districts; the legislature's own districts may split them. So
above `k = 6` the unit changes and the map becomes possible again:

```bash
python3 iowa_redistrict.py -k 50  --unit precincts --max-deviation 638
python3 iowa_redistrict.py -k 100 --unit blocks    --max-deviation 100
```

`--unit precincts` or `--unit blocks` switches to **recursive bisection**, which
splits a region holding *kk* districts into two holding `kk//2` and the rest and
recurses to single districts. Each part is grown outward from one seed, so
contiguity holds by construction rather than by constraint; a swept cut is
nudged into the population window by CP-SAT across a frozen seam, and where that
is not enough the whole region is modelled exactly. A cut that is legal itself
can still strand a child region that cannot be cut at all, so failures backtrack
and try another direction.

The flat anneal-and-repair search does not work at this scale — it leaves a
repair band of ~650 precincts that CP-SAT will not close — so bisection is the
default whenever the unit is not counties. `--flat` forces the old path.

Cuts prefer county lines: the sweep orders by county position first and the
exact model prices an intra-county cut above a county-line one, which is what
§42.4(3) asks for. Measured:

| | range | time | counties split |
|---|---|---|---|
| `-k 50 --unit precincts --max-deviation 638` | 540 | 1.5 s | 33 of 99 |
| `-k 100 --unit precincts --max-deviation 638` | 623 | 23 s | 53 of 99 |
| `-k 100 --unit blocks --max-deviation 100` | **67** | 50 s | 49 of 99 |

Precincts run out before blocks do. A House district holds 31,904 people and
precincts average 1,258, so the two halves of a cut must land in a window
narrower than one of them; at a 100-person range there are regions where no
contiguous split exists at all, which CP-SAT proves rather than merely failing
to find. Blocks average 18 people and have the slack. Iowa's own Legislative
Services Agency draws from blocks for this reason.

Block plans have no drawable geometry — 175,199 outlines — so a run also writes
`plan_<tag>_precincts.csv`, rolling each precinct up to the district holding
most of its people, for the map to display. The block CSV is the plan of record.

### Nesting

Iowa Const. art. III §35: each senate district is composed of two
representative districts. `--nested` draws the senate map first and halves each
of its districts, so the two chambers line up.

Bisection does not give this away. Splitting *kk* into `kk//2` and the rest
sends odd regions down a 1+2 branch, leaving a district with no partner — at
k=100 that happens 28 times. The senate pass runs against twice the house
tolerance, which is exactly the condition for a senate district to be halvable:
population inside `[2*lo, 2*hi]` means both halves can land in the house window.

Measured at k=100 on blocks: house range 68, senate range 42, every senate
district holding exactly two house districts, none straddling, in 45 seconds.

### Counties and cities

§42.4(3): "The number of counties and cities divided among more than one
district shall be as small as possible." Three mechanisms, in increasing order
of strength and cost.

**Sweep order** (always on). The growth sorts by county, then city, then the
unit's own position, so it takes whole counties, and whole cities inside them,
reaching for individual units only where the population target lands mid-city.
Nearly free, and worth more than anything else here: county splits fell from 84
to 33 at k=50, and city splits from 128 to 90 at k=100.

**Cut price** (always on). The exact splitter's objective prices an edge inside
a county above one between counties, and inside a city above that again, so the
same term that shortens a seam also steers it onto political boundaries.

**`--keep-cities-whole`** (opt-in, `--unit blocks` only). Each protected city
becomes a single node, so no cut can divide it — the search does not prefer
keeping the city whole, it loses the ability to split it. A city's protected
core is its largest connected run of units inside one county: a city reaching
across a county line is already divided by a boundary nobody chose, and a
detached exclave cannot be held to the main body without breaking contiguity.
Enclaves go the other way — a pocket of land ringed entirely by one city is
reachable only through it, so it is absorbed and counted in the city's
population, without which contracting the city would strand it.

Only cities up to about a third of a district are locked. Above that the node
is too coarse to land the window on: overshoot the sweep by a city worth most
of a district and the miss is tens of thousands against a window of a few
hundred, with nothing nearby fine enough to trade back. Locking *every* city,
measured, finds no legal map at all — not at k=50, and not at k=100 after
releasing the 32 largest. Cities above the cap stay free and rely on the sweep
and the price. If even the capped lock fails, the run falls back to minimising
splits rather than returning nothing.

At k=100 on blocks, nested, 1,065 cities locked:

| | cities split | city cuts |
|---|---|---|
| no city handling | 128 | 195 |
| sweep order + price | 90 | 122 |
| `--keep-cities-whole` | **66** | **103** |

The floor is 31 cuts, not zero: a city larger than a district cannot fit in
one, so it touches at least `ceil(P/hi)` of them whatever the map. Des Moines
(214,133) must touch 4 districts at k=50 and 7 at k=100. That floor is
arithmetic, and the difference between it and the achieved count is the only
part the search is answerable for — both numbers are reported.

**Counties get no equivalent ban, because it is infeasible.** 89 of 99 counties
fit inside a k=50 district, but 12 exceed half of one; contracting every county
that fits and solving finds no legal map at k=50 or at k=100. That is the
whole-county packing problem returning — once the atomic units are ~60,000
people and the window is a few hundred wide, nothing lands in it. Which is
presumably why the statute says "as small as possible" rather than "never".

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
- `build_precinct_data.py` — builds the precinct bundle from the Census VTD
  shapefile and PL 94-171
- `iowa_precincts.csv`, `iowa_precincts_adjacency.json`,
  `iowa_precincts.geojson` — 2,536 precincts, same shape as the county files
- `build_block_data.py` — builds the block bundle. Its output is 24 MB and is
  not committed; rebuild it in about 30 seconds when you want `--unit blocks`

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

### Precincts and blocks

Legislative maps need a unit smaller than the county. Both bundles take their
population from PL 94-171 directly — precincts from summary level 700, which the
Census publishes per voting district, and blocks from summary level 750 — joined
to the TIGER geometry on FIPS and VTD codes. Each build checksums against the
statewide 3,190,369 and against the level above it, and refuses to write on a
mismatch.

Do not substitute an areal split of county totals. Apportioning a county's
population across its precincts by land area assumes uniform density; measured
against the real figures it was wrong by more than the entire legal tolerance on
1,421 of 2,536 precincts, at worst reporting 34,701 people where there were
2,253. Every population-equality number computed from it would be fiction.

```bash
python3 build_precinct_data.py --vtd tl_2020_19_vtd20.shp \
    --county-csv iowa_counties.csv --outdir .
python3 build_block_data.py --blocks tl_2020_19_tabblock20.shp \
    --precinct-csv iowa_precincts.csv --vtd tl_2020_19_vtd20.shp --outdir .
```

Both download the PL 94-171 file themselves if `--pl-dir` is not given.
