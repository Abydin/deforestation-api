"""Bounded reads: a slow or hung data source must not eat the whole request budget, nor the whole server.

Python cannot kill a thread that is stuck in a network read, so each read runs in a worker thread and the caller stops
WAITING after a deadline. The abandoned thread keeps running until GDAL gives up. GDAL's timeouts apply per HTTP request, not per
read: GDAL_HTTP_TIMEOUT caps one request, GDAL_HTTP_LOW_SPEED_TIME/LIMIT end a transfer that has stalled, and the retry count
multiplies both. So an abandoned core Hansen read can still hold its thread for about a minute and an optional layer read for
roughly its timeout times the few requests a window needs. That is why the threads are counted here:

- two small pools, one for the core Hansen read and one for the optional layers, so layers can never starve the core read;
- a BoundedSemaphore per pool, taken in submit and given back by a done-callback when the THREAD finishes (not when the
  caller gives up), so abandoned reads stay counted. When a pool is full submit refuses at once with 503 server_busy and
  Retry-After instead of queueing, so a degraded upstream cannot pile up unbounded background work.

Tunable by env: HANSEN_ATTEMPT_S (one Hansen read attempt, default 40), LAYER_DEADLINE_S (each comparison layer, default 25),
REQUEST_TIMEOUT_S (whole request, default 120; analysis stops waiting 10 s before it).
"""
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout

from .errors import ApiError

HANSEN_ATTEMPT_S = float(os.environ.get("HANSEN_ATTEMPT_S", "40"))
LAYER_S = float(os.environ.get("LAYER_DEADLINE_S", "25"))
BUDGET_S = max(5.0, float(os.environ.get("REQUEST_TIMEOUT_S", "120")) - 10.0)  # leave room to build and send the response

CORE_WORKERS = 8  # MAX_CONCURRENT (4) checks, each with one attempt in flight and one abandoned
LAYER_WORKERS = 24  # up to 4 comparison layers for each of those checks, plus abandoned ones; 32 in all
_core_pool = ThreadPoolExecutor(max_workers=CORE_WORKERS, thread_name_prefix="read-core")
_layer_pool = ThreadPoolExecutor(max_workers=LAYER_WORKERS, thread_name_prefix="read-layer")
_core_slots = threading.BoundedSemaphore(CORE_WORKERS)
_layer_slots = threading.BoundedSemaphore(LAYER_WORKERS)

# GDAL settings shared by every remote raster read. Optional layers never retry (the deadline is the retry policy: fail soft and
# free the thread); the core Hansen read retries once inside GDAL on top of read_window_retry.
GDAL_STALL = {"GDAL_HTTP_LOW_SPEED_TIME": "10", "GDAL_HTTP_LOW_SPEED_LIMIT": "1000"}  # under 1 kB/s for 10 s ends the transfer


def gdal_options(core=False):
    """HTTP settings for rasterio.Env. core=True is the Hansen read; otherwise an optional comparison layer."""
    return {
        "GDAL_HTTP_TIMEOUT": "30",
        "GDAL_HTTP_CONNECTTIMEOUT": "10",
        "GDAL_HTTP_MAX_RETRY": "1" if core else "0",
        "GDAL_HTTP_RETRY_DELAY": "1",
        **GDAL_STALL,
    }


class DeadlineExceeded(Exception):
    """The read did not finish in time. The caller decides what that means (retry, or mark a layer unavailable)."""


def busy_error():
    return ApiError(503, "server_busy", "server is busy reading satellite data, retry shortly", headers={"Retry-After": "5"})


def submit(fn, *args, core=False):
    """Run fn(*args) in the core or layer pool. Raises ApiError 503 server_busy at once when that pool's threads are all taken."""
    slots, pool = (_core_slots, _core_pool) if core else (_layer_slots, _layer_pool)
    if not slots.acquire(blocking=False):
        raise busy_error()
    try:
        fut = pool.submit(fn, *args)
    except BaseException:
        slots.release()
        raise
    fut.add_done_callback(lambda _f: slots.release())
    return fut


def wait(future, seconds):
    """The future's result, or DeadlineExceeded after `seconds` (never negative). Exceptions from the read pass through."""
    try:
        return future.result(max(0.0, seconds))
    except FutureTimeout:
        future.cancel()
        raise DeadlineExceeded(f"no answer after {seconds:.0f} s")


def call(fn, *args, seconds, core=False):
    return wait(submit(fn, *args, core=core), seconds)


def now():
    return time.monotonic()
