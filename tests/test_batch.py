"""Batch checks: parsing, point to plot geometry, partial failure, summary, rate cost. Network is mocked (conftest blocks it)."""
import json

import pytest
from fastapi.testclient import TestClient
from shapely.geometry import shape

from deforestation_engine import batch, config, hansen, limits, main, report
from deforestation_engine.errors import ApiError
from deforestation_engine.main import app
from webpage import page_source
from test_api import SQUARE, fake_read

client = TestClient(app)
CSV3 = "id,lat,lon,radius_m\nbrazil,-10.195,-62.795,150\ncameroon,4.2,9.5,200\nindonesia,-1.5,113.2,100\n"


@pytest.fixture(autouse=True)
def mocked_hansen(monkeypatch):
    monkeypatch.setattr(hansen, "read_window", fake_read)
    monkeypatch.setattr(main, "BATCH_RETRY_S", 0)


def post(body, **kw):
    return client.post("/v1/check-batch", json={"recent_activity": False, "baseline": "none", **body}, **kw)


def test_point_to_polygon_is_metre_true():
    circle = shape(batch.point_to_polygon(0.0, 10.0, 100, "circle"))
    square = shape(batch.point_to_polygon(0.0, 10.0, 100, "square"))
    ha = lambda g: g.area * (111320.0 ** 2) / 10000  # at the equator one degree is 111.32 km both ways
    assert 3.05 < ha(circle) < 3.2  # pi * 100 m squared = 3.14 ha
    assert 3.95 < ha(square) < 4.05  # 200 m by 200 m
    high = shape(batch.point_to_polygon(60.0, 10.0, 100, "square"))
    minx, miny, maxx, maxy = high.bounds
    assert (maxx - minx) > 1.9 * (maxy - miny)  # at 60N a degree of longitude is half as long, so the box is wider in degrees


def test_csv_header_optional_and_per_row_errors():
    plots = batch.parse_csv("farm-a,1.0,2.0\nfarm-b,abc,2.0\n,3.0,4.0,50\nfarm-d,95,2.0\nfarm-e,1,2,0\nfarm-f,1")
    assert [p["id"] for p in plots] == ["farm-a", "farm-b", "plot-3", "farm-d", "farm-e", "farm-f"]
    assert plots[0]["input"] == {"lat": 1.0, "lon": 2.0, "radius_m": batch.DEFAULT_RADIUS_M, "shape": "circle"}
    assert plots[2]["input"]["radius_m"] == 50.0
    assert "not a number" in plots[1]["parse_error"] and "lat must be" in plots[3]["parse_error"]
    assert "radius_m must be" in plots[4]["parse_error"] and "expected id,lat,lon" in plots[5]["parse_error"]


def test_csv_with_named_header_reorders_columns():
    plots = batch.parse_csv("id,lon,lat\nx,2.0,1.0")
    assert plots[0]["input"]["lat"] == 1.0 and plots[0]["input"]["lon"] == 2.0


def test_csv_header_without_lat_lon_is_rejected():
    with pytest.raises(ApiError) as e:
        batch.parse_csv("id,x,y\na,1,2")
    assert e.value.status_code == 422


def test_three_plots_on_three_continents_with_summary():
    r = post({"csv": CSV3})
    assert r.status_code == 200
    j = r.json()
    assert [p["id"] for p in j["plots"]] == ["brazil", "cameroon", "indonesia"]
    assert all(p["ok"] and p["result"]["loss_ha_between"] > 0 for p in j["plots"])
    assert all("method" not in p["result"] for p in j["plots"]) and "tree cover loss" in j["method"]["measures"]
    s = j["summary"]
    assert s["plots_checked"] == 3 and s["plots_failed"] == 0 and s["plots_with_loss"] == 3
    assert s["total_loss_ha"] == pytest.approx(sum(p["result"]["loss_ha_between"] for p in j["plots"]), abs=0.002)
    assert "not a legal finding" in j["summary_text"]
    assert j["plots"][0]["geometry"]["type"] == "Polygon" and j["plots"][0]["input"]["radius_m"] == 150.0


