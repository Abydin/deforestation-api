"""Public-API guards with no external service: per-IP rate limit, concurrency cap, timeout.

All in memory, per process. Run one worker (or put a shared limiter in front) if you need
the limits to be global. Tunable by env: RATE_LIMIT_PER_MIN, IMAGERY_RATE_LIMIT_PER_MIN (its own bucket for /v1/imagery), MAX_CONCURRENT, MAX_INFLIGHT_PER_IP, SLOT_WAIT_S (seconds a request may wait for a free slot before it is refused, default 0 = refuse at once, at most 60), MAX_SLOT_WAITERS (callers that may queue for a slot at once, default 4 times MAX_CONCURRENT, 0 = nobody waits; past it a request is refused at once; one client may hold at most its in-flight cap of those places), REQUEST_TIMEOUT_S,
TRUST_PROXY (1 to take the client IP from X-Forwarded-For), TRUSTED_PROXY_HOPS (how many proxies you run in front, default 1),
CLIENT_IP_HEADER (optional platform header that carries the client IP, honoured only with TRUST_PROXY=1).

Client IP behind a proxy: every proxy APPENDS the address it saw to X-Forwarded-For, so the left side is whatever the caller wrote
and only the entries your own proxies added (the right side) can be believed. With TRUSTED_PROXY_HOPS=N the client is the Nth entry
counted from the right. A header shorter than N, or an entry that is not an IP address, falls back to the socket peer.
"""
import asyncio
import contextvars
import ipaddress
import logging
import math
import os
import threading
import time
from collections import OrderedDict, defaultdict, deque

from fastapi import Request

from . import config
from .errors import INTERNAL_MESSAGE, TIMEOUT_MESSAGE, ApiError
from .metering import meter_for

RATE_LIMIT_PER_MIN = config.rate_limit_per_min()  # for docs text; RateLimiter.check reads config live
MAX_CONCURRENT = int(os.environ.get("MAX_CONCURRENT", "4"))
REQUEST_TIMEOUT_S = float(os.environ.get("REQUEST_TIMEOUT_S", "120"))
RECENT_TIMEOUT_S = float(os.environ.get("RECENT_TIMEOUT_S", "30"))  # recent_activity (fires, alerts) is an extra and runs alongside Hansen, so it gets a short deadline and fails soft
DEFAULT_MAX_INFLIGHT_PER_IP = 2
MAX_SLOT_WAIT_S = 60.0  # the most SLOT_WAIT_S may ask for
DEFAULT_KEY_RATE_LIMIT_PER_MIN = 120
DAILY_TRACKED_CLIENTS = 10000  # most clients the daily plot counter tracks at once; the oldest is dropped past this
WINDOW_S = 60.0
BUSY_PUBLIC_NOTE = ". A check takes about 5 to 20 seconds and this public server runs only a few at once; please retry in a few seconds."


class RateLimiter:
    def __init__(self, limit=None, window=WINDOW_S, clock=time.monotonic, default=None):
        self.limit, self.window, self.clock = limit, window, clock
        self.default = default or config.rate_limit_per_min
        self.hits = defaultdict(deque)
        self.lock = threading.Lock()

    def effective_limit(self):
        return self.default() if self.limit is None else self.limit

    def full(self, key):
        """True when `key` has used up its limit in the current window. Records nothing."""
        limit = self.effective_limit()
        now = self.clock()
        with self.lock:
            q = self.hits.get(key)
            if not q:
                return False
            while q and now - q[0] >= self.window:
                q.popleft()
            return len(q) >= limit

    def retry_after(self, key):
        """Seconds until the oldest hit of `key` leaves the window (at least 1)."""
        now = self.clock()
        with self.lock:
            q = self.hits.get(key)
            return max(1, int(self.window - (now - q[0])) + 1) if q else 1

    def check(self, key, cost=1):
        """Return 0 if allowed, else the seconds until the request would be allowed. A request of `cost` hits is
        all or nothing: it is refused whole, never half counted."""
        limit = self.effective_limit()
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
def key_rate_limit_per_min():
    return _env_int("KEY_RATE_LIMIT_PER_MIN", DEFAULT_KEY_RATE_LIMIT_PER_MIN)


