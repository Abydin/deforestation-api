"""POST /v1/imagery-dates: nearest less cloudy days of NASA HLS over a plot, from NASA CMR scene metadata. The network is mocked; the real call was checked by hand."""
import io
import json
import re
from datetime import date

import pytest
from fastapi.testclient import TestClient
from shapely.geometry import shape

from deforestation_engine import apidocs, cloudcover, discovery, errors, limits, nasa
from deforestation_engine.main import app

client = TestClient(app)
SQUARE = {"type": "Polygon", "coordinates": [[[-62.80, -10.20], [-62.79, -10.20], [-62.79, -10.19], [-62.80, -10.19], [-62.80, -10.20]]]}
TODAY = date(2026, 12, 15)


def granule(day, cloud, product="S30", tile="T20LNP"):
    return {"time_start": f"{day}T14:35:38.137Z", "cloud_cover": str(cloud), "title": f"HLS.{product}.{tile}.2025184T143538.v2.0"}


@pytest.fixture(autouse=True)
def fresh_cache():
    cloudcover._cache.clear()
    yield
    cloudcover._cache.clear()


@pytest.fixture
def cmr(monkeypatch):
    """Replace the one network function. `seen` records what the server asked for."""
    state = {"entries": [], "hits": None, "seen": []}

    def fake(bbox, start, end, max_cloud):
        state["seen"].append((bbox, start, end, max_cloud))
        return state["entries"], len(state["entries"]) if state["hits"] is None else state["hits"]

    monkeypatch.setattr(cloudcover, "fetch_granules", fake)
    return state


def test_pick_orders_by_distance_then_cloud_and_keeps_the_clearest_scene_of_a_day_and_sensor():
    centre = date(2025, 8, 1)
    entries = [granule("2025-07-20", 5), granule("2025-08-02", 25), granule("2025-08-02", 3), granule("2025-08-02", 9, "L30"), granule("2025-07-31", 12)]
    rows, total = cloudcover.pick(entries, centre, 10)
    assert [(r["date"], r["layer_id"], r["cloud_cover"]) for r in rows] == [
        ("2025-08-02", "gibs_hls_s30", 3), ("2025-08-02", "gibs_hls_l30", 9), ("2025-07-31", "gibs_hls_s30", 12), ("2025-07-20", "gibs_hls_s30", 5)]  # one day away: ties go to less cloud
    assert rows[0]["days_from_centre"] == 1 and rows[2]["days_from_centre"] == -1 and rows[0]["sensor"] == "Sentinel-2" and rows[1]["sensor"] == "Landsat 8 and 9"
    assert total == 4
    assert len(cloudcover.pick(entries, centre, 2)[0]) == 2


@pytest.mark.parametrize("bad", [
    {"cloud_cover": "n/a", "time_start": "2025-08-01T00:00:00Z", "title": "HLS.S30.T1.x.v2.0"},
    {"cloud_cover": "10", "time_start": "garbage", "title": "HLS.S30.T1.x.v2.0"},
    {"cloud_cover": "10", "time_start": "2025-08-01T00:00:00Z", "title": "HLS.X99.T1.x.v2.0"},
    {"cloud_cover": "140", "time_start": "2025-08-01T00:00:00Z", "title": "HLS.S30.T1.x.v2.0"},
    {"time_start": "2025-08-01T00:00:00Z"}, "not a dict", None,
])
def test_a_granule_with_no_usable_date_cloud_or_name_is_skipped_not_guessed(bad):
    assert cloudcover.pick([bad], date(2025, 8, 1), 5) == ([], 0)


def test_window_is_cut_at_the_start_of_hls_and_at_the_imagery_latency():
    assert cloudcover.window(date(2013, 4, 1), 60, TODAY)[0] == date(2013, 3, 22)
    assert cloudcover.window(date(2026, 12, 14), 30, TODAY)[1] == date(2026, 12, 12)  # three days behind: GIBS carries the scene later


