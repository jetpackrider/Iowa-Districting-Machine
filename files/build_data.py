#!/usr/bin/env python3
"""
build_data.py -- regenerate the Iowa county data bundle from primary sources.

Outputs (into --outdir, default ./data):
    iowa_counties.csv    county, population, x_utm, y_utm, area_km2, perim_km
    iowa_adjacency.json  rook-contiguity edge list (Iowa Code 42.4(2): counties
                         that meet only at a corner point are NOT contiguous)
    iowa_counties.gpkg   county polygons (EPSG:5070) for plotting

Sources:
    population : 2020 Census PL 94-171 county table (the uploaded PDF)
    geometry   : Census cartographic boundary file cb_2020_us_county_500k

Run only if you want to rebuild; the shipped data/ bundle is already built.
"""
import argparse
import itertools
import json
import os
import re
import subprocess
import sys
import urllib.request
import zipfile

CB_URL = "https://www2.census.gov/geo/tiger/GENZ2020/shp/cb_2020_us_county_500k.zip"
IOWA_TOTAL = 3_190_369  # published statewide total, used as a checksum
MIN_SHARED_BORDER_M = 100.0  # shared boundary shorter than this = corner touch


def parse_population(pdf_path, workdir):
    """Pull county populations out of the Census PL 94-171 PDF table."""
    txt = os.path.join(workdir, "_pop.txt")
    subprocess.run(["pdftotext", "-layout", pdf_path, txt], check=True)
    pops = {}
    for line in open(txt):
        m = re.match(r"^([A-Z][A-Za-z'. ]+?) County\s+([\d,]+)\s", line)
        if m:
            name, val = m.group(1), int(m.group(2).replace(",", ""))
            if name in pops and pops[name] != val:
                raise ValueError(f"conflicting population for {name}")
            pops[name] = val
    if len(pops) != 99:
        raise ValueError(f"expected 99 counties, parsed {len(pops)}")
    if sum(pops.values()) != IOWA_TOTAL:
        raise ValueError(f"population checksum failed: {sum(pops.values())}")
    return pops


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pdf", required=True, help="2020 Census Iowa county PDF")
    ap.add_argument("--outdir", default="data")
    args = ap.parse_args()
    os.makedirs(args.outdir, exist_ok=True)

    import geopandas as gpd
    import pandas as pd

    pops = parse_population(args.pdf, args.outdir)
    print(f"populations: 99 counties, {sum(pops.values()):,} total  [checksum ok]")

    shp = os.path.join(args.outdir, "cb_2020_us_county_500k.shp")
    if not os.path.exists(shp):
        zpath = os.path.join(args.outdir, "cb_county.zip")
        print("downloading county boundaries ...")
        urllib.request.urlretrieve(CB_URL, zpath)
        with zipfile.ZipFile(zpath) as z:
            z.extractall(args.outdir)

    g = gpd.read_file(shp)
    ia = g[g.STATEFP == "19"].copy()
    ia["county"] = ia["NAME"]
    if set(ia.county) != set(pops):
        raise ValueError("county names in shapefile do not match the population table")

    ia_eq = ia.to_crs(5070)      # NAD83 / Conus Albers -- equal area, for area & perimeter
    ia_utm = ia.to_crs(26915)    # UTM 15N -- north-up metres, for the Iowa length/width test

    geoms = dict(zip(ia_eq.county, ia_eq.geometry))
    names = sorted(geoms)
    edges = []
    corner_only = 0
    for a, b in itertools.combinations(names, 2):
        ga, gb = geoms[a], geoms[b]
        if not ga.buffer(1).intersects(gb):
            continue
        # a shared *line* is contiguity; a shared *point* is not (Iowa Code 42.4(2))
        shared = ga.intersection(gb).length
        if shared > MIN_SHARED_BORDER_M:
            edges.append([a, b, round(shared / 1000.0, 4)])
        else:
            corner_only += 1
    print(f"adjacency: {len(edges)} rook edges  ({corner_only} corner-only pairs excluded)")

    cen = dict(zip(ia_utm.county, ia_utm.geometry.centroid))
    rows = []
    for n in names:
        rows.append({
            "county": n,
            "population": pops[n],
            "x_utm": round(cen[n].x, 1),
            "y_utm": round(cen[n].y, 1),
            "area_km2": round(geoms[n].area / 1e6, 3),
            "perim_km": round(geoms[n].length / 1e3, 3),
        })
    pd.DataFrame(rows).to_csv(os.path.join(args.outdir, "iowa_counties.csv"), index=False)
    json.dump(sorted(edges), open(os.path.join(args.outdir, "iowa_adjacency.json"), "w"),
              indent=0)
    ia_eq[["county", "geometry"]].to_file(
        os.path.join(args.outdir, "iowa_counties.gpkg"), driver="GPKG")
    print(f"wrote data bundle to {args.outdir}/")


if __name__ == "__main__":
    sys.exit(main())