# One bucket per caller that a Meter identifies (see metering.py); a metered request never spends the per-IP bucket. The engine's own
# NullMeter identifies nobody, so nothing here is used until a service passes a meter that does.
key_limiter = RateLimiter(default=key_rate_limit_per_min)
imagery_limiter = RateLimiter(default=config.imagery_rate_limit_per_min)  # separate bucket: a full batch must not lock out Compare imagery
slots = threading.BoundedSemaphore(MAX_CONCURRENT)
recent_slots = threading.BoundedSemaphore(MAX_CONCURRENT)  # separate, so a check's NASA lookups never starve its own Hansen read
imagery_dates_slots = threading.BoundedSemaphore(2)  # NASA CMR lookups: never able to take the layer list's slots (found in the Ares review)
overlay_slots = threading.BoundedSemaphore(4)  # the map layer list is cheap; it must not queue behind a long analysis (MAX_CONCURRENT can be 1)


def _env_int(name, default, minimum=1):
    try:
        return max(minimum, int(os.environ.get(name, "").strip()))
    except ValueError:
        return default


def _valid_ip(text):
    """The normalised address, or None when `text` is not an IP address (so a forged or garbage entry is never a bucket key)."""
    try:
        return str(ipaddress.ip_address((text or "").strip()))
    except ValueError:
        return None


def _bucket(text):
    """The key a caller is counted under. IPv4 is the address itself. An IPv6 caller usually owns a whole /64 and can pick any
    address inside it at will, so counting single addresses would let one client dodge the rate limit and the in-flight cap by
    rotating; IPv6 is therefore keyed by its /64 prefix (for example "2001:db8:1:2::/64"). An IPv4-mapped IPv6 address
    (::ffff:a.b.c.d) is the same caller as a.b.c.d. Anything that is not an IP ("unknown") is kept as it is. This key is
    what the limiter and the per-caller in-flight count use; nothing logs it."""
    try:
        ip = ipaddress.ip_address((text or "").strip())
    except ValueError:
        return text
    if ip.version == 6:
        if ip.ipv4_mapped:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network((ip, 64), strict=False))
    return str(ip)


def client_ip(request: Request) -> str:
    """The caller's rate-limit key (see _bucket). Without TRUST_PROXY=1 the address is the socket peer, always."""
    return _bucket(_client_address(request))


def _client_address(request: Request) -> str:
    peer = request.client.host if request.client else "unknown"
    if os.environ.get("TRUST_PROXY") != "1":
        return peer
    named = os.environ.get("CLIENT_IP_HEADER", "").strip()
    if named:  # a platform header (for example one the edge overwrites); only read when the operator names it
        ip = _valid_ip(request.headers.get(named, ""))
        if ip:
            return ip
    entries = [e.strip() for v in request.headers.getlist("x-forwarded-for") for e in v.split(",")]
    hops = _env_int("TRUSTED_PROXY_HOPS", 1)
    if len(entries) < hops:
        return peer  # fewer entries than proxies we trust: the request did not come the way we think, do not guess
    return _valid_ip(entries[-hops]) or peer


# The caller of the current HTTP request, set by the rate-limit dependency so run_guarded can count work per IP.
_caller = contextvars.ContextVar("caller_ip", default=None)
_inflight = defaultdict(int)  # (ip, id(semaphore)) -> analyses this caller has running
_inflight_lock = threading.Lock()


