"""ANON_DAILY_PLOTS_PER_IP: the daily plot allowance of an anonymous client on a public server."""
import calendar
import threading

import numpy as np
import pytest
from fastapi.testclient import TestClient
from rasterio.transform import from_origin
from starlette.requests import Request

from deforestation_engine import config, hansen, limits, report
from deforestation_engine.main import create_app
from deforestation_engine.metering import NullMeter

SQUARE = {"type": "Polygon", "coordinates": [[[7.0, 6.0], [7.01, 6.0], [7.01, 6.01], [7.0, 6.01], [7.0, 6.0]]]}
OPTS = {"recent_activity": False, "baseline": "none"}
CSV3 = "id,lat,lon,radius_m\na,-10.195,-62.795,150\nb,4.2,9.5,200\nc,-1.5,113.2,100\n"
CSV2 = "id,lat,lon,radius_m\na,-10.195,-62.795,150\nb,4.2,9.5,200\n"
DAY = 86400


def fake_read(tid, bbox):
    tc = np.full((40, 40), 90, dtype=np.uint8)
    loss = np.zeros((40, 40), dtype=np.uint8)
    loss[:, :20] = 22
    return loss, tc, from_origin(bbox[0], bbox[3], hansen.PIXEL_DEG, hansen.PIXEL_DEG)


