"""Build census-block data for Iowa, the granularity legislative maps need.

Precincts are too coarse for a 100-district map. A House district holds about
31,904 people and precincts average 1,258, so a district is a couple of dozen
of them and the two halves of a cut have to land in a window narrower than one
precinct. That is a subset-sum problem over lumpy items, and some regions have
no contiguous split inside the window at any tolerance the search can reach --
CP-SAT proves it, rather than merely failing to find one. Iowa's own Legislative
Services Agency draws from blocks for exactly this reason.

Blocks are 175,199 units averaging 18 people, which turns that subset-sum back
into something with slack. They are only needed where a cut has to land, so
bisection descends to them per region; the parent precinct recorded here is
what makes that possible.

Population is PL 94-171 summary level 750, joined to the TIGER block shapefile
on GEOID. Same checksums as the precinct build: statewide total, and a
roll-up per parent precinct against iowa_precincts.csv.

No GeoJSON is written. The browser draws precincts; 175,199 outlines would be
tens of megabytes and nothing would render them.

Usage:
    python build_block_data.py --blocks tl_2020_19_tabblock20.shp \\
        --precinct-csv iowa_precincts.csv --outdir files

Outputs:
    iowa_blocks.csv              geoid, precinct, county, population, x_utm,
                                 y_utm, area_km2, perim_km
    iowa_blocks_adjacency.json   rook edge list with shared border lengths
"""

import argparse
import csv
import json
import os
import sys
import time
from collections import defaultdict

IOWA_TOTAL = 3_190_369

PL_URL = ("https://www2.census.gov/programs-surveys/decennial/2020/data/"
          "01-Redistricting_File--PL_94-171/Iowa/ia2020.pl.zip")

GEO_SUMLEV, GEO_LOGRECNO, GEO_GEOCODE, GEO_COUNTY, GEO_VTD = 2, 7, 9, 14, 77
GEO_PLACE, GEO_NAME = 29, 86
SEG_LOGRECNO, SEG_P0010001 = 4, 5
SUMLEV_BLOCK = "750"
SUMLEV_PLACE = "160"
NO_PLACE = "99999"          # the code for "not in any incorporated place"


