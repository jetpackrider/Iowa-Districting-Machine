"""Build precinct (VTD) data for Iowa from the Census TIGER/Line shapefile.

Population comes from the 2020 Census PL 94-171 block table (`POP20` on the
TIGER2020PL tabblock20 shapefile), aggregated up to the VTD that contains each
block. Blocks nest inside VTDs by construction in the PL release, so each
block's Census-published internal point falls in exactly one precinct and the
aggregation is exact rather than areal. The build refuses to proceed unless the
result checksums against the published statewide total of 3,190,369 — the same
guard `build_data.py` applies to the county table.

Do not substitute an area-proportional split here. Distributing a county total
by land area assumes uniform density, which inflates large rural precincts and
starves dense urban ones; every population-equality number downstream would be
measuring a fiction.

Precinct names are qualified with their county ("CENTER TWP (Polk)") because
VTD names repeat statewide — Iowa has 32 precincts named WASHINGTON TWP, and
both the solver's name index and the map's outline lookup are keyed by name.

Usage:
    python build_precinct_data.py --vtd shapefile.shp --county-csv iowa_counties.csv --outdir files

Outputs:
    iowa_precincts.csv      name, county, population, x_utm, y_utm, area_km2, perim_km
    iowa_precincts_adjacency.json   rook edge list with shared border lengths
    iowa_precincts.geojson         outlines for the browser map
"""

import argparse
import csv
import json
import math
import os
from collections import defaultdict


IOWA_TOTAL = 3_190_369          # 2020 Census, published statewide total

PL_URL = ("https://www2.census.gov/programs-surveys/decennial/2020/data/"
          "01-Redistricting_File--PL_94-171/Iowa/ia2020.pl.zip")

# Pipe-delimited field positions, 2020 PL 94-171 technical documentation.
# The geo header is one record per geography; segment 1 carries the P1 table.
GEO_SUMLEV, GEO_LOGRECNO, GEO_COUNTY, GEO_VTD = 2, 7, 14, 77
SEG_LOGRECNO, SEG_P0010001 = 4, 5
SUMLEV_VTD = "700"              # state-county-voting district


