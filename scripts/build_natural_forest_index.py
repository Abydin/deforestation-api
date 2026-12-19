"""Build deforestation_engine/natural_forest_index.json: where every Natural Forests of the World 2020 tile sits.

The bucket has no manifest. Files are named raster_<utm zone><mgrs lat band>_10_<row>_<col>.tif, each zone and band
is cut into a 10 x 10 grid, but the cut lines are rounded to the 512 pixel block size so tile sizes differ. Row and
column edges are shared by every tile in the same row or column, so reading the header of one tile per row and one
per column recovers the whole grid. The script checks that those edges are consistent, then spot checks random tiles.

Usage:  .venv/bin/python scripts/build_natural_forest_index.py [--check N]
Needs network. Takes a few minutes. Writes deforestation_engine/natural_forest_index.json.
"""
import argparse
import json
import random
import re
import sys
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import rasterio

BUCKET = "forest_typology"
PREFIX = "natural_forest_2020_v1_0/"
BASE = f"https://storage.googleapis.com/{BUCKET}/{PREFIX}"
OUT = Path(__file__).resolve().parent.parent / "deforestation_engine" / "natural_forest_index.json"
NAME = re.compile(r"raster_(\d+)([A-Z])_10_(\d)_(\d)\.tif$")


def list_tiles():
    names, tok = [], None
    while True:
        url = f"https://storage.googleapis.com/storage/v1/b/{BUCKET}/o?prefix={PREFIX}&maxResults=1000&fields=items(name),nextPageToken"
        if tok:
            url += f"&pageToken={tok}"
        d = json.load(urllib.request.urlopen(url, timeout=60))
        names += [i["name"] for i in d.get("items", [])]
        tok = d.get("nextPageToken")
        if not tok:
            return names


def bounds(zone, band, i, j):
    for attempt in range(4):
        try:
            with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", CPL_VSIL_CURL_ALLOWED_EXTENSIONS=".tif", GDAL_HTTP_TIMEOUT="60"):
                with rasterio.open(f"{BASE}raster_{zone}{band}_10_{i}_{j}.tif") as ds:
                    epsg = ds.crs.to_epsg()
                    want = (32600 if band >= "N" else 32700) + zone
                    if epsg != want:
                        raise SystemExit(f"{zone}{band} {i}_{j}: crs {epsg}, expected {want}")
                    b = ds.bounds
                    return b.left, b.bottom, b.right, b.top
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
        left, bottom, right, top = bounds(zone, band, i, j)
        for store, key, val in ((x, j, [left, right]), (y, i, [top, bottom])):
            if key in store and store[key] != val:
                raise SystemExit(f"{zone}{band}: inconsistent edges for index {key}: {store[key]} vs {val}")
            store[key] = val
    mask = 0
    for i, j in tiles:
        mask |= 1 << (i * 10 + j)
    return f"{zone}{band}", {
        "x": [x.get(j) for j in range(10)],
        "y": [y.get(i) for i in range(10)],
        "t": format(mask, "x"),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", type=int, default=300, help="random tiles to verify against their own header")
    args = ap.parse_args()
    groups = defaultdict(list)
    names = list_tiles()
    for n in names:
        m = NAME.search(n)
        if not m:
            raise SystemExit(f"unexpected object name {n}")
        groups[(int(m[1]), m[2])].append((int(m[3]), int(m[4])))
    print(f"{len(names)} tiles in {len(groups)} zone/band groups", file=sys.stderr)
    with ThreadPoolExecutor(24) as pool:
        index = dict(pool.map(build_group, groups.items()))
    idx = {"source": f"gs://{BUCKET}/{PREFIX.rstrip('/')}", "tile_count": len(names), "groups": dict(sorted(index.items()))}
    OUT.write_text(json.dumps(idx, separators=(",", ":")))
    print(f"wrote {OUT} ({OUT.stat().st_size} bytes)", file=sys.stderr)

    sample = random.Random(1).sample(sorted((z, b, i, j) for (z, b), t in groups.items() for i, j in t), min(args.check, len(names)))

    def verify(t):
        z, b, i, j = t
        g = idx["groups"][f"{z}{b}"]
        got = bounds(z, b, i, j)
        want = (g["x"][j][0], g["y"][i][1], g["x"][j][1], g["y"][i][0])
        return None if got == want else (t, got, want)

    with ThreadPoolExecutor(24) as pool:
        bad = [r for r in pool.map(verify, sample) if r]
    print(f"spot check: {len(sample) - len(bad)}/{len(sample)} tiles match their header", file=sys.stderr)
    if bad:
        print(bad[:5], file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
