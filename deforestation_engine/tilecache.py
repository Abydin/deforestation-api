"""Cache Hansen tiles on first use, in the background, bounded by a size limit.

The first request for a tile that is not in the cache is answered over plain HTTP, exactly as
before. Meanwhile one background worker downloads that tile (parallel ranged requests), converts
it to a tiled, compressed Cloud Optimized GeoTIFF and moves it into the cache folder atomically.
Later requests find the local file. Nothing here may raise into a request: any failure (no disk
space, read-only folder, network fault, size limit reached) is logged, the tile is skipped for a
while, and requests keep using HTTP.

Env: HANSEN_AUTOCACHE=0 turns it off, HANSEN_CACHE_MAX_MB (default 4096) caps the cache folder.
Tiles already in the cache are never evicted, so a full cache simply stops growing.
scripts/fetch_tiles.py uses the same download code for pre-fetching.
"""
import logging
import os
import queue
import shutil
import threading
import time
import urllib.request

log = logging.getLogger("tilecache")

ENABLED = os.environ.get("HANSEN_AUTOCACHE", "1") != "0"
CACHE_MAX_MB = float(os.environ.get("HANSEN_CACHE_MAX_MB", "4096"))
WORKERS = 6
CHUNK = 4 * 1024 * 1024
RETRY_AFTER_S = 900  # a tile that failed to cache is not retried for this long

_lock = threading.Lock()
_inflight = set()  # file names queued or running
_failed = {}  # file name -> time of failure
_jobs = queue.Queue()
_worker = None  # one daemon thread, so a server or script can exit without waiting for a big download


def _work():
    while True:
        args = _jobs.get()
        try:
            fetch_into_cache(*args)
        finally:
            _jobs.task_done()


def _ensure_worker():
    global _worker
    if _worker is None or not _worker.is_alive():
        _worker = threading.Thread(target=_work, name="tilecache", daemon=True)
        _worker.start()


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
            log.warning("retry %s %s: %s", attempt + 1, os.path.basename(path), e)
    raise RuntimeError(f"gave up on {path}")


def download(url, dest, workers=WORKERS, progress=None):
    """Download url to dest with parallel ranged requests. Resumable via dest.chunks."""
    total = size_of(url)
    chunkdir = dest + ".chunks"
    os.makedirs(chunkdir, exist_ok=True)
    jobs = []
    for i, start in enumerate(range(0, total, CHUNK)):
        end = min(start + CHUNK, total) - 1
        jobs.append((start, end, os.path.join(chunkdir, f"{i:05d}")))
    todo = queue.Queue()
    for j in jobs:
        todo.put(j)
    sizes, errors = [], []

    def work():  # daemon threads: an exiting server or script must not wait for the rest of a download
        while not errors:
            try:
                s, e, p = todo.get_nowait()
            except queue.Empty:
                return
            try:
                sizes.append(get_chunk(url, s, e, p))
            except Exception as err:  # noqa: BLE001
                errors.append(err)

    threads = [threading.Thread(target=work, daemon=True) for _ in range(workers)]
    for t in threads:
        t.start()
    while any(t.is_alive() for t in threads):
        time.sleep(0.2)
        if progress:
            progress(sum(sizes), total)
    if errors:
        raise errors[0]
    with open(dest + ".part", "wb") as out:
        for _, _, p in jobs:
            with open(p, "rb") as f:
                out.write(f.read())
    if os.path.getsize(dest + ".part") != total:
        raise RuntimeError("assembled size mismatch")
    os.replace(dest + ".part", dest)
    shutil.rmtree(chunkdir, ignore_errors=True)


def to_cog(src, dst):
    import rasterio.shutil

    rasterio.shutil.copy(
        src, dst, driver="COG", compress="DEFLATE", predictor=2, blocksize=512, overviews="NONE",
        num_threads="ALL_CPUS",
    )


def build_tile(url, final, raw_dir, workers=WORKERS, progress=None):
    """Download url into raw_dir, convert to a COG at final. final appears only when complete."""
    os.makedirs(raw_dir, exist_ok=True)
    src = os.path.join(raw_dir, os.path.basename(final))
    try:
        if not os.path.exists(src):
            download(url, src, workers, progress)
        to_cog(src, final + ".part")
        os.replace(final + ".part", final)
    finally:
        for leftover in (final + ".part",):
            if os.path.exists(leftover):
                os.remove(leftover)
    os.remove(src)


def cache_bytes(cache_dir):
    total = 0
    try:
        for name in os.listdir(cache_dir):
            if name.endswith(".tif"):
                total += os.path.getsize(os.path.join(cache_dir, name))
    except OSError:
        pass
    return total


def _fail(name, why):
    log.warning("not caching %s: %s", name, why)
    with _lock:
        _failed[name] = time.monotonic()


def fetch_into_cache(url, cache_dir, name):
    """Blocking. Cache one tile. Returns True on success, False when skipped or failed. Never raises."""
    try:
        size = size_of(url)
        if cache_bytes(cache_dir) + size > CACHE_MAX_MB * 1024 * 1024:
            _fail(name, f"cache would exceed HANSEN_CACHE_MAX_MB={CACHE_MAX_MB:g}")
            return False
        os.makedirs(cache_dir, exist_ok=True)
        raw_dir = os.path.join(os.path.dirname(cache_dir.rstrip("/")) or ".", "_raw")
        os.makedirs(raw_dir, exist_ok=True)
        if shutil.disk_usage(cache_dir).free < size * 3:  # raw copy, chunks and the COG exist together
            _fail(name, "not enough free disk space")
            return False
        build_tile(url, os.path.join(cache_dir, name), raw_dir)
        return True
    except Exception as e:  # noqa: BLE001 - OSError on write, network faults, bad tiles: all mean "stay on HTTP"
        _fail(name, f"{type(e).__name__}: {e}")
        return False
    finally:
        with _lock:
            _inflight.discard(name)


def request(url, cache_dir, name):
    """Ask for a tile to be cached in the background. Returns immediately; safe to call on every read."""
    if not ENABLED or not url.startswith(("http://", "https://")) or not cache_dir:
        return
    with _lock:
        if name in _inflight:
            return
        failed_at = _failed.get(name)
        if failed_at is not None and time.monotonic() - failed_at < RETRY_AFTER_S:
            return
        _inflight.add(name)
        _jobs.put((url, cache_dir, name))
    _ensure_worker()


def drain():
    """Wait for queued downloads to finish. For tests; a server never needs it."""
    _jobs.join()
