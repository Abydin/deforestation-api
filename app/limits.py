"""Public-API guards with no external service: per-IP rate limit, concurrency cap, timeout.

All in memory, per process. Run one worker (or put a shared limiter in front) if you need
the limits to be global. Tunable by env: RATE_LIMIT_PER_MIN, MAX_CONCURRENT, REQUEST_TIMEOUT_S,
TRUST_PROXY (1 to read the client IP from the first X-Forwarded-For entry).
"""
import asyncio
import os
import threading
import time
from collections import defaultdict, deque

from fastapi import Request

from . import config
from .errors import ApiError

RATE_LIMIT_PER_MIN = config.rate_limit_per_min()  # for docs text; RateLimiter.check reads config live
MAX_CONCURRENT = int(os.environ.get("MAX_CONCURRENT", "4"))
REQUEST_TIMEOUT_S = float(os.environ.get("REQUEST_TIMEOUT_S", "120"))
RECENT_TIMEOUT_S = float(os.environ.get("RECENT_TIMEOUT_S", "60"))  # recent_activity is an extra, so it gets less time
TRUST_PROXY = os.environ.get("TRUST_PROXY") == "1"
WINDOW_S = 60.0
BUSY_PUBLIC_NOTE = ". A check takes about 5 to 20 seconds and this public server runs only a few at once; please retry in a few seconds."


class RateLimiter:
    def __init__(self, limit=None, window=WINDOW_S, clock=time.monotonic):
        self.limit, self.window, self.clock = limit, window, clock
        self.hits = defaultdict(deque)
        self.lock = threading.Lock()

    def check(self, key, cost=1):
        """Return 0 if allowed, else the seconds until the request would be allowed. A request of `cost` hits is
        all or nothing: it is refused whole, never half counted."""
        limit = config.rate_limit_per_min() if self.limit is None else self.limit
        now = self.clock()
        with self.lock:
            q = self.hits[key]
            while q and now - q[0] >= self.window:
                q.popleft()
            if len(q) + cost > limit:
                # the wait is until enough old hits expire; a cost above the whole limit can never pass, so cap the wait at a window
                need = len(q) + cost - limit
                return max(1, int(self.window - (now - q[min(need, len(q)) - 1])) + 1) if q else int(self.window)
            q.extend([now] * cost)
            if len(self.hits) > 10000:  # bound memory: drop idle keys
                for k in [k for k, v in self.hits.items() if not v or now - v[-1] >= self.window]:
                    del self.hits[k]
            return 0


limiter = RateLimiter()
slots = threading.BoundedSemaphore(MAX_CONCURRENT)
recent_slots = threading.BoundedSemaphore(MAX_CONCURRENT)  # separate, so a check's NASA lookups never starve its own Hansen read


def client_ip(request: Request) -> str:
    if TRUST_PROXY:
        fwd = request.headers.get("x-forwarded-for")
        if fwd:
            return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _rate_message(base, cost):
    """In public mode say why the limit is low: every check reads satellite data and costs the operator real time."""
    if not config.public_mode():
        return base
    return (
        f"{base}. Each check reads satellite data and takes about 5 to 20 seconds on a cold start, so this public server allows "
        f"{config.rate_limit_per_min()} per minute per client. Please wait for the Retry-After seconds, or run your own copy for heavy use."
    )


def rate_limit(request: Request):
    wait = limiter.check(client_ip(request))
    if wait:
        raise ApiError(429, "rate_limited", _rate_message("rate limit exceeded, slow down", 1), headers={"Retry-After": str(wait)})


def charge(request: Request, cost):
    """Count `cost` hits against the caller's rate limit in one go (for a batch of plots). Raises 429 like rate_limit."""
    if cost <= 0:
        return
    wait = limiter.check(client_ip(request), cost)
    if wait:
        raise ApiError(429, "rate_limited", _rate_message(f"rate limit exceeded ({cost} more requests needed for this batch), slow down", cost), headers={"Retry-After": str(wait)})


async def run_guarded(fn, *args, timeout=None, sem=None):
    """Run blocking fn in a worker thread under the concurrency cap and a timeout.

    The slot is released when the thread really finishes, not when the client gives up,
    so a timed-out job cannot be used to pile up unbounded background work.
    """
    sem = sem or slots
    if not sem.acquire(blocking=False):
        raise ApiError(503, "server_busy", "server is busy, retry shortly" + (BUSY_PUBLIC_NOTE if config.public_mode() else ""), headers={"Retry-After": "5"})

    def work():
        try:
            return fn(*args)
        finally:
            sem.release()

    loop = asyncio.get_running_loop()
    fut = loop.run_in_executor(None, work)
    try:
        return await asyncio.wait_for(asyncio.shield(fut), REQUEST_TIMEOUT_S if timeout is None else timeout)
    except asyncio.TimeoutError:
        raise ApiError(504, "timeout", "the analysis took too long; use a smaller polygon")