def at(y, mo, d, h=0, mi=0, s=0):
    return float(calendar.timegm((y, mo, d, h, mi, s)))


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def public(monkeypatch):
    monkeypatch.setenv("PUBLIC_MODE", "true")
    for name in ("ANON_DAILY_PLOTS_PER_IP", "LARGER_DATASETS_URL", "MAX_BATCH_PLOTS", "TRUST_PROXY", "CLIENT_IP_HEADER", "TRUSTED_PROXY_HOPS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(hansen, "read_window", fake_read)
    report.cache_clear()
    limits.daily_plots.counts.clear()
    yield
    limits.daily_plots.counts.clear()
    report.cache_clear()


@pytest.fixture
def clock(monkeypatch):
    c = Clock(at(2026, 12, 19, 10))
    monkeypatch.setattr(limits.daily_plots, "clock", c)
    return c


def api():
    return TestClient(create_app(), raise_server_exceptions=False)


def check(c, **kw):
    return c.post("/v1/check", json={"geometry": SQUARE, **OPTS}, **kw)


# ---- the setting ----

def test_default_is_30_in_public_mode_and_off_otherwise(monkeypatch):
    monkeypatch.delenv("ANON_DAILY_PLOTS_PER_IP", raising=False)
    monkeypatch.delenv("PUBLIC_MODE", raising=False)
    assert config.anon_daily_plots_per_ip() == 0
    monkeypatch.setenv("PUBLIC_MODE", "true")
    assert config.anon_daily_plots_per_ip() == 30 == config.PUBLIC_ANON_DAILY_PLOTS_PER_IP


@pytest.mark.parametrize("raw,public,expected", [("5", True, 5), ("0", True, 0), ("7", False, 7), ("-3", True, 30), ("-3", False, 0), ("lots", True, 30), ("lots", False, 0), ("", True, 30)])
def test_env_value_parsing(monkeypatch, raw, public, expected):
    monkeypatch.setenv("PUBLIC_MODE", "true" if public else "false")
    monkeypatch.setenv("ANON_DAILY_PLOTS_PER_IP", raw)
    assert config.anon_daily_plots_per_ip() == expected


# ---- the counter ----

def test_a_request_of_n_plots_is_all_or_nothing():
    cap = limits.DailyPlotCap(limit=5, clock=Clock(at(2026, 12, 19, 10)))
    assert cap.check("a", 3) == 0
    assert cap.check("a", 3) > 0  # 3 + 3 > 5: refused whole, nothing half counted
    assert cap.check("a", 2) == 0  # the refusal took nothing: 3 + 2 fits
    assert cap.check("a", 1) > 0
    assert cap.check("b", 5) == 0 and cap.check("b", 1) > 0  # another client has its own allowance


def test_limit_zero_is_off():
    cap = limits.DailyPlotCap(limit=0, clock=Clock(1.0))
    assert all(cap.check("a", 100) == 0 for _ in range(50))
    assert not cap.counts


def test_retry_after_is_the_seconds_until_00_utc_and_the_count_resets_there():
    clock = Clock(at(2026, 12, 19, 23, 0, 0))
    cap = limits.DailyPlotCap(limit=2, clock=clock)
    assert cap.check("a", 2) == 0
    assert cap.check("a") == 3600
    clock.now = at(2026, 12, 19, 23, 59, 59)
    assert cap.check("a") == 1
    clock.now = at(2026, 12, 19, 23, 59, 59.5)
    assert cap.check("a") == 1  # never 0, which would read as "allowed"
    clock.now = at(2026, 12, 20, 0, 0, 0)  # the new UTC day
    assert cap.check("a", 2) == 0 and cap.check("a") == DAY


def test_memory_is_bounded_and_the_oldest_client_is_dropped_first():
    cap = limits.DailyPlotCap(limit=3, clock=Clock(at(2026, 12, 19, 10)), max_clients=3)
    for who in ("a", "b", "c"):
        assert cap.check(who, 3) == 0
    assert cap.check("d", 1) == 0  # a fourth client: the oldest ("a") is dropped
    assert len(cap.counts) == 3 and "a" not in cap.counts
    assert cap.check("a", 3) == 0  # "a" starts a fresh day, the documented price of the bound
    for n in range(1000):
        cap.check(f"x{n}")
    assert len(cap.counts) <= 3


def test_yesterdays_counts_are_dropped_before_todays():
    clock = Clock(at(2026, 12, 19, 10))
    cap = limits.DailyPlotCap(limit=3, clock=clock, max_clients=3)
    for who in ("old1", "old2"):
        cap.check(who)
    clock.now = at(2026, 12, 20, 1)
    cap.check("today")
    cap.check("fresh")
    assert set(cap.counts) == {"today", "fresh"}


def test_the_real_default_bound_is_ten_thousand_clients():
    assert limits.DAILY_TRACKED_CLIENTS == 10000


def test_counter_is_safe_under_threads():
    cap = limits.DailyPlotCap(limit=100, clock=Clock(at(2026, 12, 19, 10)))
    allowed = []

    def worker():
        for _ in range(50):
            if cap.check("shared") == 0:
                allowed.append(1)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(allowed) == 100


# ---- the endpoints ----

def test_single_checks_spend_one_plot_each_then_429_daily_limit(public, clock, monkeypatch):
    monkeypatch.setenv("ANON_DAILY_PLOTS_PER_IP", "3")
    c = api()
    assert [check(c).status_code for _ in range(3)] == [200, 200, 200]
    r = check(c)
    assert r.status_code == 429 and r.json()["error"]["code"] == "daily_limit"
    assert r.headers["retry-after"] == str(DAY - 10 * 3600)  # from 10:00 to 00:00 UTC
    assert "resets at 00:00 UTC" in r.json()["detail"] and "Docker" in r.json()["detail"] and "3 plots a day" in r.json()["detail"]


def test_the_message_names_the_larger_datasets_link_only_when_it_is_set(public, clock, monkeypatch):
    monkeypatch.setenv("ANON_DAILY_PLOTS_PER_IP", "1")
    c = api()
    check(c)
    assert "http" not in check(c).json()["detail"]
    monkeypatch.setenv("LARGER_DATASETS_URL", "https://larger.example/")
    r = check(c)
    assert r.status_code == 429 and "https://larger.example/" in r.json()["detail"]
    monkeypatch.setenv("LARGER_DATASETS_URL", "javascript:alert(1)")
    assert "javascript" not in check(c).json()["detail"]


def test_a_batch_of_three_counts_three(public, clock, monkeypatch):
    monkeypatch.setenv("ANON_DAILY_PLOTS_PER_IP", "4")
    c = api()
    assert c.post("/v1/check-batch", json={"csv": CSV3, **OPTS}).status_code == 200
    assert check(c).status_code == 200  # 3 + 1 = 4
    r = check(c)
    assert r.status_code == 429 and r.json()["error"]["code"] == "daily_limit"


def test_a_batch_that_does_not_fit_the_rest_of_the_day_is_refused_whole(public, clock, monkeypatch):
    monkeypatch.setenv("ANON_DAILY_PLOTS_PER_IP", "4")
    c = api()
    assert c.post("/v1/check-batch", json={"csv": CSV3, **OPTS}).status_code == 200  # 3 used, 1 left
    r = c.post("/v1/check-batch", json={"csv": CSV2, **OPTS})
    assert r.status_code == 429 and r.json()["error"]["code"] == "daily_limit"
    assert check(c).status_code == 200  # the refused batch took nothing: the one plot left is still there


def test_reports_count_too_and_a_cached_report_costs_nothing(public, clock, monkeypatch):
    monkeypatch.setenv("ANON_DAILY_PLOTS_PER_IP", "4")
    c = api()
    assert c.post("/v1/report", json={"geometry": SQUARE, **OPTS}).status_code == 200  # 1
    assert c.post("/v1/report", json={"csv": CSV3, **OPTS}).status_code == 200  # 1 + 3 = 4
    assert c.post("/v1/report", json={"csv": CSV3, **OPTS}).status_code == 200  # the same report again: served from the cache, no compute
    r = c.post("/v1/report", json={"geometry": SQUARE, "recent_activity": False, "baseline": "none", "min_canopy": 40})  # different request: computes
    assert r.status_code == 429 and r.json()["error"]["code"] == "daily_limit"


def test_the_per_minute_limiter_still_runs_first(public, clock, monkeypatch):
    monkeypatch.setenv("ANON_DAILY_PLOTS_PER_IP", "100")
    monkeypatch.setattr(limits.limiter, "limit", 1)
    c = api()
    assert check(c).status_code == 200
    r = check(c)
    assert r.status_code == 429 and r.json()["error"]["code"] == "rate_limited"  # refused by the minute bucket, so the day did not count it
    assert limits.daily_plots.counts["testclient"][1] == 1


def test_an_invalid_request_does_not_spend_the_day(public, clock, monkeypatch):
    monkeypatch.setenv("ANON_DAILY_PLOTS_PER_IP", "1")
    c = api()
    assert c.post("/v1/check", json={}).status_code == 422
    assert check(c).status_code == 200


def test_unparseable_rows_of_a_batch_are_not_counted(public, clock, monkeypatch):
    monkeypatch.setenv("ANON_DAILY_PLOTS_PER_IP", "2")
    c = api()
    rows = "id,lat,lon,radius_m\na,-10.195,-62.795,150\nbad,x,9.5,200\n"
    assert c.post("/v1/check-batch", json={"csv": rows, **OPTS}).status_code == 200
    assert limits.daily_plots.counts["testclient"][1] == 1


def test_the_day_rolls_over_at_00_utc(public, clock, monkeypatch):
    monkeypatch.setenv("ANON_DAILY_PLOTS_PER_IP", "1")
    clock.now = at(2026, 12, 19, 23, 59, 0)
    c = api()
    assert check(c).status_code == 200
    r = check(c)
    assert r.status_code == 429 and r.headers["retry-after"] == "60"
    clock.now = at(2026, 12, 20, 0, 0, 1)
    assert check(c).status_code == 200


def test_local_mode_has_no_daily_cap_by_default(monkeypatch):
    monkeypatch.delenv("PUBLIC_MODE", raising=False)
    monkeypatch.delenv("ANON_DAILY_PLOTS_PER_IP", raising=False)
    monkeypatch.setattr(hansen, "read_window", fake_read)
    limits.daily_plots.counts.clear()
    c = api()
    assert all(check(c).status_code == 200 for _ in range(35))
    assert not limits.daily_plots.counts


def test_zero_switches_it_off_in_public_mode(public, monkeypatch):
    monkeypatch.setenv("ANON_DAILY_PLOTS_PER_IP", "0")
    c = api()
    assert all(check(c).status_code == 200 for _ in range(35))


def test_other_endpoints_are_not_plot_checks_and_spend_nothing(public, clock, monkeypatch):
    monkeypatch.setenv("ANON_DAILY_PLOTS_PER_IP", "1")
    c = api()
    assert c.get("/v1/overlays").status_code in (200, 403)
    assert c.get("/health").status_code == 200
    assert not limits.daily_plots.counts


def test_a_metered_caller_never_spends_the_anonymous_allowance(public, clock, monkeypatch):
    monkeypatch.setenv("ANON_DAILY_PLOTS_PER_IP", "1")
    from test_meter_contract import RecordingMeter

    events = []
    c = TestClient(create_app(RecordingMeter(events)), raise_server_exceptions=False)
    for _ in range(3):
        assert check(c, headers={"X-Acct": "acct-1"}).status_code == 200
    assert c.post("/v1/check-batch", json={"csv": CSV3, **OPTS}, headers={"X-Acct": "acct-1"}).status_code == 200
    assert not limits.daily_plots.counts


# ---- who the client is: the same rules as the per-minute limiter ----

def test_forged_forwarding_headers_do_not_buy_a_fresh_allowance_without_trust_proxy(public, clock, monkeypatch):
    monkeypatch.setenv("ANON_DAILY_PLOTS_PER_IP", "2")
    c = api()
    codes = [check(c, headers={"X-Forwarded-For": f"203.0.113.{n}", "CF-Connecting-IP": f"198.51.100.{n}"}).status_code for n in range(1, 5)]
    assert codes == [200, 200, 429, 429]


def test_behind_a_trusted_proxy_the_forged_left_side_is_ignored_and_clients_are_told_apart(public, clock, monkeypatch):
    monkeypatch.setenv("ANON_DAILY_PLOTS_PER_IP", "2")
    monkeypatch.setenv("TRUST_PROXY", "1")
    c = api()
    one = lambda forged: check(c, headers={"X-Forwarded-For": f"{forged}, 192.0.2.10"}).status_code  # noqa: E731 - 192.0.2.10 is what our proxy saw
    assert [one(f"1.1.1.{n}") for n in range(1, 5)] == [200, 200, 429, 429]  # rotating the forged entry changes nothing
    other = check(c, headers={"X-Forwarded-For": "1.1.1.1, 192.0.2.77"})  # a different real client has its own allowance
    assert other.status_code == 200


def test_the_named_platform_header_decides_when_the_operator_trusts_it(public, clock, monkeypatch):
    monkeypatch.setenv("ANON_DAILY_PLOTS_PER_IP", "1")
    monkeypatch.setenv("TRUST_PROXY", "1")
    monkeypatch.setenv("CLIENT_IP_HEADER", "CF-Connecting-IP")
    c = api()
    assert check(c, headers={"CF-Connecting-IP": "198.51.100.1"}).status_code == 200
    assert check(c, headers={"CF-Connecting-IP": "198.51.100.1"}).status_code == 429
    assert check(c, headers={"CF-Connecting-IP": "198.51.100.2"}).status_code == 200


def test_an_ipv6_client_rotating_inside_its_slash_64_shares_one_allowance(public, clock, monkeypatch):
    monkeypatch.setenv("ANON_DAILY_PLOTS_PER_IP", "2")
    monkeypatch.setenv("TRUST_PROXY", "1")
    monkeypatch.setenv("CLIENT_IP_HEADER", "CF-Connecting-IP")
    c = api()
    codes = [check(c, headers={"CF-Connecting-IP": f"2001:db8:9:9::{n:x}"}).status_code for n in range(1, 5)]
    assert codes == [200, 200, 429, 429]
    assert len(limits.daily_plots.counts) == 1


def test_spend_daily_plots_counts_under_client_ip_of_the_request(public, clock, monkeypatch):
    monkeypatch.setenv("ANON_DAILY_PLOTS_PER_IP", "5")
    from types import SimpleNamespace

    request = Request({"type": "http", "method": "POST", "path": "/", "headers": [], "client": ("198.51.100.9", 1), "query_string": b""})
    request.scope["app"] = SimpleNamespace(state=SimpleNamespace(meter=NullMeter()))
    limits.spend_daily_plots(request, 2)
    assert limits.daily_plots.counts[limits.client_ip(request)][1] == 2


# ---- what the page and the docs say ----

def test_web_config_exposes_the_numbers_and_the_link(public, monkeypatch):
    c = api()
    cfg = c.get("/v1/web-config").json()
    assert cfg["max_batch_plots"] == 3 and cfg["anon_daily_plots_per_ip"] == 30 and cfg["larger_datasets_url"] is None
    monkeypatch.setenv("LARGER_DATASETS_URL", "https://larger.example/path")
    assert c.get("/v1/web-config").json()["larger_datasets_url"] == "https://larger.example/path"


@pytest.mark.parametrize("bad", ["javascript:alert(1)", "data:text/html,x", "ftp://x.example/", "https://", "https://a b.example/", "https://x.example/<s>", "https://u:p@x.example/", "https://x.example/#f", "//x.example", "x.example"])
def test_larger_datasets_url_accepts_only_a_plain_http_or_https_address(monkeypatch, bad):
    monkeypatch.setenv("LARGER_DATASETS_URL", bad)
    assert config.larger_datasets_url() is None


def test_api_docs_and_llms_txt_state_the_daily_limit(public):
    c = api()
    assert "30 plots a day" in c.get("/llms.txt").text and "daily_limit" in c.get("/llms.txt").text
    docs = c.get("/api-docs").text
    assert "30 plots a day" in docs and "ANON_DAILY_PLOTS_PER_IP" in docs and "daily_limit" in docs
