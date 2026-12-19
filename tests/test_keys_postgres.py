"""The Postgres key store, offline. psycopg is not needed and no server is touched: PostgresKeyStore takes a `connect` function, and
here that function returns a FakePg connection. FakePg runs the store's real SQL text on an in-memory-style sqlite file after a small
mechanical translation (%s to ?, schema prefix removed, FOR UPDATE removed, now() to CURRENT_TIMESTAMP), and a connection takes the
sqlite write lock when it opens, which stands in for Postgres row locks (writers queue). So these tests prove the store's LOGIC and
that its SQL is parameterized. They do NOT prove Postgres semantics (real row locks, RLS, privileges, psycopg itself); the same SQL
was run by hand against a throwaway local Postgres, see the report in the commit message and README."""
import logging
import re
import sqlite3
import sys
import threading
import types

import pytest
from fastapi.testclient import TestClient

from deforestation_engine import keys, keys_postgres
from deforestation_engine.errors import ApiError
from deforestation_engine.keys_postgres import PostgresKeyStore
from deforestation_engine.main import app

URL = "postgresql://deforestation_api:s3cr3t-pw@db.example.invalid:6543/postgres"

FAKE_DDL = """
CREATE TABLE keys (id INTEGER PRIMARY KEY AUTOINCREMENT, key_hash TEXT NOT NULL UNIQUE, prefix TEXT NOT NULL, label TEXT NOT NULL DEFAULT '',
  email TEXT NOT NULL DEFAULT '', credits_remaining INTEGER NOT NULL DEFAULT 0 CHECK (credits_remaining >= 0),
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, revoked INTEGER NOT NULL DEFAULT 0);
CREATE TABLE payments (reference TEXT PRIMARY KEY, email TEXT NOT NULL, pack_id TEXT NOT NULL, credits INTEGER NOT NULL, amount_kobo INTEGER NOT NULL,
  currency TEXT NOT NULL, topup_key_id INTEGER, key_id INTEGER, status TEXT NOT NULL DEFAULT 'initiated', new_key INTEGER NOT NULL DEFAULT 0,
  claimed INTEGER NOT NULL DEFAULT 0, claim_hash TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, credited_at TEXT);
CREATE TABLE usage (id INTEGER PRIMARY KEY AUTOINCREMENT, key_id INTEGER NOT NULL, endpoint TEXT NOT NULL, plots INTEGER NOT NULL CHECK (plots >= 0),
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
"""


class OperationalError(Exception):  # same class name as psycopg's: the store recognizes transport failures by name
    pass


class FakeCursor:
    def __init__(self, cur):
        self.cur = cur
        self.rowcount = cur.rowcount

    def fetchone(self):
        r = self.cur.fetchone()
        return dict(r) if r is not None else None

    def fetchall(self):
        return [dict(r) for r in self.cur.fetchall()]


