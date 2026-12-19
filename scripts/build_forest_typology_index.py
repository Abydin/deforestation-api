"""Build deforestation_engine/forest_typology_index.json: where every Forest Typology (ForTy) v2 beta tile sits.

The bucket (gs://nature-trace, public, anonymous) has no manifest. Files are named
export_rasters/forest_typology/v2_beta/<year>/raster_<utm zone><mgrs lat band>_20_<row>_<col>.tif, each zone and band is cut
into a 20 x 20 grid, and the cut lines are rounded to the 512 pixel block size so tile sizes differ. Row and column edges are
shared by every tile in the same row or column, so reading the header of one tile per row and one per column recovers the whole grid.

The script does three things and stops with an error if any of them fails:
1. lists every year (2017 to 2025) and checks that all nine years hold exactly the same file names, so ONE index serves all years;
2. reads one header per row and per column of the reference year and checks that the edges are consistent;
3. spot checks random (year, tile) pairs against their own header (edges, 7 uint8 bands, nodata 255, UTM CRS), so a year
   whose grid differs would be caught.

Orientation: every tile checked is stored south-up (positive y pixel size, row 0 at the south edge, geotransform honoured by GDAL), so the
index records geographic extents (west, south, east, north), never raw bounds order. forest_typology.py reads with the file's own transform.

Usage:  .venv/bin/python scripts/build_forest_typology_index.py [--check N]
Needs network. Takes a few minutes. Writes deforestation_engine/forest_typology_index.json.
"""
import argparse
import json
import random
import re
import sys
import time
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import rasterio

BUCKET = "nature-trace"
PREFIX = "export_rasters/forest_typology/v2_beta/"
YEARS = list(range(2017, 2026))
REF_YEAR = 2025
GRID = 20
BASE = f"https://storage.googleapis.com/{BUCKET}/{PREFIX}"
OUT = Path(__file__).resolve().parent.parent / "deforestation_engine" / "forest_typology_index.json"
NAME = re.compile(rf"raster_(\d+)([A-Z])_{GRID}_(\d+)_(\d+)\.tif$")


def list_year(year):
    """The file names under one year folder (without the folder)."""
    names, tok = [], None
    while True:
        url = f"https://storage.googleapis.com/storage/v1/b/{BUCKET}/o?prefix={PREFIX}{year}/&maxResults=1000&fields=items(name),nextPageToken"
        if tok:
            url += f"&pageToken={tok}"
        for attempt in range(4):
            try:
                d = json.load(urllib.request.urlopen(url, timeout=60))
                break
            except OSError:
                if attempt == 3:
                    raise
                time.sleep(2)
        names += [i["name"].rsplit("/", 1)[-1] for i in d.get("items", [])]
        tok = d.get("nextPageToken")
        if not tok:
            return year, sorted(names)


def open_header(year, zone, band, i, j):
    url = f"{BASE}{year}/raster_{zone}{band}_{GRID}_{i}_{j}.tif"
    for attempt in range(4):
        try:
            with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", CPL_VSIL_CURL_ALLOWED_EXTENSIONS=".tif", GDAL_HTTP_TIMEOUT="60"):
                with rasterio.open(url) as ds:
                    want = (32600 if band >= "N" else 32700) + zone
                    if ds.crs.to_epsg() != want:
                        raise SystemExit(f"{year} {zone}{band} {i}_{j}: crs {ds.crs.to_epsg()}, expected {want}")
                    if ds.count != 7 or set(ds.dtypes) != {"uint8"} or set(ds.nodatavals) != {255.0}:
                        raise SystemExit(f"{year} {zone}{band} {i}_{j}: expected 7 uint8 bands with nodata 255, got {ds.count} {ds.dtypes} {ds.nodatavals}")
                    b = ds.bounds
                    # These rasters are stored south-up (positive y pixel size), so rasterio reports bottom > top. Edges are recorded as
                    # geographic extents: west, south, east, north.
                    return min(b.left, b.right), min(b.bottom, b.top), max(b.left, b.right), max(b.bottom, b.top)
        except rasterio.errors.RasterioError:
            if attempt == 3:
                raise
    return None


def cover(tiles):
    """Smallest greedy set of tiles that touches every row and every column present."""
    rows, cols = {i for i, _ in tiles}, {j for _, j in tiles}
    chosen = []
    for i, j in sorted(tiles):
        if i in rows or j in cols:
            chosen.append((i, j))
            rows.discard(i)
            cols.discard(j)
    return chosen


def build_group(item):
    (zone, band), tiles = item
    x, y = {}, {}
    for i, j in cover(tiles):
        left, bottom, right, top = open_header(REF_YEAR, zone, band, i, j)
        for store, key, val in ((x, j, [left, right]), (y, i, [top, bottom])):
            if key in store and store[key] != val:
                raise SystemExit(f"{zone}{band}: inconsistent edges for index {key}: {store[key]} vs {val}")
            store[key] = val
    mask = 0
    for i, j in tiles:
        mask |= 1 << (i * GRID + j)
    return f"{zone}{band}", {
        "x": [x.get(j) for j in range(GRID)],
        "y": [y.get(i) for i in range(GRID)],
        "t": format(mask, "x"),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", type=int, default=400, help="random (year, tile) pairs to verify against their own header")
    args = ap.parse_args()
    with ThreadPoolExecutor(len(YEARS)) as pool:
        listing = dict(pool.map(list_year, YEARS))
    ref = listing[REF_YEAR]
    for y, names in listing.items():
        print(f"{y}: {len(names)} files, same names as {REF_YEAR}: {names == ref}", file=sys.stderr)
        if names != ref:
            raise SystemExit(f"year {y} has different tile names than {REF_YEAR}: one shared index would be wrong")
    groups = defaultdict(list)
    for n in ref:
        m = NAME.search(n)
        if not m:
            raise SystemExit(f"unexpected object name {n}")
        if int(m[3]) >= GRID or int(m[4]) >= GRID:
            raise SystemExit(f"row or column outside the {GRID} x {GRID} grid: {n}")
        groups[(int(m[1]), m[2])].append((int(m[3]), int(m[4])))
    print(f"{len(ref)} tiles per year in {len(groups)} zone/band groups", file=sys.stderr)
    with ThreadPoolExecutor(24) as pool:
        index = dict(pool.map(build_group, groups.items()))
    idx = {"source": f"gs://{BUCKET}/{PREFIX}<year>", "years": [YEARS[0], YEARS[-1]], "grid": GRID, "tile_count": len(ref), "groups": dict(sorted(index.items()))}
    OUT.write_text(json.dumps(idx, separators=(",", ":")))
    print(f"wrote {OUT} ({OUT.stat().st_size} bytes)", file=sys.stderr)

    rng = random.Random(1)
    all_tiles = sorted((z, b, i, j) for (z, b), t in groups.items() for i, j in t)
    sample = [(rng.choice(YEARS), *rng.choice(all_tiles)) for _ in range(min(args.check, len(ref)))]

    def verify(t):
        y, z, b, i, j = t
        g = idx["groups"][f"{z}{b}"]
        got = open_header(y, z, b, i, j)
        want = (g["x"][j][0], g["y"][i][1], g["x"][j][1], g["y"][i][0])
        return None if got == want else (t, got, want)

    with ThreadPoolExecutor(24) as pool:
        bad = [r for r in pool.map(verify, sample) if r]
    print(f"spot check across all years: {len(sample) - len(bad)}/{len(sample)} tiles match their header", file=sys.stderr)
    if bad:
        print(bad[:5], file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