def test_one_bad_plot_does_not_sink_the_batch(monkeypatch):
    def flaky(tid, bbox):
        if bbox[0] > 100:  # the Indonesian plot
            raise RuntimeError("tile read blew up")
        return fake_read(tid, bbox)

    monkeypatch.setattr(hansen, "read_window", flaky)
    csv_ = CSV3 + "bad-row,notalat,1\n"
    j = post({"csv": csv_}).json()
    ok = {p["id"]: p["ok"] for p in j["plots"]}
    assert ok == {"brazil": True, "cameroon": True, "indonesia": False, "bad-row": False}
    err = {p["id"]: p["error"] for p in j["plots"] if not p["ok"]}
    assert err["bad-row"]["code"] == "invalid_geometry"
    assert err["indonesia"]["code"] == "http_error" and "RuntimeError" in err["indonesia"]["message"] and "tile read blew up" not in err["indonesia"]["message"]
    assert j["summary"]["plots_checked"] == 2 and j["summary"]["plots_failed"] == 2 and j["summary"]["plots_submitted"] == 4


def test_feature_collection_polygon_point_and_garbage():
    fc = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "id": "poly", "properties": {}, "geometry": SQUARE},
        {"type": "Feature", "properties": {"name": "pt", "radius_m": 80}, "geometry": {"type": "Point", "coordinates": [7.0, 6.0]}},
        {"type": "Feature", "properties": {}, "geometry": {"type": "LineString", "coordinates": [[0, 0], [1, 1]]}},
        {"type": "Feature", "properties": {}, "geometry": {"type": "Polygon", "coordinates": [[[0, 0], [5, 0], [5, 5], [0, 5], [0, 0]]]}},
        "not a feature",
    ]}
    j = post({"geojson": fc}).json()
    rows = {p["id"]: p for p in j["plots"]}
    assert rows["poly"]["ok"] and rows["pt"]["ok"] and rows["pt"]["input"]["radius_m"] == 80.0
    assert rows["plot-3"]["error"]["code"] == "invalid_geometry"  # a LineString is not a plot
    assert rows["plot-4"]["error"]["code"] == "area_too_large"  # the single-check validation applies per plot
    assert rows["plot-5"]["error"]["code"] == "invalid_geometry"
    assert j["summary"]["plots_checked"] == 2 and j["summary"]["plots_failed"] == 3


def test_duplicate_ids_are_made_unique():
    j = post({"csv": "a,6.0,7.0\na,6.1,7.1\na,6.2,7.2"}).json()
    assert [p["id"] for p in j["plots"]] == ["a", "a-2", "a-3"]


def test_request_level_errors():
    assert post({}).status_code == 422
    assert post({"csv": "a,1,2", "geojson": {"type": "FeatureCollection", "features": []}}).status_code == 422
    assert post({"geojson": {"type": "Feature"}}).status_code == 422
    assert post({"geojson": {"type": "FeatureCollection", "features": []}}).status_code == 422
    assert post({"csv": ""}).status_code == 422
    r = post({"csv": "a,1,2", "from_year": 2025, "to_year": 2020})
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_years"


def test_cap_on_plot_count(monkeypatch):
    rows = "\n".join(f"p{i},6.0,7.0" for i in range(batch.MAX_PLOTS + 1))
    r = post({"csv": rows})
    assert r.status_code == 422 and r.json()["error"]["code"] == "too_many_plots" and str(batch.MAX_PLOTS) in r.json()["detail"]
    ok = post({"csv": "\n".join(f"p{i},6.0,7.0" for i in range(batch.MAX_PLOTS))})
    assert ok.status_code == 200 and ok.json()["summary"]["plots_checked"] == batch.MAX_PLOTS


def test_batch_costs_one_hit_per_plot_not_one_per_five():
    limits.limiter.limit = 6
    three = "a,6.0,7.0\nb,6.1,7.1\nc,6.2,7.2"
    assert post({"csv": three}).status_code == 200  # 3 hits
    assert len(limits.limiter.hits["testclient"]) == 3
    assert post({"csv": three}).status_code == 200  # the 6th hit
    r = post({"csv": "a,6.0,7.0"})
    assert r.status_code == 429 and "Retry-After" in r.headers
    limits.limiter.hits.clear()
    limits.limiter.limit = 5
    assert post({"csv": three}).status_code == 200  # 3 of 5
    assert post({"csv": three}).status_code == 429  # needs 3, two left: refused whole
    assert len(limits.limiter.hits["testclient"]) == 4  # a refused batch keeps its one base hit and takes no half-counted plots
    assert post({"csv": "a,6.0,7.0"}).status_code == 200