def test_endpoint_returns_nearest_days_with_cloud_and_layer(cmr):
    cmr["entries"] = [granule("2025-07-30", 0), granule("2025-08-05", 4, "L30"), granule("2025-07-10", 1)]
    r = client.post("/v1/imagery-dates", json={"geometry": SQUARE, "date": "2025-08-01", "window_days": 30, "max_cloud": 20, "limit": 2})
    assert r.status_code == 200, r.text
    j = r.json()
    assert [(d["date"], d["layer_id"], d["cloud_cover"], d["days_from_centre"]) for d in j["dates"]] == [("2025-07-30", "gibs_hls_s30", 0, -2), ("2025-08-05", "gibs_hls_l30", 4, 4)]
    assert j["provider"] == cloudcover.SOURCE and j["max_cloud"] == 20 and j["scenes_matching"] == 3 and j["truncated"] is False
    assert "whole satellite scene" in j["note"] and "not for your plot" in j["note"]
    bbox, start, end, max_cloud = cmr["seen"][0]
    assert bbox == [-62.8, -10.2, -62.79, -10.19] and (start, end, max_cloud) == (date(2025, 7, 2), date(2025, 8, 31), 20)


def test_defaults_and_an_empty_answer(cmr):
    j = client.post("/v1/imagery-dates", json={"geometry": SQUARE, "date": "2025-08-01"}).json()
    assert j["dates"] == [] and (j["window_days"], j["max_cloud"]) == (30, 30)


def test_truncated_is_reported_when_nasa_has_more_than_one_page(cmr):
    cmr["entries"] = [granule("2025-08-01", 1)]
    cmr["hits"] = 450
    j = client.post("/v1/imagery-dates", json={"geometry": SQUARE, "date": "2025-08-01"}).json()
    assert j["truncated"] is True and j["scenes_matching"] == 450


def test_a_window_with_nothing_to_search_never_calls_nasa(cmr):
    # the whole window is newer than the imagery latency allows
    out = cloudcover.search(shape(SQUARE), date(2026, 12, 15), 1, 30, 5, today=TODAY)
    assert out["dates"] == [] and out["searched_from"] > out["searched_to"] and cmr["seen"] == []


def test_the_same_question_twice_asks_nasa_once(cmr):
    body = {"geometry": SQUARE, "date": "2025-08-01"}
    client.post("/v1/imagery-dates", json=body)
    client.post("/v1/imagery-dates", json=body)
    assert len(cmr["seen"]) == 1
    client.post("/v1/imagery-dates", json={**body, "max_cloud": 10})
    assert len(cmr["seen"]) == 2


@pytest.mark.parametrize("body, status, code", [
    ({"geometry": {"type": "Point", "coordinates": [7, 6]}, "date": "2025-08-01"}, 422, "invalid_geometry"),
    ({"geometry": {"type": "Polygon", "coordinates": [[[7, 95], [7.1, 95], [7.1, 95.1], [7, 95]]]}, "date": "2025-08-01"}, 422, "out_of_coverage"),
    ({"geometry": {"type": "Polygon", "coordinates": [[[0, 0], [1.5, 0], [1.5, 1.5], [0, 1.5], [0, 0]]]}, "date": "2025-08-01"}, 422, "area_too_large"),
    ({"geometry": SQUARE, "date": "2010-01-01"}, 422, "invalid_input"),
    ({"geometry": SQUARE, "date": "not a date"}, 422, "invalid_input"),
    ({"geometry": SQUARE}, 422, "invalid_input"),
    ({"geometry": SQUARE, "date": "2025-08-01", "window_days": 500}, 422, "invalid_input"),
    ({"geometry": SQUARE, "date": "2025-08-01", "window_days": 0}, 422, "invalid_input"),
    ({"geometry": SQUARE, "date": "2025-08-01", "max_cloud": 101}, 422, "invalid_input"),
    ({"geometry": SQUARE, "date": "2025-08-01", "limit": 21}, 422, "invalid_input"),
])
def test_inputs_are_validated_with_the_standard_error_shape(cmr, body, status, code):
    r = client.post("/v1/imagery-dates", json=body)
    j = r.json()
    assert r.status_code == status and j["error"]["code"] == code and code in errors.ERROR_CODES
    assert j["error"]["message"] and j["error"]["hint"]
    assert cmr["seen"] == []  # nothing invalid ever reaches NASA


def test_nasa_failure_is_a_clear_502_not_a_traceback(monkeypatch):
    def down(*a, **k):
        raise nasa.UpstreamError("NASA CMR search failed or timed out")

    monkeypatch.setattr(cloudcover, "fetch_granules", down)
    r = client.post("/v1/imagery-dates", json={"geometry": SQUARE, "date": "2025-08-01"})
    assert r.status_code == 502 and r.json()["error"]["code"] == "upstream_unavailable" and "NASA CMR" in r.json()["error"]["message"]


