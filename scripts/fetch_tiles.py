"""Download Hansen GFC tiles with parallel ranged requests and convert them to
tiled, compressed Cloud Optimized GeoTIFFs for fast local windowed reads.

Usage (from the project root):
    .venv/bin/python -I scripts/fetch_tiles.py [--out data/hansen] [--workers 6]
        [--layers treecover2000 lossyear] [--tiles 20N_000E ...]

Resumable: finished chunks are kept in data/_raw/ and skipped on restart.
"""
import argparse
import os
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

BASE = "https://storage.googleapis.com/earthenginepartners-hansen/GFC-2025-v1.13"
NAME = "Hansen_GFC-2025-v1.13"
NIGERIA_TILES = ["20N_000E", "20N_010E", "10N_000E", "10N_010E"]
CHUNK = 4 * 1024 * 1024


def size_of(url):
    req = urllib.request.Request(url, method="HEAD")
    with urllib.request.urlopen(req, timeout=60) as r:
        return int(r.headers["Content-Length"])


def get_chunk(url, start, end, path, tries=8):
    want = end - start + 1
    if os.path.exists(path) and os.path.getsize(path) == want:
        return want
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers={"Range": f"bytes={start}-{end}"})
            with urllib.request.urlopen(req, timeout=60) as r:
                data = r.read()
            if len(data) != want:
                raise IOError(f"short read {len(data)} != {want}")
            with open(path + ".tmp", "wb") as f:
                f.write(data)
            os.replace(path + ".tmp", path)
            return want
        except Exception as e:  # noqa: BLE001 - retry any transient network error
            print(f"retry {attempt + 1} {os.path.basename(path)}: {e}", file=sys.stderr, flush=True)
    raise RuntimeError(f"gave up on {path}")


def download(url, dest, workers):
    total = size_of(url)
    chunkdir = dest + ".chunks"
    os.makedirs(chunkdir, exist_ok=True)
    jobs = []
    for i, start in enumerate(range(0, total, CHUNK)):
        end = min(start + CHUNK, total) - 1
        jobs.append((start, end, os.path.join(chunkdir, f"{i:05d}")))
    done = 0
    with ThreadPoolExecutor(workers) as ex:
        futs = [ex.submit(get_chunk, url, s, e, p) for s, e, p in jobs]
        for f in as_completed(futs):
            done += f.result()
            print(f"  {os.path.basename(dest)} {done / total:6.1%}", end="\r", flush=True)
    with open(dest + ".part", "wb") as out:
        for _, _, p in jobs:
            with open(p, "rb") as f:
                out.write(f.read())
    if os.path.getsize(dest + ".part") != total:
        raise RuntimeError("assembled size mismatch")
    os.replace(dest + ".part", dest)
    for _, _, p in jobs:
        os.remove(p)
    os.rmdir(chunkdir)
    print()


def to_cog(src, dst):
    import rasterio.shutil

    rasterio.shutil.copy(
        src, dst, driver="COG", compress="DEFLATE", predictor=2, blocksize=512, overviews="NONE",
        num_threads="ALL_CPUS",
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="data/hansen")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--layers", nargs="+", default=["lossyear", "treecover2000"])
    ap.add_argument("--tiles", nargs="+", default=NIGERIA_TILES)
    a = ap.parse_args()
    raw = os.path.join(os.path.dirname(a.out.rstrip("/")) or ".", "_raw")
    os.makedirs(a.out, exist_ok=True)
    os.makedirs(raw, exist_ok=True)
    for layer in a.layers:
        for tid in a.tiles:
            fn = f"{NAME}_{layer}_{tid}.tif"
            final = os.path.join(a.out, fn)
            if os.path.exists(final):
                print("have", fn, flush=True)
                continue
            src = os.path.join(raw, fn)
            if not os.path.exists(src):
                print("download", fn, flush=True)
                download(f"{BASE}/{fn}", src, a.workers)
            print("convert", fn, flush=True)
            to_cog(src, final + ".part")
            os.replace(final + ".part", final)
            os.remove(src)
    print("ALL DONE", flush=True)


if __name__ == "__main__":
    main()
