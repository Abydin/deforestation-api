"""Reports: the JSON document, the printable HTML page, escaping, the cache. Network is mocked."""
import asyncio
import re

import pytest
from fastapi.testclient import TestClient

from deforestation_engine import batch, hansen, limits, main, recent, report
from deforestation_engine.main import app
from webpage import page_source
from test_api import SQUARE, fake_read

client = TestClient(app)

ALERTS = {
    "requested": True, "available": True, "as_of": "2026-12-12", "alert_source": "gfw_integrated_alerts", "alert_freshest_date": "2026-12-10",
    "alerts": {
        "available": True, "source": "gfw_integrated_alerts", "source_label": "GFW integrated deforestation alerts", "dataset_version": "v20261212",
        "dataset_content_date": "2026-12-12", "window_start": "2026-11-12", "window_end": "2026-12-12", "days": 30, "alert_ha_in_window": 0.42,
        "alert_ha_high_confidence_in_window": 0.3, "alert_ha_any_date": 1.0, "freshest_alert_date": "2026-12-10", "area_freshest_alert_date": "2026-12-11",
    },
    "dist_alert": {"available": False, "queried": False, "reason": "not queried"},
    "fires": {"available": True, "source": "VIIRS_NOAA21_NRT", "window_start": "2026-12-05", "window_end": "2026-12-12", "days": 7, "count": 2, "latest_detection_date": "2026-12-11"},
    "note": "Near real time signals.",
}


@pytest.fixture(autouse=True)
def mocked(monkeypatch):
    monkeypatch.setattr(hansen, "read_window", fake_read)
    monkeypatch.setattr(main, "BATCH_RETRY_S", 0)
    monkeypatch.setattr(recent, "build", lambda *a, **k: ALERTS)
    report.cache_clear()
    yield
    report.cache_clear()


def post(body):
    return client.post("/v1/report", json={"baseline": "none", **body})


def test_json_report_has_every_required_section():
    r = post({"geometry": SQUARE, "from_year": 2020, "to_year": 2025})
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/json")
    j = r.json()
    assert j["report_version"] == report.REPORT_VERSION and j["kind"] == "check"
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", j["generated_at"])
    p = j["plots"][0]
    assert p["geometry"] == SQUARE and p["geometry_facts"]["type"] == "Polygon" and p["geometry_facts"]["vertices"] == 5
    assert p["result"]["from_year"] == 2020 and p["result"]["loss_ha_between"] > 0 and p["flags"]["loss_detected"] is True
    assert p["result"]["recent_activity"]["alert_source"] == "gfw_integrated_alerts"
    assert j["request"]["from_year"] == 2020 and j["request"]["min_canopy"] == 30
    used = {d["id"]: d for d in j["data_used"]}
    assert set(used) == {"hansen_gfc", "gfw_integrated_alerts", "firms"}
    assert "v20261212" in used["gfw_integrated_alerts"]["version"] and used["firms"]["version"] == "VIIRS_NOAA21_NRT"
    assert used["hansen_gfc"]["licence"] == "CC BY 4.0" and "Hansen/UMD" in used["hansen_gfc"]["attribution"]
    assert "not sufficient on its own for EU Deforestation Regulation" in j["eudr_note"]
    assert any("not legal deforestation" in c for c in j["caveats"]) and "tree cover loss" in j["method"]["measures"]
    assert "method" not in p["result"]


def test_json_report_top_level_shape_is_stable():
    """report_version 1.0 promises these keys. Adding keys is fine; removing or renaming one needs a new version."""
    j = post({"geometry": SQUARE}).json()
    assert {"report_version", "kind", "generated_at", "analysis_computed_at", "generator", "request", "summary", "summary_text", "plots",
            "data_used", "method", "disagreement_rule", "caveats", "eudr_note"} <= set(j)
    assert {"id", "ok", "geometry", "geometry_facts", "result", "flags"} <= set(j["plots"][0])


def disagreeing_report():
    res = asyncio.run(main.run_check(main.CheckRequest(geometry=SQUARE, baseline="none", recent_activity=False)))
    method = res.pop("method")
    res["datasets_disagree"] = True
    res["disagreement_note"] = "Hansen forest 2020 is 20.0 ha and WorldCover 2020 tree cover is 8.0 ha."
    res["worldcover2020"] = {"available": True, "worldcover_forest_ha_2020": 8.0, "hansen_forest_ha_2020": 20.0, "both_forest_ha_2020": 7.0,
                             "loss_ha_after_2020_in_worldcover_forest": 0.5, "loss_ha_after_2020_outside_worldcover_forest": 1.0}
    res["recent_activity"] = ALERTS
    plot = {"id": "plot", "ok": True, "geometry": SQUARE, "input": None, "result": res}
    return report.build("check", {"from_year": 2020, "to_year": 2025, "min_canopy": 30, "baseline": "worldcover2020", "recent_activity": True}, [plot], method)


