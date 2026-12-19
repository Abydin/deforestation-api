"""API keys with prepaid credits (1 credit = 1 plot checked).

Anonymous use is untouched: a request with no key header takes the old per-IP path in limits.py. A request that carries a key
(X-API-Key, or Authorization: Bearer) is checked here: unknown or revoked key 401, no credits 402, otherwise it is exempt from the
per-IP bucket and counted against its own per-key bucket instead.

Storage is a small KeyStore interface with two implementations: stdlib sqlite3 (path from KEYS_DB_PATH, default data/keys.db) and
Postgres (keys_postgres.py, chosen when KEYS_DATABASE_URL is set, so balances survive a redeploy). Only the sha256 of a key is
stored, with an 8 character display prefix. A plaintext key is shown once (at creation, or on the billing claim) and is never
stored or logged. A usage table records one row per successful keyed call (key id, endpoint, plots charged, time): no request
body, coordinates or IP.

Env: KEYS_DATABASE_URL, KEYS_DB_PATH, KEY_RATE_LIMIT_PER_MIN (default 120), KEY_FAIL_LIMIT_PER_MIN (default 20), KEYED_MAX_BATCH_PLOTS (default 50), BILLING_BUY_URL (optional).
"""
import asyncio
import hashlib
import hmac
import logging
import math
import os
import secrets
import sqlite3
import threading
import time
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import partial

import anyio
from anyio import to_thread

from . import config
from .errors import ApiError

