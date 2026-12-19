"""Postgres implementation of the KeyStore (see keys.py), selected when KEYS_DATABASE_URL is set. Meant for a Supabase Postgres so
balances survive a redeploy (Render's free disk is wiped).

The app never creates anything: the schema `deforestation` and its tables must already exist, made by the operator with
db/postgres_schema.sql. Every table is schema-qualified, so nothing depends on search_path (which a transaction-mode pooler does
not keep between statements).

Connections: one short-lived connection per store call, opened with a 5 second connect timeout and closed on exit. No pool on
purpose: the service runs one worker, the Supabase pooler (port 6543, transaction mode) already pools server connections, and a
client pool would add a dependency to the hash-locked image. The price is one connection handshake per call. Server-side prepared
statements are off (prepare_threshold=None) because transaction-mode pooling cannot keep them.

TLS: when the connection string names no sslmode (and PGSSLMODE is not set) the store connects with sslmode=require. Name
sslmode=verify-full in the string to also verify the server certificate and host name (see the README).

The connection string is a secret. It is only handed to psycopg.connect; it is never logged, never put in an error body, and a
failure to connect or talk to the database becomes a plain 502 with no detail. All SQL is parameterized (%s placeholders).

Transactions: each method that writes runs in one transaction (committed on success, rolled back on any error). Crediting a payment
takes the payment row with SELECT ... FOR UPDATE, so two webhook replays at once queue on that row and the second sees "credited".
Spending is a single conditional UPDATE, so a balance cannot go negative (and the table has CHECK (credits_remaining >= 0)).
"""
import logging
import os
import re
from contextlib import contextmanager
from datetime import datetime, timezone

from .errors import INTERNAL_MESSAGE, ApiError
from .keys import KeyRecord, KeyStore, _check_spend

CONNECT_TIMEOUT_S = 5
STATEMENT_TIMEOUT = "5s"
_SET_STATEMENT_TIMEOUT = f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT}'"
TCP_PARAMS = {"keepalives": 1, "keepalives_idle": 30, "keepalives_interval": 10, "keepalives_count": 3, "tcp_user_timeout": 30000}  # tcp_user_timeout in ms

# SQL is plain constants (no string building): values are bound with %s, and the schema name is written out.
_INSERT_KEYS_1 = "INSERT INTO deforestation.keys (key_hash, prefix, label, email, credits_remaining) VALUES (%s,%s,%s,%s,%s) RETURNING *"
_SELECT_KEYS_2 = "SELECT * FROM deforestation.keys WHERE key_hash=%s"
_SELECT_KEYS_3 = "SELECT * FROM deforestation.keys WHERE id=%s"
_SELECT_KEYS_4 = "SELECT * FROM deforestation.keys WHERE prefix=%s ORDER BY id"
_SELECT_KEYS_5 = "SELECT * FROM deforestation.keys ORDER BY id"
_UPDATE_KEYS_6 = "UPDATE deforestation.keys SET credits_remaining = credits_remaining + %s WHERE id=%s RETURNING credits_remaining"
_UPDATE_KEYS_7 = "UPDATE deforestation.keys SET credits_remaining = credits_remaining - %s WHERE id=%s AND NOT revoked AND credits_remaining >= %s RETURNING credits_remaining"
_UPDATE_KEYS_8 = "UPDATE deforestation.keys SET revoked=true WHERE id=%s"
_INSERT_PAYMENTS_9 = "INSERT INTO deforestation.payments (reference, email, pack_id, credits, amount_kobo, currency, topup_key_id, claim_hash) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)"
_SELECT_PAYMENTS_10 = "SELECT * FROM deforestation.payments WHERE reference=%s"
_SELECT_PAYMENTS_11 = "SELECT * FROM deforestation.payments WHERE reference=%s FOR UPDATE"
_SELECT_KEYS_12 = "SELECT id, revoked FROM deforestation.keys WHERE id=%s FOR UPDATE"
_UPDATE_PAYMENTS_13 = "UPDATE deforestation.payments SET status='credited', key_id=%s, new_key=%s, credited_at=now() WHERE reference=%s AND status <> 'credited'"
_UPDATE_PAYMENTS_14 = "UPDATE deforestation.payments SET claimed=true WHERE reference=%s AND NOT claimed"
_INSERT_USAGE_15 = "INSERT INTO deforestation.usage (key_id, endpoint, plots) VALUES (%s,%s,%s)"
_SELECT_USAGE_16 = "SELECT key_id, COUNT(*) AS calls, SUM(plots) AS plots, MAX(created_at) AS last_used FROM deforestation.usage GROUP BY key_id ORDER BY SUM(plots) DESC, key_id"
_SELECT_USAGE_17 = "SELECT key_id, endpoint, plots, created_at FROM deforestation.usage ORDER BY id DESC LIMIT %s"
_SELECT_USAGE_18 = "SELECT key_id, endpoint, plots, created_at FROM deforestation.usage WHERE key_id=%s ORDER BY id DESC LIMIT %s"