def test_html_report_contains_every_required_part():
    h = report.render_html(disagreeing_report())
    for needle in (
        "Not sufficient alone for EUDR", "Plot: plot", "Polygon, 5 vertices", "Bounding box", "2020 to 2025",
        "Datasets disagree", "Hansen forest 2020 is 20.0 ha",  # the disagreement warning
        "GFW integrated deforestation alerts", "2026-12-10", "2026-12-11",  # source and freshest dates
        "v20261212", "VIIRS_NOAA21_NRT", "CC BY 4.0",  # data versions and licences
        "Method", "Caveats", "not legal deforestation", "generated 20", "@media print",
    ):
        assert needle in h, needle
    assert "deforestation-free, compliant or safe" in h  # said as a refusal, in the caveats


def test_html_report_is_self_contained():
    h = report.render_html(disagreeing_report())
    assert "<script" not in h and "<link" not in h and "<img" not in h and "<iframe" not in h
    assert not re.search(r"""\s(src|href|action)\s*=""", h), "no attribute may load or navigate anywhere"
    assert "default-src 'none'" in h


def test_html_report_escapes_user_supplied_plot_ids():
    evil = '<script>alert(1)</script>"><img src=x onerror=alert(2)>'
    r = client.post("/v1/report", json={"csv": f'"{evil.replace(chr(34), chr(34) * 2)}",6.0,7.0\nok,6.1,7.1', "format": "html", "recent_activity": False, "baseline": "none"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert "<script" not in r.text and "<img" not in r.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in r.text
    assert "default-src 'none'" in r.headers["content-security-policy"] and r.headers["x-content-type-options"] == "nosniff"


def test_batch_report_has_summary_and_failed_plot_rows():
    body = {"csv": "good,6.0,7.0,200\nbad,nope,1", "format": "json", "recent_activity": False}
    j = post(body).json()
    assert j["kind"] == "batch" and j["summary"]["plots_checked"] == 1 and j["summary"]["plots_failed"] == 1
    assert [p["id"] for p in j["plots"]] == ["good", "bad"] and j["plots"][1]["error"]["code"] == "invalid_geometry"
    assert j["plots"][0]["input"]["radius_m"] == 200.0 and j["request"]["shape"] == "circle"
    h = post({**body, "format": "html"}).text
    assert "Combined result" in h and "This plot could not be checked" in h and "invalid_geometry" in h


def test_same_request_reuses_the_result_and_other_options_do_not(monkeypatch):
    calls = []
    real = main.run_check

    async def counting(req):
        calls.append(req.min_canopy)
        return await real(req)

    monkeypatch.setattr(main, "run_check", counting)
    a = post({"geometry": SQUARE, "format": "json"}).json()
    b = post({"geometry": SQUARE, "format": "html"})  # another format of the same analysis
    c = post({"geometry": SQUARE, "format": "json"}).json()
    assert calls == [30] and a["analysis_computed_at"] == c["analysis_computed_at"] and b.status_code == 200
    post({"geometry": SQUARE, "min_canopy": 50})
    assert calls == [30, 50]


def test_cache_entries_expire_and_are_copies():
    report.cache_put("k", {"a": [1]}, now=100.0)
    got = report.cache_get("k", now=100.0 + report.CACHE_TTL_S - 1)
    got["a"].append(2)
    assert report.cache_get("k", now=100.0 + 1) == {"a": [1]}  # mutating a returned value cannot corrupt the cache
    assert report.cache_get("k", now=100.0 + report.CACHE_TTL_S + 1) is None


def test_report_request_needs_exactly_one_input():
    assert post({}).status_code == 422
    assert post({"geometry": SQUARE, "csv": "a,6,7"}).status_code == 422
    assert post({"geometry": {"type": "Point", "coordinates": [7, 6]}}).json()["error"]["code"] == "invalid_geometry"
    assert post({"csv": "\n".join(f"p{i},6,7" for i in range(batch.MAX_PLOTS + 1))}).json()["error"]["code"] == "too_many_plots"


def test_batch_report_counts_against_the_rate_limit():
    limits.limiter.limit = 4
    three = "a,6.0,7.0\nb,6.1,7.1\nc,6.2,7.2"  # 3 hits, one per plot
    assert post({"csv": three, "recent_activity": False}).status_code == 200
    assert post({"csv": three + "\nd,6.3,7.3", "recent_activity": False}).status_code == 429  # needs 4, one left


def test_report_is_documented_in_openapi_llms_and_web_page():
    spec = client.get("/openapi.json").json()
    op = spec["paths"]["/v1/report"]["post"]
    assert "EUDR" in op["description"] and "computed by this server" in op["description"]
    t = client.get("/llms.txt").text
    assert "/v1/report" in t and "printable" in t
    page = page_source()
    assert "Download report" in page and "/v1/report" in page


# ---- the cache must never hand one caller another caller's report ----

SQUARE_B = {"type": "Polygon", "coordinates": [[[8.0, 5.0], [8.01, 5.0], [8.01, 5.01], [8.0, 5.01], [8.0, 5.0]]]}


def _key(**body):
    return main.report_cache_key(main.ReportRequest(**body))


def test_cache_key_changes_with_every_input_that_changes_the_report():
    base = _key(geometry=SQUARE)
    same = [_key(geometry=SQUARE, format="html"), _key(geometry=dict(SQUARE))]
    assert same == [base, base]  # only the output format is left out: it does not change the analysis
    different = [
        _key(geometry=SQUARE_B), _key(geometry=SQUARE, from_year=2019), _key(geometry=SQUARE, to_year=2024), _key(geometry=SQUARE, min_canopy=50),
        _key(geometry=SQUARE, baseline="none"), _key(geometry=SQUARE, jrc_baseline=False), _key(geometry=SQUARE, natural_forest_baseline=False),
        _key(geometry=SQUARE, forest_typology_baseline=False), _key(geometry=SQUARE, typology_years=[2020]), _key(geometry=SQUARE, recent_activity=False),
        _key(geometry=SQUARE, alert_days=7), _key(geometry=SQUARE, alert_source="wur_radd_alerts"), _key(geometry=SQUARE, dist_days=7), _key(geometry=SQUARE, fires_days=3),
        _key(csv="a,6,7"), _key(csv="a,6,7", shape="square"), _key(csv="a,6,7", default_radius_m=50), _key(csv="a,6,8"),
        _key(geojson={"type": "FeatureCollection", "features": []}),
    ]
    assert len({base, *different}) == len(different) + 1


def test_cache_key_changes_when_the_server_configuration_that_shapes_the_output_changes(monkeypatch):
    before = _key(geometry=SQUARE)
    monkeypatch.setenv("PUBLIC_MODE", "true")
    assert _key(geometry=SQUARE) != before  # a report computed under other layer switches is not reused


def test_two_callers_with_different_plots_each_get_their_own_report():
    ra = client.post("/v1/report", json={"geometry": SQUARE, "baseline": "none"}, headers={"X-Forwarded-For": "198.51.100.1"}).json()
    rb = client.post("/v1/report", json={"geometry": SQUARE_B, "baseline": "none", "min_canopy": 60}, headers={"X-Forwarded-For": "198.51.100.2"}).json()
    ra2 = client.post("/v1/report", json={"geometry": SQUARE, "baseline": "none"}).json()
    assert ra["plots"][0]["geometry"] == SQUARE and rb["plots"][0]["geometry"] == SQUARE_B and rb["request"]["min_canopy"] == 60
    assert ra2["plots"][0]["geometry"] == SQUARE and ra2["request"]["min_canopy"] == 30


def test_a_report_with_a_transient_failure_is_not_cached_for_the_next_caller(monkeypatch):
    real = main.run_check
    state = {"busy": True, "calls": 0}

    async def flaky(req):
        state["calls"] += 1
        if state["busy"]:
            raise main.ApiError(503, "server_busy", "server is busy, retry shortly")
        return await real(req)

    monkeypatch.setattr(main, "run_check", flaky)
    body = {"csv": "a,6.0,7.0", "recent_activity": False}
    first = post(body).json()
    assert first["summary"]["plots_failed"] == 1 and first["plots"][0]["error"]["code"] == "server_busy"
    state["busy"] = False
    second = post(body).json()  # the busy moment of the first caller must not be served to this one
    assert second["summary"]["plots_checked"] == 1
    calls = state["calls"]
    assert post(body).json()["analysis_computed_at"] == second["analysis_computed_at"] and state["calls"] == calls  # a clean report is cached


def test_a_report_with_only_a_permanent_plot_error_is_still_cached(monkeypatch):
    calls = []
    real = main.run_check

    async def counting(req):
        calls.append(1)
        return await real(req)

    monkeypatch.setattr(main, "run_check", counting)
    body = {"csv": "good,6.0,7.0\nbad,nope,1", "recent_activity": False}
    post(body)
    post(body)
    assert len(calls) == 1
