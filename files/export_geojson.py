"""Export county polygons from the geopackage to GeoJSON, once.

The solver itself needs only ortools. Geometry was the reason geopandas had to
be installed at runtime, and geopandas drags in GDAL, pyogrio and pyproj, which
is the most fragile part of the install on Windows. Running this once turns the
geopackage into a plain JSON file that both the browser and the solver can read
with no geometry library at all.

Coordinates stay in EPSG:5070 (Conus Albers, metres) rather than lat/lon: the
browser can then draw them with a linear transform instead of reprojecting, and
Reock stays correct because area and radius share units.

    python export_geojson.py --datadir . [--tolerance 250]
"""

import argparse
import json
import os


def rings(geom):
    """Polygon and MultiPolygon to a list of coordinate rings."""
    if geom.geom_type == "Polygon":
        polys = [geom]
    elif geom.geom_type == "MultiPolygon":
        polys = list(geom.geoms)
    else:
        raise ValueError(f"unexpected geometry {geom.geom_type}")
    out = []
    for p in polys:
        out.append([[round(x, 1), round(y, 1)] for x, y in p.exterior.coords])
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--datadir", default=os.path.dirname(os.path.abspath(__file__)))
    ap.add_argument("--tolerance", type=float, default=25.0,
                    help="Douglas-Peucker tolerance in metres (default 25, which "
                         "keeps the Mississippi and Missouri detail at 84 KB). The "
                         "source is already generalised; this only trims what the "
                         "screen cannot resolve. Areas and perimeters are NOT taken "
                         "from here, so metrics are unaffected.")
    args = ap.parse_args(argv)

    import geopandas as gpd

    src = os.path.join(args.datadir, "iowa_counties.gpkg")
    gdf = gpd.read_file(src).to_crs("EPSG:5070")
    if args.tolerance > 0:
        gdf["geometry"] = gdf.geometry.simplify(args.tolerance, preserve_topology=True)

    minx, miny, maxx, maxy = gdf.total_bounds
    counties = []
    for _, row in gdf.iterrows():
        counties.append({"name": row["county"], "rings": rings(row.geometry)})
    counties.sort(key=lambda c: c["name"])

    out = {
        "crs": "EPSG:5070",
        "units": "metres",
        "bounds": [round(minx, 1), round(miny, 1), round(maxx, 1), round(maxy, 1)],
        "counties": counties,
    }
    dst = os.path.join(args.datadir, "iowa_counties.geojson")
    with open(dst, "w") as fh:
        json.dump(out, fh, separators=(",", ":"))

    pts = sum(len(r) for c in counties for r in c["rings"])
    print(f"wrote {dst}")
    print(f"  {len(counties)} counties, {pts:,} points, "
          f"{os.path.getsize(dst) / 1024:.0f} KB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
