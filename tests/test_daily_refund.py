"""The daily allowance gives plots back only for work that never started: bad input (422) and a busy server. A timeout, an upstream
failure, an unexpected fault or a row whose analysis began and then failed keeps its plots spent, because a worker may still be running."""
import pytest
from fastapi.testclient import TestClient

from deforestation_engine import hansen, limits, main
from deforestation_engine.errors import ApiError
from deforestation_engine.main import create_app
from test_daily_cap import CSV3, OPTS, SQUARE, Clock, at, public  # noqa: F401 - public is a fixture


@pytest.fixture
def c(public, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ANON_DAILY_PLOTS_PER_IP", "10")
    monkeypatch.setattr(limits.daily_plots, "clock", Clock(at(2026, 12, 19, 10)))
    monkeypatch.setattr(main, "BATCH_RETRY_S", 0)
    return TestClient(create_app(), raise_server_exceptions=False)


def used():
    entry = limits.daily_plots.counts.get("testclient")
    return entry[1] if entry else 0


def check(c, **kw):
    return c.post("/v1/check", json={"geometry": SQUARE, **OPTS, **kw})


# ---- a single check ----

def test_a_successful_check_still_spends_one_plot(c):
    assert check(c).status_code == 200 and used() == 1


@pytest.mark.parametrize("kw", [{"from_year": 2025, "to_year": 2020}, {"baseline": "worldcover2020", "to_year": 2020}])
def test_a_422_for_the_years_gives_the_plot_back(c, kw):
    r = check(c, **kw)
    assert r.status_code == 422 and used() == 0


def test_a_422_for_the_geometry_gives_the_plot_back(c):
    big = {"type": "Polygon", "coordinates": [[[0, 0], [5, 0], [5, 5], [0, 5], [0, 0]]]}
    assert c.post("/v1/check", json={"geometry": big, **OPTS}).status_code == 422 and used() == 0
    assert c.post("/v1/check", json={"geometry": {"type": "Point", "coordinates": [7, 6]}, **OPTS}).status_code == 422 and used() == 0


@pytest.mark.parametrize("status,code", [(503, "server_busy"), (429, "too_many_concurrent")])
def test_a_server_with_no_free_slot_gives_the_plot_back(c, monkeypatch, status, code):
    async def fail(req):
        raise ApiError(status, code, "no")

    monkeypatch.setattr(main, "run_check", fail)
    assert check(c).status_code == status and used() == 0


@pytest.mark.parametrize("status,code", [(504, "timeout"), (502, "upstream_unavailable"), (500, "internal_error"), (503, "credentials_missing")])
def test_a_timeout_an_upstream_failure_or_a_fault_keeps_the_plot_spent(c, monkeypatch, status, code):
    async def fail(req):
        raise ApiError(status, code, "no")

    monkeypatch.setattr(main, "run_check", fail)
    assert check(c).status_code == status and used() == 1


def test_an_unexpected_exception_keeps_the_plot_spent(c, monkeypatch):
    monkeypatch.setattr(hansen, "read_window", lambda tid, bbox: (_ for _ in ()).throw(RuntimeError("boom")))
    assert check(c).status_code >= 500 and used() == 1


def test_a_refund_frees_room_for_good_plots(c, monkeypatch):
    monkeypatch.setenv("ANON_DAILY_PLOTS_PER_IP", "2")
    assert [check(c, from_year=2025, to_year=2020).status_code for _ in range(5)] == [422] * 5
    assert [check(c).status_code for _ in range(2)] == [200, 200]
    assert check(c).status_code == 429


def test_repeated_422s_cannot_be_used_to_dodge_the_cap_for_good_plots(c, monkeypatch):
    """A 422 is free of the daily allowance but not of the per-minute limiter: its hit is never given back, so a flood of refused
    requests is stopped there (429 rate_limited), and the good plots still count against the day when they are analysed."""
    monkeypatch.setenv("ANON_DAILY_PLOTS_PER_IP", "3")
    monkeypatch.setattr(limits.limiter, "limit", 4)
    codes = [check(c, from_year=2025, to_year=2020).status_code for _ in range(6)]
    assert codes == [422, 422, 422, 422, 429, 429]
    assert used() == 0


# ---- a batch ----

def test_a_successful_batch_spends_every_plot(c):
    assert c.post("/v1/check-batch", json={"csv": CSV3, **OPTS}).status_code == 200 and used() == 3


def test_a_batch_with_one_unparseable_row_of_three_costs_two(c):
    rows = "id,lat,lon,radius_m\na,-10.195,-62.795,150\nbad,x,9.5,200\nc,-1.5,113.2,100\n"
    r = c.post("/v1/check-batch", json={"csv": rows, **OPTS})
    assert r.status_code == 200 and sum(1 for p in r.json()["plots"] if p["ok"]) == 2 and used() == 2


def test_a_row_that_started_and_failed_stays_spent_but_a_row_refused_before_it_began_is_given_back(c, monkeypatch):
    good = hansen.read_window

    def flaky(tid, bbox):
        if bbox[1] < 4.2 < bbox[3]:
            raise RuntimeError("tile unreadable")
        return good(tid, bbox)

    monkeypatch.setattr(hansen, "read_window", flaky)
    r = c.post("/v1/check-batch", json={"csv": CSV3, **OPTS})
    assert r.status_code == 200 and [p["ok"] for p in r.json()["plots"]] == [True, False, True] and used() == 3  # the faulty row's worker ran
    out_of_coverage = "id,lat,lon,radius_m\na,-10.195,-62.795,150\nb,85.0,9.5,200\n"
    r = c.post("/v1/check-batch", json={"csv": out_of_coverage, **OPTS})
    assert r.status_code == 200 and not r.json()["plots"][1]["ok"] and used() == 4  # 2 spent, the refused row (never started) given back


def test_rows_that_never_got_a_slot_or_a_start_are_given_back_and_nothing_leaks_into_the_json(c, monkeypatch):
    async def busy(req):
        raise ApiError(503, "server_busy", "busy")

    monkeypatch.setattr(main, "run_check", busy)
    r = c.post("/v1/check-batch", json={"csv": CSV3, **OPTS})
    assert r.status_code == 200 and used() == 0
    assert all(set(p) <= {"index", "id", "ok", "geometry", "input", "error"} for p in r.json()["plots"])
    monkeypatch.undo()


def test_rows_not_started_before_the_batch_deadline_are_given_back(c, monkeypatch):
    monkeypatch.setattr(main, "batch_timeout_s", lambda n: -1.0)
    r = c.post("/v1/check-batch", json={"csv": CSV3, **OPTS})
    assert r.status_code == 200 and all(p["error"]["code"] == "timeout" for p in r.json()["plots"]) and used() == 0


@pytest.mark.parametrize("status,code", [(504, "timeout"), (502, "upstream_unavailable")])
def test_rows_that_started_and_hit_a_timeout_or_an_upstream_error_stay_spent(c, monkeypatch, status, code):
    async def fail(req):
        raise ApiError(status, code, "no")

    monkeypatch.setattr(main, "run_check", fail)
    r = c.post("/v1/check-batch", json={"csv": CSV3, **OPTS})
    assert r.status_code == 200 and used() == 3


def test_a_batch_refused_as_a_whole_for_busy_gives_everything_back_but_a_timeout_does_not(c, monkeypatch):
    async def fail(req, plots=None, not_started=None):
        raise ApiError(503, "server_busy", "busy")

    monkeypatch.setattr(main, "run_batch", fail)
    assert c.post("/v1/check-batch", json={"csv": CSV3, **OPTS}).status_code == 503 and used() == 0

    async def slow(req, plots=None, not_started=None):
        raise ApiError(504, "timeout", "slow")

    monkeypatch.setattr(main, "run_batch", slow)
    assert c.post("/v1/check-batch", json={"csv": CSV3, **OPTS}).status_code == 504 and used() == 3


def test_a_batch_422_for_the_years_costs_nothing_of_the_day(c):
    assert c.post("/v1/check-batch", json={"csv": CSV3, **OPTS, "from_year": 2025, "to_year": 2020}).status_code == 422 and used() == 0


# ---- a report ----

def test_a_report_of_one_plot_refused_gives_it_back_and_a_good_one_spends(c):
    assert c.post("/v1/report", json={"geometry": SQUARE, **OPTS, "from_year": 2025, "to_year": 2020}).status_code == 422 and used() == 0
    assert c.post("/v1/report", json={"geometry": SQUARE, **OPTS}).status_code == 200 and used() == 1


def test_a_batched_report_keeps_only_the_analysed_plots_and_a_cached_one_counts_nothing(c):
    rows = "id,lat,lon,radius_m\na,-10.195,-62.795,150\nb,85.0,9.5,200\nc,-1.5,113.2,100\n"
    assert c.post("/v1/report", json={"csv": rows, **OPTS}).status_code == 200 and used() == 2
    assert c.post("/v1/report", json={"csv": rows, **OPTS}).status_code == 200 and used() == 2


# ---- the counter: refunds are tied to the spend that made them ----

def test_spend_returns_a_token_of_key_day_and_plots():
    cap = limits.DailyPlotCap(limit=5, clock=Clock(at(2026, 12, 19, 10)))
    wait, token = cap.spend("a", 2)
    assert wait == 0 and token == ("a", int(at(2026, 12, 19) // 86400), 2)
    assert cap.spend("a", 4) == (cap.spend("a", 4)[0], None) and cap.spend("a", 4)[0] > 0  # a refused spend has no token


def test_refund_never_goes_below_zero_and_never_gives_back_more_than_the_spend_added():
    cap = limits.DailyPlotCap(limit=10, clock=Clock(at(2026, 12, 19, 10)))
    _, first = cap.spend("a", 2)
    cap.spend("a", 3)
    cap.spend("b", 3)
    cap.refund(first, 99)  # asks for 99, the spend added 2
    assert cap.counts["a"][1] == 3 and cap.counts["b"][1] == 3
    cap.refund(first, 1)
    cap.refund(first)
    assert cap.counts["a"][1] == 0  # clamped at zero, however many refunds arrive
    cap.refund(first)
    assert cap.counts["a"][1] == 0


def test_a_partial_refund_gives_back_only_what_is_asked():
    cap = limits.DailyPlotCap(limit=10, clock=Clock(at(2026, 12, 19, 10)))
    _, token = cap.spend("a", 3)
    cap.refund(token, 1)
    assert cap.counts["a"][1] == 2
    cap.refund(token, -5)
    assert cap.counts["a"][1] == 2


def test_spend_before_midnight_and_refund_after_midnight_is_a_no_op():
    clock = Clock(at(2026, 12, 19, 23, 59, 58))
    cap = limits.DailyPlotCap(limit=5, clock=clock)
    _, token = cap.spend("a", 4)
    clock.now = at(2026, 12, 20, 0, 0, 3)
    cap.refund(token)
    assert cap.counts["a"] == [int(at(2026, 12, 19) // 86400), 4]  # yesterday's entry is untouched
    _, today = cap.spend("a", 2)  # a fresh day
    cap.refund(token)  # the old token still cannot take back today's plots
    assert cap.counts["a"][1] == 2
    cap.refund(today)
    assert cap.counts["a"][1] == 0


def test_a_refund_for_an_evicted_client_is_a_no_op_and_does_not_recreate_it():
    cap = limits.DailyPlotCap(limit=5, clock=Clock(at(2026, 12, 19, 10)), max_clients=2)
    _, token = cap.spend("a", 1)
    for who in ("b", "c"):
        cap.spend(who)
    assert "a" not in cap.counts
    cap.refund(token)
    assert "a" not in cap.counts and len(cap.counts) == 2


def test_a_refund_with_no_token_does_nothing():
    cap = limits.DailyPlotCap(limit=5, clock=Clock(at(2026, 12, 19, 10)))
    cap.refund(None)
    limits.refund_daily_plots(None, 3)
    assert not cap.counts


def test_only_the_listed_codes_are_refundable(monkeypatch):
    cap = limits.DailyPlotCap(limit=3, clock=Clock(at(2026, 12, 19, 10)))
    monkeypatch.setattr(limits, "daily_plots", cap)
    assert limits.DAILY_REFUNDABLE_CODES == {
        "invalid_input", "invalid_geometry", "area_too_large", "out_of_coverage", "invalid_years", "invalid_baseline", "too_many_plots",
        "server_busy", "too_many_concurrent",
    }
    cap_token = limits.daily_plots.spend("k", 1)[1]
    limits.refund_daily_plots(cap_token, error=ApiError(504, "timeout", "x"))
    assert limits.daily_plots.counts["k"][1] == 1
    limits.refund_daily_plots(cap_token, error=RuntimeError("x"))
    assert limits.daily_plots.counts["k"][1] == 1
    limits.refund_daily_plots(cap_token, error=ApiError(422, "invalid_years", "x"))
    assert limits.daily_plots.counts["k"][1] == 0