def _sslmode_chosen(url):
    """True when the operator chose a TLS mode, in the URL (?sslmode=...), a key=value string, or the PGSSLMODE environment variable."""
    return bool(os.environ.get("PGSSLMODE", "").strip()) or re.search(r"(?:^|[?&\s])sslmode\s*=", url) is not None


def _unavailable():
    return ApiError(502, "upstream_unavailable", "the key store could not be reached, try again", headers={"Retry-After": "5"})


def _iso(value):
    """timestamptz comes back as a datetime; render it like the sqlite store's "2026-01-02T03:04:05Z"."""
    if isinstance(value, datetime):
        if value.utcoffset() is not None:
            value = value.astimezone(timezone.utc)
        return value.strftime("%Y-%m-%dT%H:%M:%SZ")
    return value if value is None else str(value)


def _row_dict(row):
    return {k: (_iso(v) if isinstance(v, datetime) else v) for k, v in row.items()}


class PostgresKeyStore(KeyStore):
    def __init__(self, url, connect=None):
        """`connect` (tests only) replaces psycopg.connect: connect(url) must return a connection usable as a context manager with
        .execute(sql, params) returning a cursor with .fetchone()/.fetchall()/.rowcount, rows being dicts."""
        self._url = url
        self._connect_fn = connect

    def __repr__(self):  # a stray print or log of the store must not carry the connection string
        return "PostgresKeyStore()"

    def _open(self):
        try:
            if self._connect_fn is not None:
                return self._connect_fn(self._url)
            import psycopg  # lazy: only a process with KEYS_DATABASE_URL needs it
            from psycopg.rows import dict_row

            extra = {} if _sslmode_chosen(self._url) else {"sslmode": "require"}  # never fall back to a plaintext connection by omission
            # keepalives and a user timeout make a connection that a NAT or pooler silently dropped fail in seconds, not at the OS default
            # (hours); anything the operator already put in the URL wins. Connection parameters, so a pooler never sees them as startup options.
            for name, value in TCP_PARAMS.items():
                if not re.search(rf"(^|[?&\s]){name}=", self._url):
                    extra[name] = value
            return psycopg.connect(self._url, connect_timeout=CONNECT_TIMEOUT_S, prepare_threshold=None, row_factory=dict_row, **extra)
        except ImportError:
            logging.getLogger("uvicorn.error").error("KEYS_DATABASE_URL is set but psycopg is not installed")
            raise _unavailable() from None
        except Exception:  # noqa: BLE001 - psycopg messages can name the host and user: report nothing
            logging.getLogger("uvicorn.error").warning("key store: could not connect to Postgres")
            raise _unavailable() from None

    @contextmanager
    def _tx(self):
        """One connection, one transaction: `with conn` commits on success and rolls back on an exception, then closes it."""
        conn = self._open()
        try:
            with conn:
                # A query that hangs (a lock, a stalled disk) must not hold a worker thread for ever. SET LOCAL lasts for this transaction only and
                # is a statement, not a startup option: poolers (pgbouncer, Supabase) reject startup options.
                conn.execute(_SET_STATEMENT_TIMEOUT)
                yield conn
        except ApiError:
            raise
        except Exception as e:  # noqa: BLE001
            if _is_transport_error(e):
                logging.getLogger("uvicorn.error").warning("key store: Postgres connection failed (%s)", type(e).__name__)
                raise _unavailable() from None
            if type(e).__module__.split(".")[0] == "psycopg":
                # A constraint or data error: its message carries a DETAIL line with the offending values, for example the key_hash. Log
                # the class and SQLSTATE only, and answer with the generic 500 so no traceback with that text is ever written.
                logging.getLogger("uvicorn.error").error("key store: database error (%s, sqlstate %s)", type(e).__name__, getattr(e, "sqlstate", None))
                raise ApiError(500, "internal_error", INTERNAL_MESSAGE) from None
            raise  # a bug of our own: the generic 500 handler hides the text

    @staticmethod
    def _rec(row):
        if row is None:
            return None
        return KeyRecord(row["id"], row["prefix"], row["label"], row["email"], row["credits_remaining"], _iso(row["created_at"]), bool(row["revoked"]), row["key_hash"])

    # ---- keys ----

    def create_key(self, key_hash, prefix, label="", email="", credits=0):
        with self._tx() as db:
            return self._insert_key(db, key_hash, prefix, label, email, credits)

    def _insert_key(self, db, key_hash, prefix, label, email, credits):
        row = db.execute(
            _INSERT_KEYS_1,
            (key_hash, prefix, label, email, int(credits)),
        ).fetchone()
        return self._rec(row)

    def get_by_hash(self, key_hash):
        with self._tx() as db:
            return self._rec(db.execute(_SELECT_KEYS_2, (key_hash,)).fetchone())

    def get(self, key_id):
        with self._tx() as db:
            return self._rec(db.execute(_SELECT_KEYS_3, (int(key_id),)).fetchone())

    def find_by_prefix(self, prefix):
        with self._tx() as db:
            return [self._rec(r) for r in db.execute(_SELECT_KEYS_4, (prefix,)).fetchall()]

    def list_keys(self):
        with self._tx() as db:
            return [self._rec(r) for r in db.execute(_SELECT_KEYS_5).fetchall()]

    def add_credits(self, key_id, n):
        """Add n credits (n may not be negative). Returns the new balance, or None for an unknown key."""
        with self._tx() as db:
            return self._add(db, key_id, n)

    @staticmethod
    def _add(db, key_id, n):
        if n < 0:
            raise ValueError("credits to add must not be negative")
        row = db.execute(
            _UPDATE_KEYS_6, (int(n), int(key_id))
        ).fetchone()
        return row["credits_remaining"] if row else None

    def spend(self, key_id, n):
        """Take n credits only if the key is live and holds at least n, in ONE statement. Returns the new balance, or None when it
        did not (unknown, revoked or too few). Postgres re-checks the WHERE against the latest row version under the row lock, so
        concurrent spends cannot overdraw. n must be a positive whole number (see keys._check_spend)."""
        _check_spend(n)
        with self._tx() as db:
            row = db.execute(
                _UPDATE_KEYS_7,
                (int(n), int(key_id), int(n)),
            ).fetchone()
            return row["credits_remaining"] if row else None

    def revoke(self, key_id):
        with self._tx() as db:
            return db.execute(_UPDATE_KEYS_8, (int(key_id),)).rowcount > 0

    # ---- Paystack payments ----

    def begin_payment(self, reference, email, pack_id, credits, amount_kobo, currency, topup_key_id=None, claim_hash=""):
        """claim_hash is the sha256 of the buyer's claim token (the plaintext is never stored)."""
        with self._tx() as db:
            db.execute(
                _INSERT_PAYMENTS_9,
                (reference, email, pack_id, int(credits), int(amount_kobo), currency, topup_key_id, claim_hash),
            )

    def get_payment(self, reference):
        with self._tx() as db:
            row = db.execute(_SELECT_PAYMENTS_10, (reference,)).fetchone()
            return _row_dict(row) if row else None

    def credit_payment(self, reference, key_hash, prefix):
        """Apply a verified payment exactly once. Returns "credited", "duplicate" or "unknown" (see SqliteKeyStore.credit_payment).
        The payment row is locked first (FOR UPDATE): a concurrent replay waits here, then sees status "credited". The final
        UPDATE also carries status <> 'credited', and a zero rowcount rolls the whole transaction back, as a second guard."""
        try:
            with self._tx() as db:
                pay = db.execute(_SELECT_PAYMENTS_11, (reference,)).fetchone()
                if pay is None:
                    return "unknown"
                if pay["status"] == "credited":
                    return "duplicate"
                target = pay["topup_key_id"]
                row = db.execute(_SELECT_KEYS_12, (target,)).fetchone() if target is not None else None
                if row is not None and not row["revoked"]:
                    self._add(db, row["id"], pay["credits"])
                    key_id, new_key = row["id"], False
                else:
                    key_id, new_key = self._insert_key(db, key_hash, prefix, f"paystack:{pay['pack_id']}", pay["email"], pay["credits"]).id, True
                done = db.execute(
                    _UPDATE_PAYMENTS_13,
                    (key_id, new_key, reference),
                )
                if done.rowcount != 1:
                    raise _AlreadyCredited()
                return "credited"
        except _AlreadyCredited:
            return "duplicate"

    def claim_payment(self, reference):
        """Mark a new-key payment claimed. Returns (state, payment): "claim", "claimed", "topup", "pending" or "unknown"
        (see SqliteKeyStore.claim_payment). The flag flips with a conditional UPDATE under the row lock, so only one caller wins."""
        with self._tx() as db:
            pay = db.execute(_SELECT_PAYMENTS_11, (reference,)).fetchone()
            if pay is None:
                return "unknown", None
            pay = _row_dict(pay)
            if pay["status"] != "credited":
                return "pending", pay
            if not pay["new_key"]:
                return "topup", pay
            if pay["claimed"]:
                return "claimed", pay
            won = db.execute(_UPDATE_PAYMENTS_14, (reference,))
            if won.rowcount != 1:
                return "claimed", pay
            return "claim", pay

    # ---- usage log ----

    def record_usage(self, key_id, endpoint, plots):
        with self._tx() as db:
            db.execute(_INSERT_USAGE_15, (int(key_id), endpoint, max(0, int(plots))))

    def usage_totals(self):
        with self._tx() as db:
            rows = db.execute(
                _SELECT_USAGE_16
            ).fetchall()
            return [{**_row_dict(r), "calls": int(r["calls"]), "plots": int(r["plots"])} for r in rows]

    def usage_recent(self, key_id=None, limit=20):
        limit = max(1, int(limit))
        with self._tx() as db:
            if key_id is None:
                rows = db.execute(_SELECT_USAGE_17, (limit,)).fetchall()
            else:
                rows = db.execute(
                    _SELECT_USAGE_18, (int(key_id), limit)
                ).fetchall()
            return [_row_dict(r) for r in rows]


class _AlreadyCredited(Exception):
    """Raised inside credit_payment's transaction to roll it back; converted to "duplicate" by credit_payment."""


def _is_transport_error(e):
    """True for psycopg's connection-level failures (checked by name so psycopg is not imported here)."""
    names = {c.__name__ for c in type(e).__mro__}
    return bool(names & {"OperationalError", "InterfaceError"}) or isinstance(e, (OSError, TimeoutError))