def test_fetch_granules_builds_the_documented_cmr_query_and_maps_any_fault_to_upstream_error(monkeypatch):
    calls = []

    class Resp(io.BytesIO):
        headers = {"CMR-Hits": "2"}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def opener(url, timeout):
        calls.append((url, timeout))
        return Resp(json.dumps({"feed": {"entry": [granule("2025-08-01", 2)]}}).encode())

    monkeypatch.setattr(cloudcover.urllib.request, "urlopen", opener)
    entries, hits = cloudcover.fetch_granules([-62.8, -10.2, -62.79, -10.19], date(2025, 7, 2), date(2025, 8, 31), 30)
    url, timeout = calls[0]
    assert url.startswith("https://cmr.earthdata.nasa.gov/search/granules.json?") and timeout == cloudcover.TIMEOUT_S
    for part in ("short_name%5B%5D=HLSS30", "short_name%5B%5D=HLSL30", "version=2.0", "cloud_cover=0%2C30", "bounding_box=-62.80000%2C-10.20000%2C-62.79000%2C-10.19000",
                 "temporal=2025-07-02T00%3A00%3A00Z%2C2025-08-31T23%3A59%3A59Z"):
        assert part in url, part
    assert hits == 2 and len(entries) == 1

    def boom(url, timeout):
        raise TimeoutError("slow")

    monkeypatch.setattr(cloudcover.urllib.request, "urlopen", boom)
    with pytest.raises(nasa.UpstreamError):
        cloudcover.fetch_granules([0, 0, 1, 1], date(2025, 7, 2), date(2025, 8, 31), 30)


def test_tiny_plot_still_gets_a_box():
    assert cloudcover._bbox(shape({"type": "Polygon", "coordinates": [[[5, 5], [5.000001, 5], [5.000001, 5.000001], [5, 5]]]})) == [5.0, 5.0, 5.00002, 5.00002]


def test_it_uses_the_imagery_rate_limit_bucket_and_the_light_slots(cmr, monkeypatch):
    limits.imagery_limiter.limit = 2
    codes = [client.post("/v1/imagery-dates", json={"geometry": SQUARE, "date": "2025-08-01"}).status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    limits.imagery_limiter.hits.clear()
    used = []
    real = limits.run_guarded

    async def spy(fn, *a, timeout=None, sem=None, max_inflight=None):
        used.append((sem, max_inflight))
        return await real(fn, *a, timeout=timeout, sem=sem, max_inflight=max_inflight)

    monkeypatch.setattr(limits, "run_guarded", spy)
    client.post("/v1/imagery-dates", json={"geometry": SQUARE, "date": "2025-08-01"})
    assert used == [(limits.imagery_dates_slots, 1)]  # never the analysis slots (it must not queue behind a check) nor the layer list's, one per client


def test_get_is_405_with_allow():
    r = client.get("/v1/imagery-dates")
    assert r.status_code == 405 and r.headers.get("allow") == "POST"


def test_it_is_in_openapi_llms_txt_and_the_api_docs_page():
    spec = client.get("/openapi.json").json()
    op = spec["paths"]["/v1/imagery-dates"]["post"]
    assert "cloud" in op["summary"].lower() and "422" in op["responses"] and "200" in op["responses"]
    props = spec["components"]["schemas"]["ImageryDatesRequest"]["properties"]
    assert {"geometry", "date", "window_days", "max_cloud", "limit"} <= set(props) and props["limit"]["maximum"] == cloudcover.MAX_RESULTS
    llms = client.get("/llms.txt").text
    assert "/v1/imagery-dates" in llms and "whole scene" in llms
    page = client.get("/api-docs").text
    assert 'id="ref-v1-imagery-dates"' in page and "roughly 110 km square" in page and "/v1/imagery-dates" in re.sub(r"<[^>]+>", "", page)
    assert apidocs.IMAGERY_DATES_FIELDS


def test_the_documented_example_response_matches_what_the_code_returns(cmr):
    cmr["entries"] = [granule("2025-07-30", 0)]
    j = client.post("/v1/imagery-dates", json=discovery.IMAGERY_DATES_EXAMPLE_REQUEST).json()
    assert set(j) == set(discovery.IMAGERY_DATES_EXAMPLE_RESPONSE)
    assert set(j["dates"][0]) == set(discovery.IMAGERY_DATES_EXAMPLE_RESPONSE["dates"][0])


# ---- fixes from the Ares review of this endpoint ----

def test_a_far_future_date_is_refused_with_422_not_a_500(cmr):
    r = client.post("/v1/imagery-dates", json={"geometry": SQUARE, "date": "9999-12-31"})
    assert r.status_code == 422, r.text


def _fake_urlopen(captured, body):
    class Resp:
        headers = {"CMR-Hits": "1"}
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self, n=-1): return body if n < 0 else body[:n]
    def fake(url, timeout=None):
        captured.append(url)
        return Resp()
    return fake