def _hits():
    return len(limits.limiter.hits["testclient"])


def test_refused_batch_keeps_its_base_hit_so_repeated_refusals_throttle_the_caller(monkeypatch):
    limits.limiter.limit = 5
    three = "a,6.0,7.0\nb,6.1,7.1\nc,6.2,7.2"
    assert post({"csv": three}).status_code == 200 and _hits() == 3
    parsed = []
    real = main.parse_batch
    monkeypatch.setattr(main, "parse_batch", lambda r: parsed.append(1) or real(r))
    codes = [post({"csv": three}).status_code for _ in range(5)]
    assert codes == [429] * 5 and _hits() == 5  # the first refusals each cost a hit; then the window is full and nothing more is taken
    assert parsed == []  # refused up front from the row count: the expensive parse never ran
    assert dict(limits._inflight) == {}


def test_oversized_batches_are_refused_before_parsing_and_still_throttle(monkeypatch):
    limits.limiter.limit = 3
    parsed = []
    real = main.parse_batch
    monkeypatch.setattr(main, "parse_batch", lambda r: parsed.append(1) or real(r))
    rows = "\n".join(f"p{i},6.0,7.0" for i in range(batch.MAX_PLOTS + 1))
    fc = {"type": "FeatureCollection", "features": [{"type": "Feature", "geometry": None}] * (batch.MAX_PLOTS + 1)}
    codes = [post({"csv": rows}).status_code, post({"geojson": fc}).status_code, post({"csv": rows}).status_code, post({"csv": rows}).status_code]
    assert codes == [422, 422, 422, 429] and parsed == [] and _hits() == 3  # each costs its base hit; the fourth is throttled
    assert limits.batch_cost(10**6) <= limits.limiter.effective_limit()


def test_a_header_row_is_not_charged_as_a_plot():
    limits.limiter.limit = 10
    assert post({"csv": "id,lat,lon\na,6.0,7.0\nb,6.1,7.1"}).status_code == 200 and _hits() == 2


def test_invalid_batch_costs_the_one_base_hit_like_an_invalid_single_request():
    limits.limiter.limit = 50
    too_many = "\n".join(f"p{i},6.0,7.0" for i in range(batch.MAX_PLOTS + 1))
    assert post({"csv": too_many}).status_code == 422 and _hits() == 1
    assert client.post("/v1/check", json={"geometry": {"type": "Point", "coordinates": [0, 0]}}).status_code == 422 and _hits() == 2
    limits.limiter.limit = 2  # window full: an invalid batch is refused with 429 and still costs nothing
    assert post({"csv": too_many}).status_code == 429 and _hits() == 2


def test_refused_batch_report_keeps_only_its_base_hit_and_a_cached_report_costs_one_hit():
    report.cache_clear()
    limits.limiter.limit = 5
    three = "a,6.0,7.0\nb,6.1,7.1\nc,6.2,7.2"
    body = {"csv": three, "recent_activity": False, "baseline": "none"}
    assert client.post("/v1/report", json=body).status_code == 200 and _hits() == 3
    assert client.post("/v1/report", json=body).status_code == 200 and _hits() == 4  # cache hit: no analysis ran, one base hit
    other = {**body, "csv": three + "\nd,6.3,7.3"}
    assert client.post("/v1/report", json=other).status_code == 429 and _hits() == 5  # needs 4 hits, 1 left: refused whole, keeps the base hit


def test_batch_cost_is_capped_at_the_whole_limit():
    limits.limiter.limit = 4
    fifteen = "\n".join(f"p{i},6.0,7.0" for i in range(15))
    assert limits.batch_cost(15) == 4
    assert post({"csv": fifteen}).status_code == 200  # a big batch is allowed once, then the window is full
    assert post({"csv": "a,6.0,7.0"}).status_code == 429


