"""Pre-fetch Hansen GFC tiles into the local cache as tiled, compressed Cloud Optimized GeoTIFFs.

Pick tiles by name, by bounding box, or both. Any tile in Hansen's grid works (80N to 60S, worldwide).

Usage (from the project root):
    .venv/bin/python -I scripts/fetch_tiles.py --tiles 10S_070W 00N_110E
    .venv/bin/python -I scripts/fetch_tiles.py --bbox -63 -11 -62 -10        # minx miny maxx maxy, lon/lat
    options: [--out data/hansen] [--workers 6] [--layers treecover2000 lossyear] [--dry-run]

Resumable: finished chunks are kept in data/_raw/ and skipped on restart. The API also caches
tiles on its own the first time they are requested (see deforestation_engine/tilecache.py); this script is for
warming the cache ahead of time.
"""
import argparse
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from deforestation_engine import hansen, tilecache  # noqa: E402

TILE_RE = re.compile(r"^\d{2}[NS]_\d{3}[EW]$")


def parse_tile(name):
    if not TILE_RE.match(name):
        raise argparse.ArgumentTypeError(f"{name!r} is not a Hansen tile name like 10N_000E or 10S_070W")
    return name


def resolve_tiles(tiles, bbox):
    """Union of named tiles and tiles touched by the bbox, sorted. Raises ValueError when neither is given."""
    out = set(tiles or [])
    if bbox:
        minx, miny, maxx, maxy = bbox
        if not (-180 <= minx < maxx <= 180 and -60 <= miny < maxy <= 80):
            raise ValueError("bbox must be minx miny maxx maxy within lon -180..180, lat -60..80, min below max")
        out.update(hansen.tiles_covering(minx, miny, maxx, maxy))
    if not out:
        raise ValueError("give --tiles and/or --bbox")
    return sorted(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default="data/hansen")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--layers", nargs="+", default=["lossyear", "treecover2000"])
    ap.add_argument("--tiles", nargs="+", type=parse_tile, help="tile names, e.g. 10S_070W")
    ap.add_argument("--bbox", nargs=4, type=float, metavar=("MINX", "MINY", "MAXX", "MAXY"))
    ap.add_argument("--dry-run", action="store_true", help="print the tiles that would be fetched and stop")
    a = ap.parse_args()
    try:
        tiles = resolve_tiles(a.tiles, a.bbox)
    except ValueError as e:
        ap.error(str(e))
    print("tiles:", " ".join(tiles), flush=True)
    if a.dry_run:
        return
    raw = os.path.join(os.path.dirname(a.out.rstrip("/")) or ".", "_raw")
    os.makedirs(a.out, exist_ok=True)
    for layer in a.layers:
        for tid in tiles:
            fn = f"{hansen.HANSEN_NAME}_{layer}_{tid}.tif"
            final = os.path.join(a.out, fn)
            if os.path.exists(final):
                print("have", fn, flush=True)
                continue
            print("fetch", fn, flush=True)
            tilecache.build_tile(
                f"{hansen.HANSEN_BASE}/{fn}", final, raw, a.workers,
                progress=lambda done, total, fn=fn: print(f"  {fn} {done / total:6.1%}", end="\r", flush=True),
            )
            print()
    print("ALL DONE", flush=True)


if __name__ == "__main__":
    main()