def load_pl_blocks(pl_dir=None):
    """Map block GEOID -> (population, county FIPS, VTD code).

    Blocks nest inside voting districts in the PL release, so the geo header
    carries the parent VTD on every block record. That is the link the
    shapefile itself does not provide.
    """
    if pl_dir is None:
        import tempfile, urllib.request, zipfile
        pl_dir = os.path.join(tempfile.gettempdir(), "ia_pl94171")
        if not os.path.exists(os.path.join(pl_dir, "iageo2020.pl")):
            print("  downloading PL 94-171 redistricting file...")
            zp = os.path.join(tempfile.gettempdir(), "ia2020.pl.zip")
            urllib.request.urlretrieve(PL_URL, zp)
            with zipfile.ZipFile(zp) as z:
                z.extractall(pl_dir)

    pops = {}
    with open(os.path.join(pl_dir, "ia000012020.pl"), encoding="latin-1") as fh:
        for ln in fh:
            f = ln.rstrip("\n").split("|")
            pops[f[SEG_LOGRECNO]] = int(f[SEG_P0010001])

    # Incorporated place names, so a block can say which city it is in.
    # §42.4(3) counts split cities as well as split counties, and blocks nest
    # inside places, so the geo header carries the parent place on every
    # block record — no spatial join and no place shapefile needed.
    city_name = {}
    out = {}
    with open(os.path.join(pl_dir, "iageo2020.pl"), encoding="latin-1") as fh:
        for ln in fh:
            f = ln.rstrip("\n").split("|")
            if f[GEO_SUMLEV] == SUMLEV_PLACE:
                city_name[f[GEO_PLACE]] = f[GEO_NAME]
            elif f[GEO_SUMLEV] == SUMLEV_BLOCK:
                out[f[GEO_GEOCODE]] = (pops[f[GEO_LOGRECNO]], f[GEO_COUNTY],
                                       f[GEO_VTD], f[GEO_PLACE])
    return out, city_name


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--blocks", required=True, help="TIGER tabblock20 shapefile (.shp)")
    ap.add_argument("--precinct-csv", required=True,
                    help="iowa_precincts.csv, for parent names and the roll-up check")
    ap.add_argument("--vtd", required=True,
                    help="VTD shapefile, to map (county, VTD code) to precinct name")
    ap.add_argument("--pl-dir", default=None)
    ap.add_argument("--outdir", default=os.path.dirname(os.path.abspath(__file__)))
    ap.add_argument("--drop-empty", action="store_true",
                    help="omit zero-population blocks. They are mostly water and "
                         "right-of-way; dropping them shrinks the graph by about "
                         "a third but can disconnect precincts across a river, so "
                         "it is off by default")
    args = ap.parse_args(argv)

    import geopandas as gpd
    from shapely.strtree import STRtree

    t0 = time.time()
    print("loading PL 94-171 block table...")
    pl, city_name = load_pl_blocks(args.pl_dir)
    print(f"  {len(pl):,} block records, total {sum(v[0] for v in pl.values()):,}")
    print(f"  {len(city_name):,} incorporated places")

    # (county FIPS, VTD code) -> the county-qualified precinct name used
    # everywhere else. Rebuilt from the same two sources as the precinct file
    # so the names cannot drift apart.
    print("loading VTD shapefile for parent names...")
    vtd = gpd.read_file(args.vtd)
    county_of_fips = {}
    cty_path = os.path.join(os.path.dirname(args.vtd), "tl_2020_19_county20.shp")
    if not os.path.exists(cty_path):
        cty_path = os.path.join("/tmp/ia_county", "tl_2020_19_county20.shp")
    cgdf = gpd.read_file(cty_path)
    for _, r in cgdf.iterrows():
        county_of_fips[str(r["COUNTYFP20"]).zfill(3)] = r["NAME20"]
    parent_name = {}
    for _, r in vtd.iterrows():
        fips = str(r["COUNTYFP20"]).zfill(3)
        cname = county_of_fips.get(fips, f"FIPS-{fips}")
        parent_name[(fips, str(r["VTDST20"]))] = f"{r['NAME20']} ({cname})"
    print(f"  {len(parent_name):,} precinct names")

    known = {r["precinct"] for r in csv.DictReader(open(args.precinct_csv))}
    precinct_pop = {}
    for r in csv.DictReader(open(args.precinct_csv)):
        precinct_pop[r["precinct"]] = int(r["population"])

    print("loading block shapefile (this is the big one)...")
    blk = gpd.read_file(args.blocks).to_crs("EPSG:5070")
    print(f"  {len(blk):,} block polygons  [{time.time() - t0:.0f}s]")

    print("computing block geometry...")
    blk["area_km2"] = blk.geometry.area / 1e6
    blk["perim_km"] = blk.geometry.boundary.length / 1000.0
    cent = blk.geometry.centroid
    blk["cx"], blk["cy"] = cent.x, cent.y

    records, missing = [], 0
    for geoid, area, perim, cx, cy, geom in zip(
            blk["GEOID20"], blk["area_km2"], blk["perim_km"],
            blk["cx"], blk["cy"], blk.geometry):
        hit = pl.get(geoid)
        if hit is None:
            missing += 1
            continue
        pop, fips, vtdcode, placecode = hit
        parent = parent_name.get((fips, vtdcode))
        if parent is None or parent not in known:
            missing += 1
            continue
        if args.drop_empty and pop == 0:
            continue
        records.append({
            "geoid": geoid, "precinct": parent,
            "county": county_of_fips.get(fips, f"FIPS-{fips}"),
            # Empty for the 19% of Iowans who live outside any incorporated
            # place; those blocks are never held together as a city.
            "city": "" if placecode in ("", NO_PLACE)
                    else city_name.get(placecode, f"PLACE-{placecode}"),
            "population": pop,
            "x_utm": round(cx, 1), "y_utm": round(cy, 1),
            "area_km2": round(area, 4), "perim_km": round(perim, 4),
            "_geom": geom,
        })
    if missing:
        print(f"  note: {missing:,} shapefile blocks had no PL record or no "
              f"known parent precinct (water-only blocks and boundary slivers)")

    total = sum(r["population"] for r in records)
    if not args.drop_empty and total != IOWA_TOTAL:
        sys.exit(f"population checksum failed: {total:,} vs {IOWA_TOTAL:,}")
    print(f"  {len(records):,} blocks, total population {total:,} (checksum OK)")

    rolled = defaultdict(int)
    for r in records:
        rolled[r["precinct"]] += r["population"]
    bad = {p for p, v in precinct_pop.items() if rolled.get(p, 0) != v}
    if bad and not args.drop_empty:
        sample = [(p, rolled.get(p, 0), precinct_pop[p]) for p in list(bad)[:5]]
        sys.exit(f"{len(bad)} precincts disagree with the block roll-up: {sample}")
    print(f"  per-precinct roll-up matches for all {len(precinct_pop):,} precincts")

    print(f"computing rook adjacency over {len(records):,} blocks...")
    geoms = [r["_geom"] for r in records]
    tree = STRtree(geoms)
    edges = []
    for i, g in enumerate(geoms):
        for j in tree.query(g):
            j = int(j)
            if j <= i:
                continue
            shared = g.intersection(geoms[j])
            if shared.is_empty:
                continue
            length = getattr(shared, "length", 0.0)
            if length > 0:
                edges.append([i, j, round(length / 1000.0, 4)])
        if i % 20000 == 0 and i:
            print(f"    {i:,}/{len(geoms):,}  {len(edges):,} edges  "
                  f"[{time.time() - t0:.0f}s]")
    print(f"  {len(edges):,} rook edges  [{time.time() - t0:.0f}s]")

    out = args.outdir
    csv_path = os.path.join(out, "iowa_blocks.csv")
    with open(csv_path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["geoid", "precinct", "county", "city", "population",
                    "x_utm", "y_utm", "area_km2", "perim_km"])
        for r in records:
            w.writerow([r["geoid"], r["precinct"], r["county"], r["city"],
                        r["population"], r["x_utm"], r["y_utm"],
                        r["area_km2"], r["perim_km"]])
    print(f"wrote {csv_path} ({os.path.getsize(csv_path) / 1e6:.1f} MB)")

    adj_path = os.path.join(out, "iowa_blocks_adjacency.json")
    edges.sort()
    with open(adj_path, "w") as fh:
        json.dump(edges, fh, separators=(",", ":"))
    print(f"wrote {adj_path} ({os.path.getsize(adj_path) / 1e6:.1f} MB)")

    print(f"\ndone: {len(records):,} blocks, {len(edges):,} edges, "
          f"total pop {total:,}  [{time.time() - t0:.0f}s]")


if __name__ == "__main__":
    raise SystemExit(main())
