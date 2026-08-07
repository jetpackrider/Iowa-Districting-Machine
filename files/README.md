# Iowa congressional redistricting generator

Draws a legal Iowa congressional map from whole counties for any district count
you ask for. Iowa is the rare state where this is a clean combinatorial problem:
counties are never split, so a map is just a partition of the 99 counties.

```bash
python3 iowa_redistrict.py -k 4
python3 iowa_redistrict.py -k 3 --max-deviation 50 --seed 7
python3 iowa_redistrict.py -k 6 --max-deviation 8000        # Iowa's actual 1% rule
python3 iowa_redistrict.py -k 4 --time-limit 300 --no-county-labels
```

Every run writes a PNG map (districts coloured, all 99 counties outlined and
labelled), a `county,district,population` CSV, and a JSON metrics file.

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
- `data/iowa_counties.csv` — population, centroid, area, perimeter per county
- `data/iowa_adjacency.json` — rook edge list with shared border lengths in km
- `data/iowa_counties.gpkg` — county polygons, EPSG:5070
- `out/` — example outputs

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