KEY_PREFIX = "dfk_"
DISPLAY_PREFIX_LEN = 8
MAX_KEY_LEN = 200  # a presented key longer than this is never hashed
DEFAULT_DB_PATH = "data/keys.db"
DEFAULT_RATE_LIMIT_PER_MIN = 120
DEFAULT_KEYED_MAX_BATCH_PLOTS = 50
DEFAULT_BAD_KEY_LIMIT_PER_MIN = 20
HARD_FAIL_FACTOR = 5  # an address with this many times the failure limit has its REPEATED known-bad keys refused outright (see limits.rate_limit)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS keys (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key_hash TEXT NOT NULL UNIQUE,
    prefix TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    credits_remaining INTEGER NOT NULL DEFAULT 0 CHECK (credits_remaining >= 0),
    created_at TEXT NOT NULL,
    revoked INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS payments (
    reference TEXT PRIMARY KEY,
    email TEXT NOT NULL,
    pack_id TEXT NOT NULL,
    credits INTEGER NOT NULL,
    amount_kobo INTEGER NOT NULL,
    currency TEXT NOT NULL,
    topup_key_id INTEGER,
    key_id INTEGER,
    status TEXT NOT NULL DEFAULT 'initiated',
    new_key INTEGER NOT NULL DEFAULT 0,
    claimed INTEGER NOT NULL DEFAULT 0,
    claim_hash TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    credited_at TEXT
);
CREATE TABLE IF NOT EXISTS usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key_id INTEGER NOT NULL,
    endpoint TEXT NOT NULL,
    plots INTEGER NOT NULL CHECK (plots >= 0),
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS usage_key_created ON usage (key_id, id);
"""


@dataclass(frozen=True)
class KeyRecord:
    id: int
    prefix: str
    label: str
    email: str
    credits_remaining: int
    created_at: str
    revoked: bool
    key_hash: str = ""


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def hash_key(plaintext):
    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


def new_plaintext_key():
    return KEY_PREFIX + secrets.token_urlsafe(32)


def display_prefix(plaintext):
    return plaintext[:DISPLAY_PREFIX_LEN]


def database_url():
    """The Postgres connection string (KEYS_DATABASE_URL), or "" for the sqlite store. It is a secret: never log it or put it in a response."""
    return os.environ.get("KEYS_DATABASE_URL", "").strip()


def db_path():
    return os.environ.get("KEYS_DB_PATH", "").strip() or DEFAULT_DB_PATH


def rate_limit_per_min():
    try:
        return max(1, int(os.environ.get("KEY_RATE_LIMIT_PER_MIN", "").strip()))
    except ValueError:
        return DEFAULT_RATE_LIMIT_PER_MIN


def bad_key_limit_per_min():
    """Failed key lookups one client address may make per minute before further keyed requests are refused without touching the store."""
    try:
        return max(1, int(os.environ.get("KEY_FAIL_LIMIT_PER_MIN", "").strip()))
    except ValueError:
        return DEFAULT_BAD_KEY_LIMIT_PER_MIN


def keyed_max_batch_plots():
    try:
        return max(1, int(os.environ.get("KEYED_MAX_BATCH_PLOTS", "").strip()))
    except ValueError:
        return DEFAULT_KEYED_MAX_BATCH_PLOTS


def _check_spend(n):
    """spend() takes credits away: a negative n would hand them out (balance - (-n)), and 0 is a no-op that still reports a balance."""
    if isinstance(n, bool) or not isinstance(n, int) or n <= 0:
        raise ValueError("credits to spend must be a positive integer")


class KeyStore:
    """The interface the rest of the app uses. Every method is atomic. Implementations: SqliteKeyStore below and keys_postgres.PostgresKeyStore."""

    def create_key(self, key_hash, prefix, label="", email="", credits=0): raise NotImplementedError
    def get_by_hash(self, key_hash): raise NotImplementedError
    def get(self, key_id): raise NotImplementedError
    def find_by_prefix(self, prefix): raise NotImplementedError
    def list_keys(self): raise NotImplementedError
    def add_credits(self, key_id, n): raise NotImplementedError
    def spend(self, key_id, n): raise NotImplementedError
    def revoke(self, key_id): raise NotImplementedError
    def begin_payment(self, reference, email, pack_id, credits, amount_kobo, currency, topup_key_id=None, claim_hash=""): raise NotImplementedError
    def get_payment(self, reference): raise NotImplementedError
    def credit_payment(self, reference, key_hash, prefix): raise NotImplementedError
    def claim_payment(self, reference): raise NotImplementedError
    def record_usage(self, key_id, endpoint, plots): raise NotImplementedError
    def usage_totals(self): raise NotImplementedError
    def usage_recent(self, key_id=None, limit=20): raise NotImplementedError


class SqliteKeyStore(KeyStore):
    def __init__(self, path):
        self.path = path
        parent = os.path.dirname(os.path.abspath(path))
        os.makedirs(parent, exist_ok=True)
        with self._conn() as db:
            try:
                db.execute("PRAGMA journal_mode=WAL")
            except sqlite3.DatabaseError:
                pass
            db.executescript(_SCHEMA)
            if "claim_hash" not in {r["name"] for r in db.execute("PRAGMA table_info(payments)")}:
                db.execute("ALTER TABLE payments ADD COLUMN claim_hash TEXT NOT NULL DEFAULT ''")  # database made before claim tokens: those rows can never be claimed

    def _conn(self):
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        db.row_factory = sqlite3.Row
        return _Closing(db)

    @contextmanager
    def _tx(self):
        """One connection, one write transaction taken up front (BEGIN IMMEDIATE), so concurrent writers queue instead of racing."""
        with self._conn() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
            except BaseException:
                db.execute("ROLLBACK")
                raise
            else:
                db.execute("COMMIT")

    @staticmethod
    def _rec(row):
        if row is None:
            return None
        return KeyRecord(row["id"], row["prefix"], row["label"], row["email"], row["credits_remaining"], row["created_at"], bool(row["revoked"]), row["key_hash"])

    def create_key(self, key_hash, prefix, label="", email="", credits=0):
        with self._tx() as db:
            return self._insert_key(db, key_hash, prefix, label, email, credits)

    def _insert_key(self, db, key_hash, prefix, label, email, credits):
        cur = db.execute(
            "INSERT INTO keys (key_hash, prefix, label, email, credits_remaining, created_at) VALUES (?,?,?,?,?,?)",
            (key_hash, prefix, label, email, int(credits), _now()),
        )
        return self._rec(db.execute("SELECT * FROM keys WHERE id=?", (cur.lastrowid,)).fetchone())

    def get_by_hash(self, key_hash):
        with self._conn() as db:
            return self._rec(db.execute("SELECT * FROM keys WHERE key_hash=?", (key_hash,)).fetchone())

    def get(self, key_id):
        with self._conn() as db:
            return self._rec(db.execute("SELECT * FROM keys WHERE id=?", (int(key_id),)).fetchone())

    def find_by_prefix(self, prefix):
        with self._conn() as db:
            return [self._rec(r) for r in db.execute("SELECT * FROM keys WHERE prefix=? ORDER BY id", (prefix,)).fetchall()]

    def list_keys(self):
        with self._conn() as db:
            return [self._rec(r) for r in db.execute("SELECT * FROM keys ORDER BY id").fetchall()]

    def add_credits(self, key_id, n):
        """Add n credits (n may not be negative). Returns the new balance, or None for an unknown key."""
        with self._tx() as db:
            return self._add(db, key_id, n)

    @staticmethod
    def _add(db, key_id, n):
        if n < 0:
            raise ValueError("credits to add must not be negative")
        cur = db.execute("UPDATE keys SET credits_remaining = credits_remaining + ? WHERE id=?", (int(n), int(key_id)))
        if cur.rowcount == 0:
            return None
        return db.execute("SELECT credits_remaining FROM keys WHERE id=?", (int(key_id),)).fetchone()[0]

    def spend(self, key_id, n):
        """Take n credits only if the key is live and holds at least n, in ONE statement. Returns the new balance, or None when it
        did not (unknown, revoked or too few): the balance can never go negative, whatever runs at the same time.
        n must be a positive whole number: a zero or negative n would add credits (or do nothing), so it is refused."""
        _check_spend(n)
        with self._tx() as db:
            cur = db.execute(
                "UPDATE keys SET credits_remaining = credits_remaining - ? WHERE id=? AND revoked=0 AND credits_remaining >= ?",
                (int(n), int(key_id), int(n)),
            )
            if cur.rowcount == 0:
                return None
            return db.execute("SELECT credits_remaining FROM keys WHERE id=?", (int(key_id),)).fetchone()[0]

    def revoke(self, key_id):
        with self._tx() as db:
            return db.execute("UPDATE keys SET revoked=1 WHERE id=?", (int(key_id),)).rowcount > 0

    # ---- Paystack payments: one row per checkout reference, which is also the idempotency record ----

    def begin_payment(self, reference, email, pack_id, credits, amount_kobo, currency, topup_key_id=None, claim_hash=""):
        """claim_hash is the sha256 of the buyer's claim token (the plaintext is never stored)."""
        with self._tx() as db:
            db.execute(
                "INSERT INTO payments (reference, email, pack_id, credits, amount_kobo, currency, topup_key_id, claim_hash, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (reference, email, pack_id, int(credits), int(amount_kobo), currency, topup_key_id, claim_hash, _now()),
            )

    def get_payment(self, reference):
        with self._conn() as db:
            row = db.execute("SELECT * FROM payments WHERE reference=?", (reference,)).fetchone()
            return dict(row) if row else None

    def credit_payment(self, reference, key_hash, prefix):
        """Apply a verified payment exactly once. Returns "credited", "duplicate" (already applied: nothing changes) or "unknown"
        (no checkout with that reference). A top-up goes to the named live key; otherwise a new key with this hash is created."""
        with self._tx() as db:
            pay = db.execute("SELECT * FROM payments WHERE reference=?", (reference,)).fetchone()
            if pay is None:
                return "unknown"
            if pay["status"] == "credited":
                return "duplicate"
            target = pay["topup_key_id"]
            row = db.execute("SELECT id, revoked FROM keys WHERE id=?", (target,)).fetchone() if target is not None else None
            if row is not None and not row["revoked"]:
                self._add(db, row["id"], pay["credits"])
                key_id, new_key = row["id"], 0
            else:
                key_id, new_key = self._insert_key(db, key_hash, prefix, f"paystack:{pay['pack_id']}", pay["email"], pay["credits"]).id, 1
            db.execute("UPDATE payments SET status='credited', key_id=?, new_key=?, credited_at=? WHERE reference=?", (key_id, new_key, _now(), reference))
            return "credited"

    def claim_payment(self, reference):
        """Mark a new-key payment claimed. Returns (state, payment) with state "claim" (this caller may now show the key, once),
        "claimed" (already taken), "topup" (it credited an existing key, no key to hand out), "pending" or "unknown"."""
        with self._tx() as db:
            pay = db.execute("SELECT * FROM payments WHERE reference=?", (reference,)).fetchone()
            if pay is None:
                return "unknown", None
            pay = dict(pay)
            if pay["status"] != "credited":
                return "pending", pay
            if not pay["new_key"]:
                return "topup", pay
            if pay["claimed"]:
                return "claimed", pay
            db.execute("UPDATE payments SET claimed=1 WHERE reference=? AND claimed=0", (reference,))
            return "claim", pay

    # ---- usage log: one row per successful keyed call. Nothing about the request is kept beyond these four fields. ----

    def record_usage(self, key_id, endpoint, plots):
        with self._tx() as db:
            db.execute("INSERT INTO usage (key_id, endpoint, plots, created_at) VALUES (?,?,?,?)", (int(key_id), endpoint, max(0, int(plots)), _now()))

    def usage_totals(self):
        """Per key: [{key_id, calls, plots, last_used}], busiest first."""
        with self._conn() as db:
            rows = db.execute("SELECT key_id, COUNT(*) AS calls, SUM(plots) AS plots, MAX(created_at) AS last_used FROM usage GROUP BY key_id ORDER BY plots DESC, key_id").fetchall()
            return [dict(r) for r in rows]

    def usage_recent(self, key_id=None, limit=20):
        """The last `limit` calls, newest first, optionally for one key: [{key_id, endpoint, plots, created_at}]."""
        limit = max(1, int(limit))
        with self._conn() as db:
            if key_id is None:
                rows = db.execute("SELECT key_id, endpoint, plots, created_at FROM usage ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            else:
                rows = db.execute("SELECT key_id, endpoint, plots, created_at FROM usage WHERE key_id=? ORDER BY id DESC LIMIT ?", (int(key_id), limit)).fetchall()
            return [dict(r) for r in rows]


class _Closing:
    """sqlite3's own context manager commits but does not close; this closes the connection on exit."""

    def __init__(self, db):
        self.db = db

    def __enter__(self):
        return self.db

    def __exit__(self, *exc):
        self.db.close()
        return False


_stores = {}
_stores_lock = threading.Lock()


def store():
    """The KeyStore for this process: Postgres when KEYS_DATABASE_URL is set (the tables must already exist, see db/postgres_schema.sql),
    otherwise sqlite at KEYS_DB_PATH (created, with its schema, on first use of that path). Neither is connected to here for Postgres."""
    url = database_url()
    ident = ("pg", url) if url else ("sqlite", db_path())
    with _stores_lock:
        s = _stores.get(ident)
        if s is None:
            if url:
                from .keys_postgres import PostgresKeyStore  # psycopg is only imported when this store first connects

                s = PostgresKeyStore(url)
            else:
                s = SqliteKeyStore(ident[1])
            _stores[ident] = s
        return s


# ---- request side ----

def presented_key(request):
    """The key text a request carries, or None when it carries none. X-API-Key wins over Authorization: Bearer."""
    value = request.headers.get("x-api-key")
    if value is None:
        auth = request.headers.get("authorization", "")
        scheme, _, token = auth.partition(" ")
        if scheme.lower() != "bearer":
            return None
        value = token
    return value.strip()


def buy_url():
    """Where a person goes to buy credits, or None when billing is off here."""
    from . import billing

    if not billing.enabled():
        return None
    explicit = os.environ.get("BILLING_BUY_URL", "").strip()
    return explicit or (config.configured_base_url() or "") + "/v1/billing/packs"


def exhausted(remaining=0, needed=1):
    msg = "this API key has no credits left" if remaining <= 0 else f"this request needs {needed} credits and the key has {remaining}"
    return ApiError(402, "credits_exhausted", msg, extra={"credits_remaining": remaining, "buy_url": buy_url()})


def invalid():
    return ApiError(401, "invalid_api_key", "the API key is missing, unknown or revoked")


def well_formed(plaintext):
    """False for a presented key that can never match (empty, too long, wrong prefix): no store call is needed to refuse it."""
    return bool(plaintext) and len(plaintext) <= MAX_KEY_LEN and plaintext.startswith(KEY_PREFIX)


def lookup(plaintext):
    """The live KeyRecord for a presented key, or None. Compared in constant time."""
    if not well_formed(plaintext):
        return None
    h = hash_key(plaintext)
    rec = store().get_by_hash(h)
    if rec is None or not hmac.compare_digest(rec.key_hash, h) or rec.revoked:
        return None
    return rec


# Key hashes whose lookup just came back unknown or revoked. A well formed key is 128 bits of randomness and is never created after it was
# presented, so a key that failed once keeps failing: a repeat of it from an address already far past its failure limit is refused without
# a store call. Only failed hashes are kept (never a valid one), so a valid key can never be refused by this cache.
NEGATIVE_TTL_S = 300.0
NEGATIVE_MAX = 2048
_negative = OrderedDict()  # key_hash -> monotonic time it failed
_negative_lock = threading.Lock()


def remember_failed(plaintext):
    h = hash_key(plaintext)
    now = time.monotonic()
    with _negative_lock:
        _negative[h] = now
        _negative.move_to_end(h)
        while len(_negative) > NEGATIVE_MAX or (_negative and now - next(iter(_negative.values())) > NEGATIVE_TTL_S):
            _negative.popitem(last=False)


def recently_failed(plaintext):
    h = hash_key(plaintext)
    with _negative_lock:
        t = _negative.get(h)
        return t is not None and time.monotonic() - t <= NEGATIVE_TTL_S


def authenticate(request):
    """None when the request carries no key (anonymous: the old path). The KeyRecord of a valid key with credits.
    Raises ApiError 401 (unknown or revoked) or 402 (no credits)."""
    plaintext = presented_key(request)
    if plaintext is None:
        return None
    rec = lookup(plaintext)
    if rec is None:
        raise invalid()
    if rec.credits_remaining < 1:
        raise exhausted(0)
    return rec


def current(request):
    """The KeyRecord the rate-limit dependency attached to this request, or None for an anonymous request."""
    state = getattr(request, "state", None)
    return getattr(state, "api_key", None)


def _tally(request, n):
    if request is not None:
        request.state.plots_charged = getattr(request.state, "plots_charged", 0) + n


def charge(rec, n, request=None):
    """Take n credits atomically or raise 402. Returns the balance after. n == 0 takes nothing. With a request, the net plots
    charged on it are tallied for record_usage."""
    if n <= 0:
        return balance(rec)
    left = store().spend(rec.id, n)
    if left is None:
        raise exhausted(balance(rec), n)
    _tally(request, n)
    return left


def refund(rec, n, request=None):
    """Give back n credits (work that failed on the server's side). Never raises."""
    if n > 0:
        try:
            store().add_credits(rec.id, n)
            _tally(request, -n)
        except Exception as e:  # noqa: BLE001 - a refund problem must not hide the real answer, but it must not vanish either
            logging.getLogger("uvicorn.error").warning("could not refund %d credit(s) to a key (%s)", n, type(e).__name__)  # class only: no ids, no store text


def record_usage(rec, endpoint, request):
    """Log one successful keyed call: key id, endpoint, net plots charged. Never raises: a logging fault must not fail a paid answer."""
    try:
        store().record_usage(rec.id, endpoint, max(0, getattr(request.state, "plots_charged", 0)))
    except Exception:  # noqa: BLE001
        logging.getLogger("uvicorn.error").warning("could not record key usage")


def balance(rec):
    fresh = store().get(rec.id)
    return fresh.credits_remaining if fresh else 0


def balance_or_none(rec):
    """The balance for the X-Credits-Remaining header, or None when the store cannot answer. Never raises: it runs after a customer
    has been charged and the answer computed, so a store fault here must not turn a paid answer into an error."""
    try:
        return balance(rec)
    except Exception:  # noqa: BLE001
        logging.getLogger("uvicorn.error").warning("could not read the key balance")
        return None


# ---- off the event loop ----
# The Postgres store is synchronous (one psycopg connection per call), so a store call made straight from an async route would
# freeze every request on the loop for the length of the database round trip. Routes call these instead: the same functions, run in a
# worker thread, under their own small limiter so a slow database cannot take every thread the rest of the app shares.

STORE_THREADS = 8
SUSPECT_THREADS = 2  # lookups from an address that already failed too often share this smaller lane, so they cannot hold every thread
_store_limiter = None
_suspect_limiter = None


def _limiter():
    global _store_limiter
    if _store_limiter is None:
        _store_limiter = anyio.CapacityLimiter(STORE_THREADS)
    return _store_limiter


def _suspect_lane():
    global _suspect_limiter
    if _suspect_limiter is None:
        _suspect_limiter = anyio.CapacityLimiter(SUSPECT_THREADS)
    return _suspect_limiter


async def offload(fn, *args, suspect=False, **kwargs):
    """Run a blocking store call in a worker thread. Not abandoned if the client disconnects: a charge that started must finish.
    suspect=True uses the small shared lane (see SUSPECT_THREADS); a valid key found there is still served, just queued behind fewer threads."""
    return await to_thread.run_sync(partial(fn, *args, **kwargs), limiter=_suspect_lane() if suspect else _limiter())


async def acharge(rec, n, request=None):
    """Take the credits off the event loop. If the caller is cancelled (a client that disconnects, a timeout) the charge is settled first
    and, if it went through, given back before the cancellation continues: a charge is never left standing for work that was not done.
    A charge still waiting for a thread when the cancel arrives is skipped, so it takes nothing and refunds nothing."""
    lock, state = threading.Lock(), {"cancelled": False, "took": False}

    def run():
        with lock:
            if state["cancelled"]:
                return None
        out = charge(rec, n, request)
        with lock:
            state["took"] = True  # only after the spend succeeded
        return out

    work = asyncio.ensure_future(offload(run))
    try:
        return await asyncio.shield(work)  # the spend itself is never interrupted half way
    except asyncio.CancelledError:
        with lock:
            state["cancelled"] = True
        with anyio.CancelScope(shield=True):
            try:
                await work  # settle: a queued run skips itself, a running one finishes
            except Exception:  # noqa: BLE001 - the cancellation is what the caller sees; a refused charge (402) took nothing
                pass
            if state["took"]:
                await offload(refund, rec, n, request)
        raise


async def arefund(rec, n, request=None):
    return await offload(refund, rec, n, request)


async def arecord_usage(rec, endpoint, request):
    """Never raises: usage is only a log, and by now the customer has been charged and the answer computed."""
    try:
        return await offload(record_usage, rec, endpoint, request)
    except Exception as e:  # noqa: BLE001 - a lane or thread fault must not turn a paid answer into an error
        logging.getLogger("uvicorn.error").warning("could not record key usage (%s)", type(e).__name__)


async def abalance_header(rec):
    """str(balance) for the credits header, or None (set no header) when the store cannot answer."""
    left = await offload(balance_or_none, rec)
    return None if left is None else str(left)


async def alookup(plaintext):
    return await offload(lookup, plaintext)


LOOKUP_TIMEOUT_S = 2.0  # most a key lookup may wait for a thread plus run before the caller is told to retry
SUSPECT_MAX_WAITERS = 32  # lookups queued for the suspect lane, all addresses together
SUSPECT_PER_IP = 8  # lookups one address may have queued or running in the suspect lane: one flooding address cannot starve another
_suspect_ip = {}  # ip -> lookups queued or running in the suspect lane (touched only on the event loop)
_no_cap = None  # the lanes are the real bound; this only lets to_thread skip the shared 40-thread default


def busy(retry_after=2):
    return ApiError(503, "server_busy", "the key store is busy, try again in a moment", headers={"Retry-After": str(retry_after)})


def _unbounded():
    global _no_cap
    if _no_cap is None:
        _no_cap = anyio.CapacityLimiter(math.inf)
    return _no_cap


async def _bounded_lookup(lane, fn, timeout=None):
    """Run fn in a worker thread holding one token of `lane`, waiting and running together for at most `timeout` seconds, then ApiError 503.
    Unlike to_thread's own limiter, the token is held until the thread REALLY finishes even when the caller gave up, so the lane stays a true
    bound on threads. Only for reads: an abandoned thread finishes by itself, bounded by the store's own timeouts."""
    token, loop, lock, state, released = object(), asyncio.get_running_loop(), threading.Lock(), ["new"], []

    def release():  # on the event loop only, once
        if not released:
            released.append(1)
            lane.release_on_behalf_of(token)

    def run():
        with lock:
            if state[0] == "abandoned":  # the caller gave up before this thread ever started: do not touch the store
                return None
            state[0] = "started"
        try:
            return fn()
        finally:
            loop.call_soon_threadsafe(release)

    with anyio.move_on_after(LOOKUP_TIMEOUT_S if timeout is None else timeout) as scope:
        await lane.acquire_on_behalf_of(token)
        try:
            return await to_thread.run_sync(run, abandon_on_cancel=True, limiter=_unbounded())
        finally:
            with lock:
                if state[0] == "new":  # never started: nothing will release the token for us
                    state[0] = "abandoned"
                    release()
    raise busy()  # only a timeout of our own scope gets here


async def aauthenticate(request, suspect=False, ip=None):
    """authenticate() off the event loop with a bounded wait. suspect=True uses the small shared lane, capped overall and per address; a
    lookup that cannot get a thread or finish in LOOKUP_TIMEOUT_S answers 503 with Retry-After (a retry, never a verdict on the key)."""
    if not suspect:
        return await _bounded_lookup(_limiter(), partial(authenticate, request))
    lane = _suspect_lane()
    if lane.statistics().tasks_waiting >= SUSPECT_MAX_WAITERS or _suspect_ip.get(ip, 0) >= SUSPECT_PER_IP:
        raise busy()
    _suspect_ip[ip] = _suspect_ip.get(ip, 0) + 1
    try:
        return await _bounded_lookup(lane, partial(authenticate, request))
    finally:
        _suspect_ip[ip] -= 1
        if not _suspect_ip[ip]:
            del _suspect_ip[ip]
