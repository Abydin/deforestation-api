"""Usage log (written on each successful keyed call) and the `usage` admin command."""
import sqlite3

from deforestation_engine import keys, main
from deforestation_engine.errors import ApiError
from test_keys_billing import CSV3, check, client, hdr, make_key, mocked, run_cli  # noqa: F401  (mocked is an autouse fixture there)


def usage_rows():
    with sqlite3.connect(keys.db_path()) as db:
        return db.execute("SELECT key_id, endpoint, plots FROM usage ORDER BY id").fetchall()


def test_a_keyed_check_logs_one_row_with_key_endpoint_and_plots():
    plain, rec = make_key(5)
    assert check(plain).status_code == 200
    assert usage_rows() == [(rec.id, "/v1/check", 1)]


def test_usage_has_no_room_for_bodies_coordinates_or_ips():
    make_key(1)
    with sqlite3.connect(keys.db_path()) as db:
        cols = [r[1] for r in db.execute("PRAGMA table_info(usage)")]
    assert cols == ["id", "key_id", "endpoint", "plots", "created_at"]


def test_anonymous_failed_and_refused_calls_log_nothing(monkeypatch):
    check()  # anonymous
    plain, rec = make_key(1)
    client.post("/v1/check", json={"geometry": {"type": "Point", "coordinates": [0, 0]}}, headers=hdr(plain))  # invalid: 422, refunded
    assert check(plain).status_code == 200  # the last credit
    assert check(plain).status_code == 402  # refused
    assert client.post("/v1/check", json={}, headers={"X-API-Key": "dfk_nope"}).status_code == 401

    async def boom(req):
        raise ApiError(504, "timeout", "slow")

    monkeypatch.setattr(main, "run_check", boom)
    plain2, rec2 = make_key(2)
    assert check(plain2).status_code == 504
    assert usage_rows() == [(rec.id, "/v1/check", 1)]


def test_batch_logs_the_net_plots_charged_after_refunds(monkeypatch):
    real, n = main.run_check, {"i": 0}

    async def second_fails(req):
        n["i"] += 1
        if n["i"] == 2:
            raise ApiError(504, "timeout", "slow")
        return await real(req)

    monkeypatch.setattr(main, "run_check", second_fails)
    plain, rec = make_key(10)
    r = client.post("/v1/check-batch", json={"csv": CSV3, "baseline": "none", "recent_activity": False}, headers=hdr(plain))
    assert r.status_code == 200
    assert usage_rows() == [(rec.id, "/v1/check-batch", 2)]


def test_report_logs_per_plot_and_a_cached_report_is_logged_again():
    plain, rec = make_key(10)
    body = {"csv": CSV3, "baseline": "none", "recent_activity": False}
    assert client.post("/v1/report", json=body, headers=hdr(plain)).status_code == 200
    assert client.post("/v1/report", json=body, headers=hdr(plain)).status_code == 200  # served from the short cache, charged again
    assert usage_rows() == [(rec.id, "/v1/report", 3), (rec.id, "/v1/report", 3)]


def test_a_usage_log_fault_never_fails_the_paid_answer(monkeypatch, caplog):
    plain, rec = make_key(2)

    def broken(*a, **k):
        raise RuntimeError("postgresql://u:s3cr3t@h/db is down")

    monkeypatch.setattr(keys.store(), "record_usage", broken)
    assert check(plain).status_code == 200
    assert "s3cr3t" not in caplog.text


def test_cli_usage_shows_totals_and_recent_calls_and_never_a_key(capsys):
    plain, rec = make_key(10, "acme")
    check(plain)
    client.post("/v1/check-batch", json={"csv": CSV3, "baseline": "none", "recent_activity": False}, headers=hdr(plain))
    out = run_cli(capsys, "usage")
    assert plain not in out and plain[:8] in out and "/v1/check-batch" in out and "/v1/check" in out
    row = next(line for line in out.splitlines() if line.strip().startswith(str(rec.id)) and "last used" not in line)
    assert row.split()[2:4] == ["2", "4"]  # 2 calls, 4 plots
    assert keys.hash_key(plain) not in out
    one = run_cli(capsys, "usage", plain[:8], "--last", "1")
    assert "/v1/check-batch" in one.split("newest first:")[1] and "/v1/check\n" not in one.split("newest first:")[1]
    other, _ = make_key(1, "idle")
    assert "(no usage recorded)" in run_cli(capsys, "usage", str(_.id))