def test_bbox_edges_near_zero_are_sent_without_scientific_notation(monkeypatch):
    seen = []
    monkeypatch.setattr(cloudcover.urllib.request, "urlopen", _fake_urlopen(seen, b'{"feed":{"entry":[]}}'))
    cloudcover.fetch_granules((0.00001, 5.0, 0.00003, 5.00002), date(2025, 7, 1), date(2025, 8, 1), 30)
    assert "e-" not in seen[0].lower().split("bounding_box=")[1].split("&")[0]


def test_an_oversized_or_misshaped_cmr_body_is_an_upstream_error_not_parsed(monkeypatch):
    big = b'{"feed":{"entry":[]}, "pad":"' + b"x" * (cloudcover.MAX_RESPONSE_BYTES + 10) + b'"}'
    monkeypatch.setattr(cloudcover.urllib.request, "urlopen", _fake_urlopen([], big))
    with pytest.raises(nasa.UpstreamError):
        cloudcover.fetch_granules((1, 2, 3, 4), date(2025, 7, 1), date(2025, 8, 1), 30)
    monkeypatch.setattr(cloudcover.urllib.request, "urlopen", _fake_urlopen([], b'{"feed":{"entry":{"a":1}}}'))
    with pytest.raises(nasa.UpstreamError):
        cloudcover.fetch_granules((1, 2, 3, 4), date(2025, 7, 1), date(2025, 8, 1), 30)
    monkeypatch.setattr(cloudcover.urllib.request, "urlopen", _fake_urlopen([], b'{"feed":{"entry":null}}'))
    assert cloudcover.fetch_granules((1, 2, 3, 4), date(2025, 7, 1), date(2025, 8, 1), 30)[0] == []


def test_cloud_day_lookups_cannot_take_the_layer_list_slots(monkeypatch, cmr):
    import threading
    monkeypatch.setattr(limits, "imagery_dates_slots", threading.BoundedSemaphore(2))
    assert limits.imagery_dates_slots.acquire(blocking=False) and limits.imagery_dates_slots.acquire(blocking=False)
    try:
        assert client.post("/v1/imagery-dates", json={"geometry": SQUARE, "date": "2025-08-01"}).status_code == 503  # its own slots are full
        assert client.get("/v1/overlays").status_code == 200  # the layer list is untouched
    finally:
        limits.imagery_dates_slots.release(); limits.imagery_dates_slots.release()


def test_one_client_cannot_hold_both_cloud_day_slots_at_the_default_concurrency(monkeypatch):
    """At MAX_CONCURRENT=4 the global per-client cap is 2, which would let one client hold the whole 2-slot cloud-day pool (review finding)."""
    import asyncio, threading
    monkeypatch.setattr(limits, "MAX_CONCURRENT", 4)
    assert limits.inflight_cap() == 2
    gate = threading.Event()
    monkeypatch.setattr(limits, "imagery_dates_slots", threading.BoundedSemaphore(2))
    tok = limits._caller.set("203.0.113.9")

    async def go():
        first = asyncio.ensure_future(limits.run_guarded(gate.wait, 5, timeout=5, sem=limits.imagery_dates_slots, max_inflight=1))
        await asyncio.sleep(0.2)
        try:
            await limits.run_guarded(lambda: None, timeout=5, sem=limits.imagery_dates_slots, max_inflight=1)
            second = "ran"
        except Exception as e:  # noqa: BLE001
            second = getattr(e, "code", None) or getattr(e, "status_code", None) or type(e).__name__
        gate.set()
        await first
        return second

    try:
        assert asyncio.run(go()) == "too_many_concurrent"
    finally:
        limits._caller.reset(tok)