def test_busy_server_is_retried_then_reported(monkeypatch):
    calls = {"n": 0}
    real = main.run_check

    async def busy_twice(req):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise ApiError(503, "server_busy", "server is busy, retry shortly")
        return await real(req)

    monkeypatch.setattr(main, "run_check", busy_twice)
    j = post({"csv": "a,6.0,7.0"}).json()
    assert j["plots"][0]["ok"] and calls["n"] == 3

    async def always_busy(req):
        raise ApiError(503, "server_busy", "server is busy, retry shortly")

    monkeypatch.setattr(main, "run_check", always_busy)
    j = post({"csv": "a,6.0,7.0"}).json()
    assert j["plots"][0]["error"]["code"] == "server_busy" and j["summary"]["plots_failed"] == 1


def test_plots_not_started_before_the_deadline_are_reported_not_dropped(monkeypatch):
    monkeypatch.setattr(main, "BATCH_TIMEOUT_S", -1)
    j = post({"csv": CSV3}).json()
    assert [p["error"]["code"] for p in j["plots"]] == ["timeout"] * 3 and j["summary"]["plots_checked"] == 0


def test_summary_counts_disagreement_and_unknown_separately():
    def item(loss, disagree):
        return {"ok": True, "result": {"loss_ha_between": loss, "area_ha": 10.0, "datasets_disagree": disagree}}

    s = batch.summarize([item(1.5, True), item(0, False), item(2.0, None), {"ok": False, "error": {}}])
    assert s["plots_checked"] == 3 and s["plots_failed"] == 1
    assert s["plots_with_loss"] == 2 and s["plots_datasets_disagree"] == 1 and s["plots_datasets_comparison_unavailable"] == 1
    assert s["total_loss_ha"] == 3.5 and s["total_area_ha"] == 30.0


def test_openapi_and_llms_document_the_batch_endpoint():
    spec = client.get("/openapi.json").json()
    op = spec["paths"]["/v1/check-batch"]["post"]
    assert "not legal deforestation" in op["description"] and str(batch.MAX_PLOTS) in op["summary"]
    assert {"200", "422", "429"} <= set(op["responses"])
    t = client.get("/llms.txt").text
    assert "/v1/check-batch" in t and "check_many" in t and "total_loss_ha" in t


def test_web_page_has_the_upload_box_and_helpers():
    t = page_source()
    for needle in ("batch.js", 'id="file"', "/v1/check-batch", "Download results (CSV)"):
        assert needle in t, needle
    assert client.get("/batch.js").status_code == 200


# ---- how long a batch may keep starting plots ----

def test_batch_deadline_is_unchanged_locally_and_capped_by_plot_count_in_public_mode(monkeypatch):
    monkeypatch.delenv("PUBLIC_MODE", raising=False)
    monkeypatch.setattr(main, "BATCH_TIMEOUT_S", 600.0)
    assert main.batch_timeout_s(50) == main.batch_timeout_s(1) == 600.0  # local mode: the operator's value, as before
    monkeypatch.setenv("PUBLIC_MODE", "true")
    one, ten = main.batch_timeout_s(1), main.batch_timeout_s(10)
    assert one == config.PUBLIC_BATCH_BASE_S + config.PUBLIC_BATCH_PER_PLOT_S < ten == config.PUBLIC_BATCH_BASE_S + 10 * config.PUBLIC_BATCH_PER_PLOT_S
    assert ten <= 150 < 600  # far below the local default
    monkeypatch.setattr(main, "BATCH_TIMEOUT_S", 20.0)
    assert main.batch_timeout_s(10) == 20.0  # an operator may only tighten it, never widen it past the public cap


def test_run_batch_uses_the_capped_deadline_in_public_mode(monkeypatch):
    monkeypatch.setenv("PUBLIC_MODE", "true")
    seen = []
    monkeypatch.setattr(main, "batch_timeout_s", lambda n: seen.append(n) or -1)  # already past: plots are reported, not run
    r = post({"csv": "a,6.0,7.0\nb,6.1,7.1"})
    assert seen == [2] and [p["error"]["code"] for p in r.json()["plots"]] == ["timeout", "timeout"]