class FakeConn:
    def __init__(self, path, log):
        self.db = sqlite3.connect(path, timeout=30, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.log = log
        self.settings, self.ran = getattr(log, "settings", []), False
        self.db.execute("BEGIN IMMEDIATE")  # the single writer lock: concurrent store calls queue, like row locks on one row

    def execute(self, sql, params=()):
        if sql.startswith("SET LOCAL "):  # a Postgres-only session setting: recorded apart, sqlite has no such statement
            assert not self.ran, "the timeout must be the first statement of the transaction"
            self.ran = True
            self.settings.append(sql)
            return FakeCursor(self.db.execute("SELECT 1"))
        self.ran = True
        self.log.append((sql, tuple(params)))
        assert "%s" not in sql or sql.count("%s") == len(params), sql
        lite = sql.replace("deforestation.", "").replace(" FOR UPDATE", "").replace("now()", "CURRENT_TIMESTAMP").replace("%s", "?")
        return FakeCursor(self.db.execute(lite, tuple(params)))

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.db.execute("ROLLBACK" if exc_type else "COMMIT")
        self.db.close()
        return False


@pytest.fixture
def fake_pg(tmp_path):
    path = str(tmp_path / "fakepg.db")
    setup = sqlite3.connect(path)
    setup.executescript(FAKE_DDL)
    setup.close()
    class Log(list):
        settings = []

    log = Log()
    log.settings = []
    store = PostgresKeyStore(URL, connect=lambda url: FakeConn(path, log))
    store.log = log
    return store


@pytest.fixture(params=["sqlite", "postgres"])
def any_store(request, tmp_path):
    """The same behaviour tests run on both implementations."""
    if request.param == "sqlite":
        return keys.SqliteKeyStore(str(tmp_path / "s.db"))
    return request.getfixturevalue("fake_pg")


def mk(store, credits=5, n=1):
    return store.create_key(f"h{n:063d}", f"dfk_{n:04d}", "lbl", "a@b.co", credits)


# ---------- selection and laziness ----------


def test_store_is_sqlite_without_the_url_and_postgres_with_it_and_connects_to_nothing(monkeypatch):
    keys._stores.clear()
    assert isinstance(keys.store(), keys.SqliteKeyStore)
    monkeypatch.setitem(sys.modules, "psycopg", None)  # an import of psycopg would now raise: building the store must not import it
    monkeypatch.setenv("KEYS_DATABASE_URL", URL)
    s = keys.store()
    assert isinstance(s, PostgresKeyStore) and keys.store() is s
    assert URL not in repr(s) and "s3cr3t" not in repr(s)
    monkeypatch.delenv("KEYS_DATABASE_URL")
    assert isinstance(keys.store(), keys.SqliteKeyStore)
    keys._stores.clear()


def test_a_blank_url_means_sqlite(monkeypatch):
    keys._stores.clear()
    monkeypatch.setenv("KEYS_DATABASE_URL", "   ")
    assert isinstance(keys.store(), keys.SqliteKeyStore)
    keys._stores.clear()


# ---------- behaviour shared by both stores ----------


def test_create_get_list_revoke_and_find(any_store):
    rec = mk(any_store, 3)
    assert rec.credits_remaining == 3 and not rec.revoked and rec.key_hash.startswith("h")
    assert any_store.get(rec.id).prefix == "dfk_0001" and any_store.get_by_hash(rec.key_hash).id == rec.id
    assert [k.id for k in any_store.find_by_prefix("dfk_0001")] == [rec.id] and len(any_store.list_keys()) == 1
    assert any_store.revoke(rec.id) and any_store.get(rec.id).revoked and not any_store.revoke(999)
    assert any_store.get(999) is None and any_store.get_by_hash("nope") is None


def test_spend_is_all_or_nothing_never_negative_and_skips_revoked(any_store):
    rec = mk(any_store, 3)
    assert any_store.spend(rec.id, 2) == 1
    assert any_store.spend(rec.id, 2) is None and any_store.get(rec.id).credits_remaining == 1
    assert any_store.add_credits(rec.id, 4) == 5 and any_store.add_credits(404, 1) is None
    with pytest.raises(ValueError):
        any_store.add_credits(rec.id, -1)
    any_store.revoke(rec.id)
    assert any_store.spend(rec.id, 1) is None and any_store.get(rec.id).credits_remaining == 5


@pytest.mark.parametrize("bad", [0, -1, -50, True, 1.5, "2", None])
def test_spend_rejects_a_zero_negative_or_non_integer_amount_on_both_stores(any_store, bad):
    rec = mk(any_store, 5)
    with pytest.raises(ValueError):
        any_store.spend(rec.id, bad)  # a negative n would otherwise hand credits out: balance - (-n)
    assert any_store.get(rec.id).credits_remaining == 5


def test_spend_never_goes_negative_under_threads(any_store):
    rec = mk(any_store, 20)
    wins = []

    def worker():
        for _ in range(5):
            if any_store.spend(rec.id, 1) is not None:
                wins.append(1)

    ts = [threading.Thread(target=worker) for _ in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(wins) == 20 and any_store.get(rec.id).credits_remaining == 0


def begin(store, ref="dfp_aaaaaaaa", topup=None, credits=7, claim_hash="ch"):
    store.begin_payment(ref, "buyer@example.org", "small", credits, 123400, "NGN", topup, claim_hash)


def test_credit_payment_new_key_once_then_duplicate(any_store):
    begin(any_store)
    assert any_store.get_payment("dfp_aaaaaaaa")["status"] == "initiated"
    assert any_store.credit_payment("dfp_aaaaaaaa", "k" * 64, "dfk_new1") == "credited"
    assert any_store.credit_payment("dfp_aaaaaaaa", "j" * 64, "dfk_new2") == "duplicate"
    assert any_store.credit_payment("dfp_zzzzzzzz", "x" * 64, "dfk_new3") == "unknown"
    ks = any_store.list_keys()
    assert len(ks) == 1 and ks[0].credits_remaining == 7 and ks[0].key_hash == "k" * 64
    pay = any_store.get_payment("dfp_aaaaaaaa")
    assert pay["status"] == "credited" and pay["key_id"] == ks[0].id and bool(pay["new_key"]) and pay["credited_at"]


def test_concurrent_webhook_replays_credit_exactly_once(any_store):
    rec = mk(any_store, 0)
    begin(any_store, topup=rec.id, credits=7)
    results = []

    def worker(i):
        results.append(any_store.credit_payment("dfp_aaaaaaaa", f"h{i:063d}", "dfk_x"))

    ts = [threading.Thread(target=worker, args=(i,)) for i in range(10)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(results) == ["credited"] + ["duplicate"] * 9
    assert any_store.get(rec.id).credits_remaining == 7 and len(any_store.list_keys()) == 1


def test_a_topup_to_a_revoked_key_makes_a_new_key(any_store):
    rec = mk(any_store, 1)
    any_store.revoke(rec.id)
    begin(any_store, topup=rec.id)
    assert any_store.credit_payment("dfp_aaaaaaaa", "n" * 64, "dfk_new") == "credited"
    assert any_store.get(rec.id).credits_remaining == 1 and len(any_store.list_keys()) == 2


def test_claim_is_one_time_even_under_threads(any_store):
    begin(any_store)
    assert any_store.claim_payment("dfp_aaaaaaaa")[0] == "pending" and any_store.claim_payment("dfp_nope0000")[0] == "unknown"
    any_store.credit_payment("dfp_aaaaaaaa", "k" * 64, "dfk_new1")
    out = []

    def worker():
        out.append(any_store.claim_payment("dfp_aaaaaaaa")[0])

    ts = [threading.Thread(target=worker) for _ in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(out) == ["claim"] + ["claimed"] * 7


def test_claim_of_a_topup_has_no_key_to_hand_out(any_store):
    rec = mk(any_store, 1)
    begin(any_store, topup=rec.id)
    any_store.credit_payment("dfp_aaaaaaaa", "n" * 64, "dfk_new")
    state, pay = any_store.claim_payment("dfp_aaaaaaaa")
    assert state == "topup" and pay["key_id"] == rec.id


def test_usage_totals_and_recent_hold_only_key_endpoint_plots_time(any_store):
    a, b = mk(any_store, 5, 1), mk(any_store, 5, 2)
    any_store.record_usage(a.id, "/v1/check", 1)
    any_store.record_usage(a.id, "/v1/check-batch", 3)
    any_store.record_usage(b.id, "/v1/report", 2)
    totals = {t["key_id"]: t for t in any_store.usage_totals()}
    assert totals[a.id]["calls"] == 2 and totals[a.id]["plots"] == 4 and totals[b.id]["plots"] == 2 and totals[a.id]["last_used"]
    recent = any_store.usage_recent(limit=2)
    assert [r["endpoint"] for r in recent] == ["/v1/report", "/v1/check-batch"]
    assert set(recent[0]) == {"key_id", "endpoint", "plots", "created_at"}
    assert [r["endpoint"] for r in any_store.usage_recent(a.id, 10)] == ["/v1/check-batch", "/v1/check"]
    any_store.record_usage(a.id, "/v1/check", -5)  # a negative count is stored as 0, never rejected on the request path
    assert any_store.usage_recent(a.id, 1)[0]["plots"] == 0


# ---------- the SQL itself ----------


def test_every_statement_is_parameterized_schema_qualified_and_locks_where_it_must(fake_pg):
    rec = mk(fake_pg, 5)
    fake_pg.spend(rec.id, 1)
    begin(fake_pg, ref="dfp_bbbbbbbb", claim_hash="HASHVALUE")
    fake_pg.credit_payment("dfp_bbbbbbbb", "SECRETHASH" + "0" * 54, "dfk_zzzz")
    fake_pg.claim_payment("dfp_bbbbbbbb")
    fake_pg.record_usage(rec.id, "/v1/check", 1)
    sqls = [s for s, _ in fake_pg.log]
    for sql, params in fake_pg.log:
        assert "deforestation." in sql
        for p in params:
            assert not (isinstance(p, str) and len(p) > 3 and p in sql), "a value was interpolated into the SQL text"
        assert "'" not in re.sub(r"'(credited|initiated)'", "", sql)  # no quoted literal besides the two fixed status words
    credit = [s for s in sqls if "FROM deforestation.payments WHERE reference=%s FOR UPDATE" in s]
    assert len(credit) == 2  # credit_payment and claim_payment both lock the payment row first
    assert any("UPDATE deforestation.payments SET status='credited'" in s and "AND status <> 'credited'" in s for s in sqls)
    assert any("SET credits_remaining = credits_remaining - %s" in s and "credits_remaining >= %s" in s and "NOT revoked" in s for s in sqls)
    assert any("SET claimed=true" in s and "AND NOT claimed" in s for s in sqls)


def test_the_double_credit_guard_rolls_back(fake_pg, monkeypatch):
    """If the status UPDATE matches nothing (someone credited between lock and update), the key insert is undone and the answer is duplicate."""
    begin(fake_pg)
    real = FakeConn.execute

    def sabotage(self, sql, params=()):
        if sql.startswith("UPDATE deforestation.payments SET status='credited'"):
            self.db.execute("UPDATE payments SET status='credited'")  # the other writer got there first
        return real(self, sql, params)

    monkeypatch.setattr(FakeConn, "execute", sabotage)
    assert fake_pg.credit_payment("dfp_aaaaaaaa", "k" * 64, "dfk_new1") == "duplicate"
    monkeypatch.setattr(FakeConn, "execute", real)
    assert fake_pg.list_keys() == [] and fake_pg.get_payment("dfp_aaaaaaaa")["status"] == "initiated"  # rolled back whole


# ---------- failure handling: no detail, no connection string ----------


def _assert_clean_502(e):
    assert e.status_code == 502 and e.code == "upstream_unavailable"
    text = f"{e.detail} {e.hint} {e.extra}"
    for secret in ("s3cr3t", "db.example", "deforestation_api", "password", "6543"):
        assert secret not in text


def test_a_connection_failure_is_a_plain_502_and_never_logs_the_url(caplog):
    def refuse(url):
        raise OperationalError(f"connection to server at db.example.invalid failed: password s3cr3t for {url}")

    s = PostgresKeyStore(URL, connect=refuse)
    with caplog.at_level(logging.DEBUG), pytest.raises(ApiError) as e:
        s.get(1)
    _assert_clean_502(e.value)
    assert e.value.__cause__ is None and e.value.__suppress_context__
    assert "s3cr3t" not in caplog.text and "db.example" not in caplog.text


def test_a_dropped_connection_mid_transaction_is_a_502(caplog):
    class Dying(FakeConn):
        def execute(self, sql, params=()):
            raise OperationalError("server closed the connection unexpectedly s3cr3t")

    s = PostgresKeyStore(URL, connect=lambda url: Dying(":memory:", []))
    with caplog.at_level(logging.DEBUG), pytest.raises(ApiError) as e:
        s.spend(1, 1)
    _assert_clean_502(e.value)
    assert "s3cr3t" not in caplog.text


def test_missing_psycopg_is_a_502_with_an_operator_log_line_and_no_url(monkeypatch, caplog):
    monkeypatch.setitem(sys.modules, "psycopg", None)
    with caplog.at_level(logging.DEBUG), pytest.raises(ApiError) as e:
        PostgresKeyStore(URL).get(1)
    _assert_clean_502(e.value)
    assert "psycopg is not installed" in caplog.text and "s3cr3t" not in caplog.text


def test_a_constraint_violation_is_not_disguised_as_an_outage(fake_pg):
    mk(fake_pg, 1)
    with pytest.raises(sqlite3.IntegrityError):  # stands in for psycopg.errors.UniqueViolation: a duplicate hash is a bug, not a 502
        mk(fake_pg, 1)


def test_a_psycopg_data_error_is_logged_without_its_detail_line_and_answers_a_plain_500(caplog):
    leaked = "Key (key_hash)=(" + "ab" * 32 + ") already exists."
    UniqueViolation = type("UniqueViolation", (Exception,), {"__module__": "psycopg.errors", "sqlstate": "23505"})

    class Rejecting(FakeConn):
        def execute(self, sql, params=()):
            raise UniqueViolation("duplicate key value violates unique constraint\nDETAIL:  " + leaked)

    s = PostgresKeyStore(URL, connect=lambda url: Rejecting(":memory:", []))
    with caplog.at_level(logging.DEBUG), pytest.raises(ApiError) as e:
        s.get(1)
    assert e.value.status_code == 500 and e.value.code == "internal_error"
    assert e.value.__cause__ is None and e.value.__suppress_context__
    assert "UniqueViolation" in caplog.text and "23505" in caplog.text
    assert "DETAIL" not in caplog.text and "ab" * 32 not in caplog.text and not any(r.exc_info for r in caplog.records)


@pytest.mark.parametrize("url,expected", [
    ("postgresql://u:p@h:6543/postgres", "require"),
    ("postgresql://u:p@h:6543/postgres?connect_timeout=3", "require"),
    ("postgresql://u:p@h:6543/postgres?sslmode=verify-full", None),
    ("postgresql://u:p@h:6543/postgres?application_name=x&sslmode=require", None),
    ("host=h user=u password=p sslmode=verify-full", None),
    ("host=h user=u password=p", "require"),
])
def test_sslmode_defaults_to_require_unless_the_operator_chose_one(monkeypatch, url, expected):
    seen = {}

    def connect(u, **kw):
        seen.update(kw)
        return FakeConn(":memory:", [])

    fake = type(sys)("psycopg")
    fake.connect = connect
    rows = type(sys)("psycopg.rows")
    rows.dict_row = object()
    monkeypatch.setitem(sys.modules, "psycopg", fake)
    monkeypatch.setitem(sys.modules, "psycopg.rows", rows)
    monkeypatch.delenv("PGSSLMODE", raising=False)
    PostgresKeyStore(url)._open()
    assert seen.get("sslmode") == expected
    monkeypatch.setenv("PGSSLMODE", "verify-ca")
    seen.clear()
    PostgresKeyStore(url)._open()
    assert "sslmode" not in seen  # the environment's choice is left alone


def test_over_http_a_dead_database_answers_502_without_details(monkeypatch):
    keys._stores.clear()
    monkeypatch.setenv("KEYS_DATABASE_URL", URL)

    def refuse(url):
        raise OperationalError("could not translate host name db.example.invalid password=s3cr3t")

    keys.store()._connect_fn = refuse
    c = TestClient(app, raise_server_exceptions=False)
    r = c.post("/v1/check", json={"geometry": {"type": "Point", "coordinates": [0, 0]}}, headers={"X-API-Key": "dfk_" + "a" * 40})
    assert r.status_code == 502 and r.json()["error"]["code"] == "upstream_unavailable" and r.headers["retry-after"] == "5"
    for secret in ("s3cr3t", "db.example", "OperationalError"):
        assert secret not in r.text
    keys._stores.clear()


def test_the_schema_file_is_present_and_safe():
    from pathlib import Path

    sql = (Path(__file__).resolve().parent.parent / "db" / "postgres_schema.sql").read_text(encoding="utf-8")
    for needle in ("CREATE TABLE IF NOT EXISTS deforestation.keys", "deforestation.payments", "deforestation.usage", "CHECK (credits_remaining >= 0)",
                   "ENABLE ROW LEVEL SECURITY", "REVOKE ALL ON SCHEMA deforestation FROM PUBLIC", "GRANT SELECT, INSERT, UPDATE ON", "Exposed schemas"):
        assert needle in sql
    grants = [line for line in sql.splitlines() if line.startswith("GRANT")]
    assert sql.count("ENABLE ROW LEVEL SECURITY") == 3 and not [g for g in grants if "ALL" in g.split("ON")[0] or "DELETE" in g or "TRUNCATE" in g]
    assert not re.search(r"PASSWORD\s+'(?!<|')", sql)  # only placeholders in angle brackets, never a real password
    assert chr(8212) not in sql


# ---------- timeouts: a hung query or a dead connection must not hold a worker thread ----------


def test_every_transaction_starts_with_a_local_statement_timeout(fake_pg):
    rec = mk(fake_pg, 2)
    fake_pg.spend(rec.id, 1)
    fake_pg.get(rec.id)
    assert fake_pg.log.settings == ["SET LOCAL statement_timeout = '5s'"] * 3  # one per transaction, never a startup option


def test_the_connection_asks_for_keepalives_and_a_tcp_user_timeout(monkeypatch):
    seen = {}
    fake = types.ModuleType("psycopg")
    fake.connect = lambda url, **kw: seen.update(url=url, **kw) or (_ for _ in ()).throw(OperationalError("stop"))
    rows = types.ModuleType("psycopg.rows")
    rows.dict_row = object()
    monkeypatch.setitem(sys.modules, "psycopg", fake)
    monkeypatch.setitem(sys.modules, "psycopg.rows", rows)
    with pytest.raises(ApiError):
        PostgresKeyStore(URL).get(1)
    for name in ("keepalives", "keepalives_idle", "keepalives_interval", "keepalives_count", "tcp_user_timeout"):
        assert seen[name] > 0
    assert "options" not in seen  # not a startup option: poolers reject them


def test_a_keepalive_the_operator_put_in_the_url_is_not_overridden(monkeypatch):
    seen = {}
    fake = types.ModuleType("psycopg")
    fake.connect = lambda url, **kw: seen.update(kw) or (_ for _ in ()).throw(OperationalError("stop"))
    rows = types.ModuleType("psycopg.rows")
    rows.dict_row = object()
    monkeypatch.setitem(sys.modules, "psycopg", fake)
    monkeypatch.setitem(sys.modules, "psycopg.rows", rows)
    with pytest.raises(ApiError):
        PostgresKeyStore(URL + "?keepalives_idle=5").get(1)
    assert "keepalives_idle" not in seen and "keepalives_count" in seen