def load_pl_vtd_populations(pl_dir=None):
    """Map (county FIPS, VTD code) -> 2020 population from PL 94-171.

    Summary level 700 is published per voting district, so no block
    aggregation is needed — the Census has already done it. The geo header
    supplies the codes and a logical record number; segment 1 supplies
    P0010001, total population, against that same record number.
    """
    if pl_dir is None:
        import tempfile, urllib.request, zipfile
        pl_dir = os.path.join(tempfile.gettempdir(), "ia_pl94171")
        geo = os.path.join(pl_dir, "iageo2020.pl")
        if not os.path.exists(geo):
            print("  downloading PL 94-171 redistricting file...")
            zip_path = os.path.join(tempfile.gettempdir(), "ia2020.pl.zip")
            urllib.request.urlretrieve(PL_URL, zip_path)
            with zipfile.ZipFile(zip_path) as z:
                z.extractall(pl_dir)

    # Census files are ISO-8859-1, not UTF-8.
    pops_by_record = {}
    with open(os.path.join(pl_dir, "ia000012020.pl"), encoding="latin-1") as fh:
        for ln in fh:
            f = ln.rstrip("\n").split("|")
            pops_by_record[f[SEG_LOGRECNO]] = int(f[SEG_P0010001])

    out = {}
    with open(os.path.join(pl_dir, "iageo2020.pl"), encoding="latin-1") as fh:
        for ln in fh:
            f = ln.rstrip("\n").split("|")
            if f[GEO_SUMLEV] != SUMLEV_VTD:
                continue
            out[(f[GEO_COUNTY], f[GEO_VTD])] = pops_by_record[f[GEO_LOGRECNO]]
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vtd", required=True, help="path to the VTD shapefile (.shp)")
    ap.add_argument("--county-csv", required=True, help="iowa_counties.csv with populations")
    ap.add_argument("--pl-dir", default=None,
                    help="directory holding the unzipped PL 94-171 files "
                         "(iageo2020.pl, ia000012020.pl). Downloaded if omitted")
    ap.add_argument("--outdir", default=os.path.dirname(os.path.abspath(__file__)))
    ap.add_argument("--geojson-snap", type=float, default=20.0,
                    help="grid, in metres, that outline coordinates are snapped "
                         "to. Shrinks the file without opening gaps between "
                         "neighbours, which independent simplification does")
    args = ap.parse_args(argv)

    import geopandas as gpd
    from shapely.geometry import Polygon, MultiPolygon

    print("loading VTD shapefile...")
    vtd = gpd.read_file(args.vtd).to_crs("EPSG:5070")
    print(f"  {len(vtd)} precincts")

    # Load county populations (by FIPS code — the VTD shapefile uses COUNTYFP20)
    county_pop_by_fips = {}
    county_name_by_fips = {}
    # Iowa county FIPS codes are 3-digit strings. Need a mapping from name to FIPS.
    # Build from the county shapefile that build_data.py already has.
    county_gpkg = os.path.join(os.path.dirname(args.county_csv), "iowa_counties.gpkg")
    if os.path.exists(county_gpkg):
        cgdf = gpd.read_file(county_gpkg)
        # The gpkg has county names; we need FIPS to join with VTDs
        # Actually, load the county shapefile to get FIPS -> name
        # The TIGER county file has STATEFP, COUNTYFP, NAME
        pass

    # Load county populations by name from the CSV
    county_pops = {}
    with open(args.county_csv) as fh:
        for row in csv.DictReader(fh):
            county_pops[row["county"]] = int(row["population"])

    print(f"  county populations loaded: {len(county_pops)} counties, "
          f"total {sum(county_pops.values()):,}")

    # We need to map VTD's COUNTYFP20 to county names.
    # Load the TIGER county shapefile for Iowa to get FIPS -> name.
    county_shapefile = None
    for candidate in [
        os.path.join(os.path.dirname(args.vtd), "tl_2020_19_county20.shp"),
        os.path.join(os.path.dirname(args.vtd), "tl_2020_19_county10.shp"),
    ]:
        if os.path.exists(candidate):
            county_shapefile = candidate
            break

    if county_shapefile is None:
        # Download it
        print("  downloading county shapefile for FIPS mapping...")
        import urllib.request, zipfile, io
        url = "https://www2.census.gov/geo/tiger/TIGER2020PL/STATE/19_IOWA/19/tl_2020_19_county20.zip"
        urllib.request.urlretrieve(url, "/tmp/ia_county.zip")
        with zipfile.ZipFile("/tmp/ia_county.zip") as z:
            z.extractall("/tmp/ia_county")
        county_shapefile = "/tmp/ia_county/tl_2020_19_county20.shp"

    cgdf = gpd.read_file(county_shapefile)
    fips_to_name = {}
    for _, row in cgdf.iterrows():
        fips_to_name[str(row["COUNTYFP20"]).zfill(3)] = row["NAME20"]
    print(f"  FIPS mapping: {len(fips_to_name)} counties")

    # Compute precinct geometry metrics
    print("computing precinct areas and centroids...")
    vtd["area_km2"] = vtd.geometry.area / 1e6
    vtd["perim_km"] = vtd.geometry.boundary.length / 1000.0
    vtd["centroid_x"] = vtd.geometry.centroid.x
    vtd["centroid_y"] = vtd.geometry.centroid.y

    # Real precinct population, straight from PL 94-171 summary level 700
    # (state-county-voting district). No areal apportionment anywhere.
    vtd_pops = load_pl_vtd_populations(args.pl_dir)
    print(f"  PL 94-171: {len(vtd_pops)} voting districts, "
          f"total {sum(vtd_pops.values()):,}")

    precincts = []
    unmatched = []
    for idx, row in vtd.iterrows():
        fips = str(row["COUNTYFP20"]).zfill(3)
        county_name = fips_to_name.get(fips, f"FIPS-{fips}")
        # VTD names repeat across counties (32 WASHINGTON TWPs), and both the
        # solver's name index and the map's outline lookup are name-keyed, so
        # every precinct is qualified with its county.
        raw_name = row.get("NAME20") or f"VTD-{idx}"
        name = f"{raw_name} ({county_name})"

        key = (fips, str(row["VTDST20"]))
        if key not in vtd_pops:
            unmatched.append(name)
            continue

        precincts.append({
            "name": name,
            "county": county_name,
            "fips": fips,
            "population": vtd_pops[key],
            "x_utm": round(row["centroid_x"], 1),
            "y_utm": round(row["centroid_y"], 1),
            "area_km2": round(row["area_km2"], 2),
            "perim_km": round(row["perim_km"], 2),
            "_geom": row["geometry"],
            "_idx": idx,
        })

    if unmatched:
        raise SystemExit(
            f"{len(unmatched)} precincts in the shapefile have no PL 94-171 "
            f"record: {', '.join(unmatched[:5])}...\nThe shapefile and the "
            f"population file must describe the same set of voting districts.")

    # Two independent checksums. The statewide one is the same guard
    # build_data.py applies to the county table; the per-county one confirms
    # the VTD-to-county join against a table built from a different source.
    total = sum(p["population"] for p in precincts)
    if total != IOWA_TOTAL:
        raise SystemExit(f"population checksum failed: got {total:,}, "
                         f"published statewide total is {IOWA_TOTAL:,}")

    rolled = defaultdict(int)
    for p in precincts:
        rolled[p["county"]] += p["population"]
    mismatched = {c: (rolled[c], county_pops[c])
                  for c in county_pops if rolled.get(c) != county_pops[c]}
    if mismatched:
        sample = list(mismatched.items())[:5]
        raise SystemExit(
            f"{len(mismatched)} counties disagree between the precinct roll-up "
            f"and iowa_counties.csv: {sample}")

    print(f"  total population: {total:,} (checksum OK)")
    print(f"  per-county roll-up matches iowa_counties.csv for all "
          f"{len(county_pops)} counties")

    dup = len(precincts) - len({p["name"] for p in precincts})
    if dup:
        raise SystemExit(f"{dup} precinct names are not unique after county "
                         f"qualification; the name index would collapse them")

    # Build rook adjacency
    print("computing rook adjacency (this is the slow part for 2500 precincts)...")
    geoms = [p["_geom"] for p in precincts]
    n = len(precincts)

    # Use spatial index for efficiency
    from shapely.strtree import STRtree
    tree = STRtree(geoms)

    edges = []
    seen = set()
    for i in range(n):
        for j in tree.query(geoms[i]):
            if j <= i or (i, j) in seen:
                continue
            # Check if they share a boundary segment (not just a point)
            shared = geoms[i].intersection(geoms[j])
            if shared.is_empty:
                continue
            if hasattr(shared, "length") and shared.length > 0:
                seen.add((i, j))
                edges.append([i, j, round(shared.length / 1000.0, 3)])

    print(f"  {len(edges)} rook edges")

    # Write CSV
    out = args.outdir
    csv_path = os.path.join(out, "iowa_precincts.csv")
    with open(csv_path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["precinct", "county", "population", "x_utm", "y_utm", "area_km2", "perim_km"])
        for p in precincts:
            w.writerow([p["name"], p["county"], p["population"],
                       p["x_utm"], p["y_utm"], p["area_km2"], p["perim_km"]])
    print(f"wrote {csv_path}")

    # Write adjacency
    adj_path = os.path.join(out, "iowa_precincts_adjacency.json")
    edges.sort()
    json.dump([[int(a), int(b), float(c)] for a, b, c in edges], open(adj_path, "w"))
    print(f"wrote {adj_path}")

    # Write GeoJSON for the browser map.
    #
    # Do not simplify these polygons independently. Douglas-Peucker runs over a
    # whole ring, so two precincts sharing a border keep different subsets of
    # its vertices and the shared edge pulls apart. At a 200 m tolerance that
    # left gaps of about a third of an SVG unit, invisible statewide and a 4 px
    # white river through Des Moines once zoomed in.
    #
    # Snapping to a grid shrinks the file the same way without that: the two
    # sides of a border start from identical vertices, so they round to
    # identical vertices and stay welded. Consecutive duplicates that collapse
    # out of the snap are dropped.
    print("building precinct GeoJSON...")
    gjs = []
    snap = args.geojson_snap

    def snapped(geom):
        if snap <= 0:
            return geom
        from shapely.geometry import Polygon as P, MultiPolygon as MP

        def ring(coords):
            out = []
            for x, y in coords:
                p = (round(x / snap) * snap, round(y / snap) * snap)
                if not out or p != out[-1]:
                    out.append(p)
            if len(out) > 1 and out[0] == out[-1]:
                out.pop()
            if len(out) < 3:
                return None
            # Drop exactly-collinear vertices. Snapping welds neighbours but
            # keeps every point on a straight run, and TIGER township lines
            # are mostly straight runs. The test is exact integer arithmetic
            # on grid points, and a vertex on a shared border is collinear
            # from both sides or neither, so the two sides stay welded.
            keep = []
            n = len(out)
            for i in range(n):
                ax, ay = out[i - 1]
                bx, by = out[i]
                cx, cy = out[(i + 1) % n]
                if (bx - ax) * (cy - by) != (by - ay) * (cx - bx):
                    keep.append(out[i])
            if len(keep) < 3:
                return None
            keep.append(keep[0])
            return keep

        polys = [geom] if geom.geom_type == "Polygon" else list(getattr(geom, "geoms", []))
        keep = []
        for p in polys:
            r = ring(p.exterior.coords)
            if r:
                keep.append(P(r))
        if not keep:
            return geom
        return keep[0] if len(keep) == 1 else MP(keep)

    simplified = [snapped(g) for g in geoms]

    minx, miny, maxx, maxy = float("inf"), float("inf"), float("-inf"), float("-inf")
    for i, p in enumerate(precincts):
        geom = simplified[i]
        rings = []
        if geom.geom_type == "Polygon":
            polys = [geom]
        elif geom.geom_type == "MultiPolygon":
            polys = list(geom.geoms)
        else:
            continue
        for poly in polys:
            # Snapped coordinates are whole multiples of the grid, so write
            # them as integers — a decimal point and a trailing zero on every
            # number is a fifth of the file for no information.
            coords = ([[int(round(x)), int(round(y))] for x, y in poly.exterior.coords]
                      if snap > 0 else
                      [[round(x, 1), round(y, 1)] for x, y in poly.exterior.coords])
            rings.append(coords)
            for x, y in coords:
                minx = min(minx, x); miny = min(miny, y)
                maxx = max(maxx, x); maxy = max(maxy, y)
        gjs.append({"name": p["name"], "county": p["county"], "rings": rings})

    geojson = {
        "crs": "EPSG:5070", "units": "metres",
        "bounds": [round(minx, 1), round(miny, 1), round(maxx, 1), round(maxy, 1)],
        "precincts": gjs,
    }
    gj_path = os.path.join(out, "iowa_precincts.geojson")
    with open(gj_path, "w") as fh:
        json.dump(geojson, fh, separators=(",", ":"))
    print(f"wrote {gj_path} ({len(gjs)} precincts, "
          f"{os.path.getsize(gj_path) / 1024:.0f} KB)")

    print(f"\ndone: {len(precincts)} precincts, {len(edges)} edges, "
          f"total pop {total:,}")


if __name__ == "__main__":
    raise SystemExit(main())