def inflight_cap():
    """Most analyses one IP may have running per semaphore: MAX_INFLIGHT_PER_IP (default 2), never above half the slots,
    so one caller cannot take them all while another waits. With a single slot the cap is 1."""
    return max(1, min(_env_int("MAX_INFLIGHT_PER_IP", DEFAULT_MAX_INFLIGHT_PER_IP), MAX_CONCURRENT // 2))


def batch_cost(plots, lim=None):
    """Rate-limit hits a batch or batch report costs: one per plot, like the same number of single checks (a batch is not
    cheaper), but never more than the whole per-minute limit, so a legal batch can always be sent once the window is empty."""
    return max(1, min(plots, (lim or limiter).effective_limit()))


class DailyPlotCap:
    """Plots one client may check per UTC calendar day, counted in memory. A request of `cost` plots is all or nothing.

    Memory is bounded: at most DAILY_TRACKED_CLIENTS clients are tracked, and past that the least recently counted one is dropped
    (it simply starts a fresh day). Counts reset at 00:00 UTC, and when the process restarts."""

    def __init__(self, limit=None, clock=time.time, max_clients=None):
        self.limit_override, self.clock, self.max_clients = limit, clock, max_clients
        self.counts = OrderedDict()  # client -> [day number, plots used that day]
        self.lock = threading.Lock()
        self._purged_day = None

    def effective_limit(self):
        return config.anon_daily_plots_per_ip() if self.limit_override is None else self.limit_override

    def check(self, key, cost=1):
        """Return 0 if `cost` more plots fit in today's allowance (and count them), else the seconds until 00:00 UTC."""
        return self.spend(key, cost)[0]

    def spend(self, key, cost=1):
        """(wait, token). wait is 0 when `cost` plots fit in today's allowance and were counted, else the seconds until 00:00 UTC. token is
        (key, day, n) for a spend that was counted, None otherwise; refund() takes it back."""
        limit = self.effective_limit()
        if limit <= 0:
            return 0, None
        now = self.clock()
        day = int(now // 86400)
        with self.lock:
            used = self.counts.get(key)
            if used is None or used[0] != day:
                used = [day, 0]
            if used[1] + cost > limit:
                if key in self.counts:
                    self.counts.move_to_end(key)
                return max(1, math.ceil((day + 1) * 86400 - now)), None  # a refusal never stores a client it has not seen: memory stays bounded
            used[1] += cost
            self.counts[key] = used
            self.counts.move_to_end(key)
            cap = DAILY_TRACKED_CLIENTS if self.max_clients is None else self.max_clients
            if len(self.counts) > cap:
                if self._purged_day != day:  # yesterday's counts are worth nothing: drop them first, once per UTC day
                    self._purged_day = day
                    for k in [k for k, v in self.counts.items() if v[0] != day]:
                        del self.counts[k]
                while len(self.counts) > cap:
                    self.counts.popitem(last=False)
            return 0, (key, day, cost)

    def refund(self, token, n=None):
        """Give back up to `n` plots (default: all) of the spend `token` describes, and never more than that spend added. It applies only
        if the client's stored count is still of the token's UTC day: after eviction or a rollover it does nothing. Call it once per token."""
        if token is None:
            return
        key, day, spent = token
        if int(self.clock() // 86400) != day:
            return  # the UTC day rolled over since the spend: yesterday's plots cannot free today's allowance
        give = spent if n is None else max(0, min(n, spent))
        with self.lock:
            used = self.counts.get(key)
            if used is not None and used[0] == day:
                used[1] = max(0, used[1] - give)


daily_plots = DailyPlotCap()


def _daily_message():
    link = config.larger_datasets_url()
    return (
        f"daily limit reached: this public server checks up to {config.anon_daily_plots_per_ip()} plots a day per client. "
        "The limit resets at 00:00 UTC. You can run your own copy with Docker (AGPL-3.0, no limits)"
        + (f", or use the hosted service for larger datasets: {link}" if link else "")
        + "."
    )


def spend_daily_plots(request: Request, plots):
    """Count `plots` plots against the caller's daily allowance, or raise 429 daily_limit. Called after the per-minute limiter has
    admitted the request. A request a meter has identified (m.current is not None) is a metered caller, not an anonymous one, and
    never spends it. The client is limits.client_ip, so TRUST_PROXY and CLIENT_IP_HEADER decide who that is, exactly as for the
    per-minute limiter; a forged X-Forwarded-For is never believed without TRUST_PROXY=1. Returns the token for refund_daily_plots
    (None when nothing was counted)."""
    if plots <= 0 or meter_for(request).current(request) is not None:
        return None
    wait, token = daily_plots.spend(client_ip(request), plots)
    if wait:
        raise ApiError(429, "daily_limit", _daily_message(), headers={"Retry-After": str(wait)})
    return token


# Codes of errors raised before any analysis started: bad input (422) and a server with no free slot. Only these give daily plots back.
# A 504 timeout, a 502 upstream failure or an unexpected 500 may have left a worker running, so those plots stay spent.
DAILY_REFUNDABLE_CODES = frozenset({
    "invalid_input", "invalid_geometry", "area_too_large", "out_of_coverage", "invalid_years", "invalid_baseline", "too_many_plots",
    "server_busy", "too_many_concurrent",
})


def refund_daily_plots(token, n=None, error=None):
    """Give back plots from a spend_daily_plots token for work that never started. With `error`, only when its code is in
    DAILY_REFUNDABLE_CODES. The per-minute limiter is not touched: its hit is never given back, so refused requests sent in a loop
    are still stopped there."""
    if error is not None and getattr(error, "code", None) not in DAILY_REFUNDABLE_CODES:
        return
    daily_plots.refund(token, n)


def _caller_key(m, rec):
    """The meter's stable, non-secret id for the caller behind `rec`, or a generic 500. The engine never reads an attribute of the
    record itself, so a meter's record can be any shape. A meter that raises, or answers with anything but a non-empty str, fails
    closed; only the meter's type name is logged, never the value."""
    try:
        key = m.caller_key(rec)
    except Exception as e:
        logging.getLogger("uvicorn.error").error("meter %s caller_key failed (%s); refusing to serve a request it cannot identify", type(m).__name__, type(e).__name__)
        raise ApiError(500, "internal_error", INTERNAL_MESSAGE) from None
    if not isinstance(key, str) or not key:
        logging.getLogger("uvicorn.error").error("meter %s caller_key returned %s, not a non-empty str; refusing to serve a request it cannot identify", type(m).__name__, type(key).__name__)
        raise ApiError(500, "internal_error", INTERNAL_MESSAGE)
    return key


def _bucket_for(request):
    """(limiter, key) a request is counted under: its API key's own bucket when the rate-limit dependency attached a key, else the client IP."""
    m = meter_for(request)
    rec = m.current(request)
    return (key_limiter, f"key:{_caller_key(m, rec)}") if rec is not None else (limiter, client_ip(request))


def _rate_message(base, cost):
    """In public mode say why the limit is low: every check reads satellite data and costs the operator real time."""
    if not config.public_mode():
        return base
    return (
        f"{base}. Each check reads satellite data and takes about 5 to 20 seconds on a cold start, so this public server allows "
        f"{config.rate_limit_per_min()} per minute per client. Please wait for the Retry-After seconds, or run your own copy for heavy use."
    )


def _imagery_rate_message(base):
    """The imagery endpoint reads no satellite data (it only builds tile links), so it must not say that."""
    if not config.public_mode():
        return base
    return f"{base}. This public server allows {config.imagery_rate_limit_per_min()} imagery requests per minute per client. Please wait for the Retry-After seconds."


async def rate_limit(request: Request):
    # async on purpose: a sync dependency runs in a worker thread and the ContextVar it sets would not reach the route
    m = meter_for(request)
    plaintext = m.presented(request)
    if plaintext is None:
        await m.anonymous(request, "check")
        return
    await _admit_presented(m, request, plaintext, _spend_ip_hit)


async def _admit_presented(m, request, plaintext, spend_ip):
    """Admit a presented key through the meter, and fail closed if it says yes but attaches no record: every later charge, refund and
    per-key bucket is keyed on m.current(request), so a lax meter would otherwise hand out free, unmetered checks. Then record who the
    caller is (the meter's caller_key) so run_guarded counts in-flight work per caller, whatever meter admitted it."""
    await m.admit(request, plaintext, spend_ip)
    rec = m.current(request)
    if rec is None:
        logging.getLogger("uvicorn.error").error("meter %s admitted a key but attached no record; refusing to serve an unmetered check", type(m).__name__)
        raise ApiError(500, "internal_error", INTERNAL_MESSAGE)
    _caller.set(f"key:{_caller_key(m, rec)}")  # the in-flight cap then counts per key, not per IP


def _spend_ip_hit(ip):
    """One hit of the per-IP anonymous bucket, or 429."""
    wait = limiter.check(ip)
    if wait:
        raise ApiError(429, "rate_limited", _rate_message("rate limit exceeded, slow down", 1), headers={"Retry-After": str(wait)})


def _spend_imagery_hit(ip):
    """One hit of the per-IP imagery bucket, or 429."""
    wait = imagery_limiter.check(ip)
    if wait:
        raise ApiError(429, "rate_limited", _imagery_rate_message("imagery rate limit exceeded, slow down"), headers={"Retry-After": str(wait)})


async def anonymous_rate_limit(request: Request):
    """The per-IP bucket alone, whatever key header the request carries. Used by the anonymous path above and by a service's own
    routes that must stay reachable without a key."""
    ip = client_ip(request)
    _caller.set(ip)
    wait = limiter.check(ip)
    if wait:
        raise ApiError(429, "rate_limited", _rate_message("rate limit exceeded, slow down", 1), headers={"Retry-After": str(wait)})


async def admit_anonymous(request: Request, kind):
    """What a meter does for a request with no key: "check" spends the per-IP check bucket, "imagery" the imagery bucket and records
    the caller, so the per-client in-flight cap applies to /v1/imagery-dates."""
    if kind == "imagery":
        _caller.set(client_ip(request))
        _spend_imagery_hit(client_ip(request))
    else:
        await anonymous_rate_limit(request)


async def imagery_dates_rate_limit(request: Request):
    """Anonymous: the /v1/imagery per-IP bucket, and the caller is recorded so the per-client in-flight cap applies to /v1/imagery-dates.
    A presented key goes to the meter like on every endpoint (the plain engine answers 400 wrong_host) and then uses its own per-key
    bucket; a bad key spends the imagery bucket, never the check bucket. The call costs no credit: it is a lookup, not a check."""
    m = meter_for(request)
    plaintext = m.presented(request)
    if plaintext is None:
        await m.anonymous(request, "imagery")
        return
    await _admit_presented(m, request, plaintext, _spend_imagery_hit)


async def imagery_rate_limit(request: Request):
    """Rate limit for /v1/imagery: its own per-IP bucket, so checks and batches never spend its hits and it never spends theirs. A request
    that carries a key goes to the meter first, like every other route (the plain engine answers 400 wrong_host before any bucket is
    spent); a key the meter admits uses its own bucket, and an unknown one spends the imagery bucket, never the check bucket."""
    m = meter_for(request)
    plaintext = m.presented(request)
    if plaintext is None:
        _spend_imagery_hit(client_ip(request))
        return
    await _admit_presented(m, request, plaintext, _spend_imagery_hit)


def charge_batch(request: Request, plot_count, paid=1):
    """Take the rest of a batch's cost (one hit per plot, see batch_cost) on top of the `paid` hits already taken. Returns the hits paid.

    Accounting rule for every endpoint: a hit is taken when a request gets past the rate-limit dependency, and it is never given
    back. A request refused by the dependency itself (window full) takes nothing and runs nothing. A batch that passes the
    dependency but does not fit is refused whole with 429 and keeps that one base hit, so refusals still throttle: a caller
    repeating refused or invalid batches fills its own window and is then refused up front. The remaining cost is all or nothing,
    never half counted. An invalid request (422) costs the one base hit, like an invalid single check. Plots that later fail inside
    an accepted batch (server_busy and the like) still cost their hit, as a refused single check does, so n plots cost n hits.
    In-flight slots are taken only inside run_guarded and are given back on every refusal.
    """
    lim, who = _bucket_for(request)
    cost = batch_cost(plot_count, lim)
    if cost > paid:
        wait = lim.check(who, cost - paid)
        if wait:
            base = f"rate limit exceeded ({cost} requests needed for this batch), slow down"
            raise ApiError(429, "rate_limited", _rate_message(base, cost) if lim is limiter else base, headers={"Retry-After": str(wait)})
        return cost
    return paid


class _Waiter:
    """One caller queued for a slot. `reason` is what refused it last: "slot" (the semaphore was full) or "cap" (its own client was at the
    in-flight cap). Only a "slot" waiter holds up those queued behind it; a caller held back by its own cap must not block anyone else."""
    __slots__ = ("loop", "fut", "reason", "key", "deferred")

    def __init__(self, loop, key=None):
        self.loop, self.fut, self.reason, self.key = loop, None, "slot", key
        self.deferred = False  # skipped its turn because a "slot" waiter was ahead; must be woken when that changes

    def poke(self):
        if self.fut is not None and not self.fut.done():
            self.fut.set_result(None)


_waiters = defaultdict(list)  # id(semaphore) -> queued callers, oldest first
_waiter_counts = defaultdict(int)  # (ip, id(semaphore)) -> places that client holds in the queue; guarded by _waiters_lock
_waiters_lock = threading.Lock()
_wait_deadline = contextvars.ContextVar("slot_wait_deadline", default=None)  # time.monotonic() by which a wait here must have given up


def bound_slot_wait(deadline):
    """Make every slot wait in the current task and what it spawns give up by `deadline` (a time.monotonic() value). A batch calls this
    per plot with its own start deadline, so waiting for a slot can never carry a plot past the batch time limit."""
    return _wait_deadline.set(deadline)


def slot_wait_s():
    """Seconds a request may wait for a free slot (or for room under its own in-flight cap) before it is refused: SLOT_WAIT_S, default 0
    (refuse at once, as before), never more than MAX_SLOT_WAIT_S. Read live. Anything that is not a positive number counts as 0."""
    try:
        v = float(os.environ.get("SLOT_WAIT_S", "").strip())
    except ValueError:
        return 0.0
    if math.isnan(v) or v <= 0:
        return 0.0
    return min(v, MAX_SLOT_WAIT_S)  # inf (or 1e999) is "as long as allowed", not "never wait"


def max_slot_waiters():
    """Most callers that may be queued for one semaphore at once: MAX_SLOT_WAITERS, default 4 times MAX_CONCURRENT. Read live. 0 means
    nobody waits (a caller that finds no room is refused at once); a negative or non-integer value counts as the default."""
    default = 4 * MAX_CONCURRENT
    try:
        v = int(os.environ.get("MAX_SLOT_WAITERS", "").strip())
    except ValueError:
        return default
    return v if v >= 0 else default


def slot_wait_note():
    """The sentence the docs add about waiting for a slot, or "" when SLOT_WAIT_S is 0 (refuse at once, the default)."""
    n = slot_wait_s()
    if not n:
        return ""
    secs = f"{n:g}"
    return f"A check that finds every slot busy, or its client at that limit, waits up to {secs} second{'' if secs == '1' else 's'} for room before it is refused."


def _wake(sem, key=None):
    """Wake only the callers that can now make progress, not the whole queue. Safe from any thread (a worker thread calls it when it frees a slot).

    Woken: the first "slot" waiter (the only one allowed to take a freed slot), and the "cap" waiters in front of it that either wait on
    `key`, the client whose job just finished, or were skipped earlier and may now be first in line. A "cap" waiter behind the first slot
    waiter is not woken: when that slot waiter leaves, its exit wakes the line again. Every waiter that leaves, or whose reason changes,
    calls this, so a wake is never lost."""
    chosen = []
    with _waiters_lock:
        for w in _waiters.get(id(sem), ()):
            if w.reason == "slot":
                chosen.append(w)
                break
            if w.deferred or (key is not None and w.key == key):
                chosen.append(w)
    for w in chosen:
        try:
            w.loop.call_soon_threadsafe(w.poke)
        except RuntimeError:
            pass  # that caller's event loop is already closed; nothing waits on it


def _refusal(reason, cap):
    if reason == "cap":
        return ApiError(
            429, "too_many_concurrent",
            f"too many of your checks are running at once (at most {cap} per client); wait for one to finish and retry",
            headers={"Retry-After": "5"},
        )
    return ApiError(503, "server_busy", "server is busy, retry shortly" + (BUSY_PUBLIC_NOTE if config.public_mode() else ""), headers={"Retry-After": "5"})


def _try_admit(sem, ip, key, cap):
    """Take one in-flight count and one slot without waiting. None when both were taken, else why not: "cap" or "slot" (nothing is held then)."""
    if ip is not None:
        with _inflight_lock:
            if _inflight[key] >= cap:
                return "cap"
            _inflight[key] += 1
    if not sem.acquire(blocking=False):
        _forget(ip, key)
        return "slot"
    return None


def _forget(ip, key):
    if ip is not None:
        with _inflight_lock:
            _inflight[key] -= 1
            if _inflight[key] <= 0:
                del _inflight[key]


async def _admit(sem, ip, key, cap, timeout):
    """Take the in-flight count and the slot, or raise the refusal. With SLOT_WAIT_S > 0 a caller that finds no room joins a queue and
    retries as room appears, in arrival order, for at most SLOT_WAIT_S seconds. That wait never goes beyond half the request's own
    `timeout` (the work still gets the other half) or a deadline set by bound_slot_wait. Returns the seconds waited. There is no await
    between a successful take and the return, so a cancelled caller either holds nothing or is already running its job."""
    wait = slot_wait_s()
    if wait > 0:
        with _waiters_lock:
            queued = bool(_waiters.get(id(sem)))
        if not queued:
            reason = _try_admit(sem, ip, key, cap)
            if reason is None:
                return 0.0
        else:
            reason = "slot"  # someone is already waiting for a slot: take a place behind them, do not jump the queue
        until = _wait_deadline.get()
        budget = min(wait, timeout / 2, (until - time.monotonic()) if until is not None else wait)
        if budget <= 0:
            raise _refusal(reason, cap)
    else:
        reason = _try_admit(sem, ip, key, cap)
        if reason is None:
            return 0.0
        raise _refusal(reason, cap)

    loop = asyncio.get_running_loop()
    began = loop.time()
    me = _Waiter(loop, key)
    me.reason = reason
    with _waiters_lock:
        line = _waiters[id(sem)]
        # Refused at once, as with SLOT_WAIT_S=0, when the queue is full or this client already holds its share of it
        # (its in-flight cap worth of places), so one client cannot fill the queue and starve the rest.
        if len(line) >= max_slot_waiters() or (ip is not None and _waiter_counts[key] >= inflight_cap()):
            if not line:
                del _waiters[id(sem)]  # the cap is 0: do not leave an empty queue behind
            if _waiter_counts.get(key) == 0:
                del _waiter_counts[key]
            raise _refusal(reason, cap)
        line.append(me)
        if ip is not None:
            _waiter_counts[key] += 1
    try:
        while True:
            me.fut = loop.create_future()  # before the attempt, so a release that lands after it still wakes us
            with _waiters_lock:
                ahead = False
                for w in _waiters[id(sem)]:  # stops at the first "slot" waiter: only one can hold up those behind it
                    if w is me:
                        break
                    if w.reason == "slot":
                        ahead = True
                        break
                me.deferred = ahead
            if not ahead:
                reason = _try_admit(sem, ip, key, cap)
                if reason is None:
                    return loop.time() - began
                if reason != me.reason:
                    me.reason = reason
                    _wake(sem)  # a caller held back by its own cap no longer blocks those behind it
            left = budget - (loop.time() - began)
            if left <= 0:
                raise _refusal(me.reason, cap)
            try:
                await asyncio.wait_for(me.fut, left)
            except asyncio.TimeoutError:
                raise _refusal(me.reason, cap) from None
    finally:
        with _waiters_lock:
            line = _waiters[id(sem)]
            line.remove(me)
            if not line:
                del _waiters[id(sem)]
            if ip is not None:
                _waiter_counts[key] -= 1
                if _waiter_counts[key] <= 0:
                    del _waiter_counts[key]
        _wake(sem)  # whoever was behind us may now be first


async def run_guarded(fn, *args, timeout=None, sem=None, max_inflight=None):
    """Run blocking fn in a worker thread under the concurrency cap and a timeout.

    The slot is released when the thread really finishes, not when the client gives up,
    so a timed-out job cannot be used to pile up unbounded background work.

    When no slot is free, or the caller is at its in-flight cap, the call is refused at once (503 server_busy, or 429
    too_many_concurrent) unless SLOT_WAIT_S is set: then it waits that long for room first (see _admit). The time waited counts
    against `timeout`, so a request never takes longer than it would have without the wait.
    """
    sem = sem or slots
    ip = _caller.get()
    key = (ip, id(sem))
    cap = inflight_cap() if max_inflight is None else max(1, min(max_inflight, inflight_cap()))
    total = REQUEST_TIMEOUT_S if timeout is None else timeout
    waited = await _admit(sem, ip, key, cap, total)

    def work():
        try:
            return fn(*args)
        finally:
            sem.release()
            _forget(ip, key)
            _wake(sem, key)

    loop = asyncio.get_running_loop()
    fut = loop.run_in_executor(None, work)
    try:
        return await asyncio.wait_for(asyncio.shield(fut), max(total - waited, 0.001))
    except asyncio.TimeoutError:
        raise ApiError(504, "timeout", TIMEOUT_MESSAGE, headers={"Retry-After": "10"})
