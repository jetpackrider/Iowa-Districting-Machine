"""Per-county census block outlines, so a block plan can be drawn as it is.

The map has always shown precincts. A block plan is rolled up to them -- each
precinct taking the district that holds most of its people -- which is a
picture that is wrong wherever a precinct is genuinely divided, and always
wrong in the flattering direction. A k=100 block plan divides 44 precincts,
so 44 places on that map show a tidiness the plan does not have.

Statewide block outlines are not the answer: 175,199 shapes is tens of
megabytes and nothing a browser should be asked to hold. But one county is a
few thousand, which is the same order as the precinct file already loaded, and
one county is also the unit the redraw tool works in. So this writes one file
per county, to be fetched only for the county being looked at.

    python export_block_geojson.py --blocks tl_2020_19_tabblock20.shp \\
        --datadir files [--tolerance 10]

Output: files/blocks/<County>.json, each {crs, units, bounds, blocks:[...]},
matching the shape of iowa_precincts.geojson so the map can read either.
"""

import argparse
import json
import os
import sys


def rings(geom):
    """Exterior rings as flat coordinate lists, rounded to the metre."""
    out = []
    geoms = geom.geoms if geom.geom_type == "MultiPolygon" else [geom]
    for g in geoms:
        if g.is_empty:
            continue
        out.append([[round(x, 1), round(y, 1)] for x, y in g.exterior.coords])
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--blocks", required=True, help="TIGER tabblock20 shapefile")
    ap.add_argument("--datadir", default=os.path.dirname(os.path.abspath(__file__)))
    ap.add_argument("--tolerance", type=float, default=10.0,
                    help="Douglas-Peucker tolerance in metres. Blocks are small "
                         "and often follow streets, so this is tighter than the "
                         "25 m the county and precinct files use (default 10)")
    args = ap.parse_args(argv)

    import geopandas as gpd
    import pandas as pd

    # The block table is the authority on which blocks exist and what county
    # each belongs to. Reading county from it rather than from the shapefile
    # keeps the outlines keyed exactly as the plans are.
    import csv
    county_of = {}
    with open(os.path.join(args.datadir, "iowa_blocks.csv")) as fh:
        for row in csv.DictReader(fh):
            county_of[row["geoid"]] = row["county"]
    print(f"block table: {len(county_of):,} blocks")

    gdf = gpd.read_file(args.blocks, columns=["GEOID20", "geometry"])
    gdf = gdf.to_crs("EPSG:5070")
    print(f"shapefile:   {len(gdf):,} shapes")

    gdf["county"] = gdf["GEOID20"].map(county_of)
    missing = int(gdf["county"].isna().sum())
    if missing:
        print(f"  {missing:,} shapes are not in the block table; dropping them")
        gdf = gdf[gdf["county"].notna()]
    absent = set(county_of) - set(gdf["GEOID20"])
    if absent:
        raise SystemExit(f"{len(absent):,} blocks in the table have no shape, "
                         f"first few: {sorted(absent)[:3]}")

    if args.tolerance > 0:
        gdf["geometry"] = gdf.geometry.simplify(args.tolerance, preserve_topology=True)

    out_dir = os.path.join(args.datadir, "blocks")
    os.makedirs(out_dir, exist_ok=True)
    total_bytes = 0
    counties = sorted(gdf["county"].unique())
    for i, county in enumerate(counties, 1):
        part = gdf[gdf["county"] == county]
        minx, miny, maxx, maxy = part.total_bounds
        blocks = [{"name": row.GEOID20, "county": county, "rings": rings(row.geometry)}
                  for row in part.itertuples()]
        blocks.sort(key=lambda b: b["name"])
        blob = {
            "crs": "EPSG:5070",
            "units": "metres",
            "bounds": [round(minx, 1), round(miny, 1), round(maxx, 1), round(maxy, 1)],
            "blocks": blocks,
        }
        path = os.path.join(out_dir, f"{county}.json")
        with open(path, "w") as fh:
            json.dump(blob, fh, separators=(",", ":"))
        size = os.path.getsize(path)
        total_bytes += size
        if i % 20 == 0 or size > 2_000_000:
            print(f"  {county:<14} {len(blocks):>6,} blocks  {size/1024:>7,.0f} KB")

    print(f"\nwrote {len(counties)} files to {out_dir}")
    print(f"total {total_bytes/1024/1024:.1f} MB, "
          f"largest {max(os.path.getsize(os.path.join(out_dir, f)) for f in os.listdir(out_dir))/1024:,.0f} KB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
