"""GFW alert tiles: decoding, area maths, source choice. No network: tiles are real fixtures or built in memory."""
import json
import os
import urllib.error
from datetime import date

import numpy as np
import pytest
from rasterio import MemoryFile
from shapely.geometry import box, shape

from deforestation_engine import gfwalerts, nasa, recent

HERE = os.path.dirname(__file__)
TODAY = date(2026, 12, 12)
TODAY_DAY = (TODAY - gfwalerts.EPOCH).days  # 4364


def png(bands):
    """bands: list of 256x256 uint8 arrays -> PNG bytes."""
    with MemoryFile() as mf:
        with mf.open(driver="PNG", width=256, height=256, count=len(bands), dtype="uint8") as ds:
            for i, b in enumerate(bands, 1):
                ds.write(b.astype(np.uint8), i)
        return mf.read()


def day_bands(day, blue=210, alpha=None, shape_=(256, 256)):
    r = np.full(shape_, day // 255)
    g = np.full(shape_, day % 255)
    b = np.full(shape_, blue)
    out = [r, g, b]
    if alpha is not None:
        out.append(np.full(shape_, alpha))
    return out


@pytest.fixture(autouse=True)
def fresh_latest_cache():
    gfwalerts._latest_cache.clear()
    yield
    gfwalerts._latest_cache.clear()


def serve(monkeypatch, tile_bytes, version="v20261212", content_date="2026-12-12"):
    """Fake GFW: the data API answer, and one tile body (or a callable on the url) for every tile."""
    calls = []

    def fake_get(url, accept_missing=False):
        calls.append(url)
        if url.startswith(gfwalerts.LATEST_URL.split("{")[0]):
            return json.dumps({"data": {"version": version, "metadata": {"content_date": content_date}}}).encode()
        body = tile_bytes(url) if callable(tile_bytes) else tile_bytes
        if body is None and not accept_missing:
            raise nasa.UpstreamError("GFW tile request failed")
        return body

    monkeypatch.setattr(gfwalerts, "_get", fake_get)
    return calls


# ---- decoding (the part that must not be wrong) ----------------------------------------

def test_day_decoding_matches_gfw_source_and_epoch():
    assert gfwalerts.day_to_date(0) == date(2014, 12, 31)
    assert gfwalerts.day_to_date(TODAY_DAY) == TODAY  # red 17 * 255 + green 29
    bands = np.array([[[17]], [[29]], [[210]]])
    assert gfwalerts.decode_pixels(bands)["day"][0, 0] == TODAY_DAY == 17 * 255 + 29


def test_confidence_split_at_blue_200_and_integrated_alpha_gates_pixels():
    r, g = np.full((1, 3), 10), np.full((1, 3), 5)
    blue = np.array([[199, 200, 255]])
    rgb = np.stack([r, g, blue])
    assert gfwalerts.decode_pixels(rgb)["high"].tolist() == [[False, True, True]]
    with_alpha = np.concatenate([rgb, np.array([[[0, 4, 8]]])])
    p = gfwalerts.decode_pixels(with_alpha)
    assert p["day"].tolist() == [[0, 2555, 2555]]  # alpha 0 means no system flagged it
    assert p["high"].tolist() == [[False, True, True]]  # pixel 0 is gated out even though blue says low


def test_real_integrated_tile_decodes_to_plausible_dates():
    """A real z14 tile from GFW (Borneo, dataset v20261212): every alert date must sit inside the archive."""
    with open(os.path.join(HERE, "fixtures", "gfw_integrated_z14_borneo.png"), "rb") as f:
        bands = gfwalerts.decode_png(f.read())
    p = gfwalerts.decode_pixels(bands)
    days = p["day"][p["day"] > 0]
    assert days.size == 83
    assert gfwalerts.day_to_date(days.min()) >= date(2020, 1, 1)  # archive start outside Africa
    assert gfwalerts.day_to_date(days.max()) <= date(2026, 12, 12)  # not past the dataset's content_date
    assert set(np.unique(bands[3])) == {0, 4, 8}  # RADD low and high only, as the bit layout predicts


def test_summarize_window_confidence_and_systems():
    day = np.array([[TODAY_DAY, TODAY_DAY - 5, TODAY_DAY - 100, 0]])
    high = np.array([[True, False, True, False]])
    alpha = np.array([[8, 4 | 16, 64, 0]])  # RADD high / RADD low + S2 low / GLAD-L low / none
    mask = np.ones((1, 4), dtype=bool)
    s = gfwalerts.summarize({"day": day, "high": high, "alpha": alpha}, mask, np.array([2.0]), TODAY_DAY - 30)
    assert s["alert_ha_in_window"] == 4.0 and s["alert_ha_high_confidence_in_window"] == 2.0
    assert s["alert_ha_any_date"] == 6.0
    assert s["freshest_alert_date"] == "2026-12-12"
    assert s["ha_in_window_by_system"] == {"glad_l": 0.0, "glad_s2": 2.0, "radd": 4.0}
    outside = gfwalerts.summarize({"day": day, "high": high, "alpha": alpha}, np.zeros((1, 4), dtype=bool), np.array([2.0]), 0)
    assert outside["alert_ha_any_date"] == 0.0 and outside["freshest_alert_date"] is None
    assert outside["footprint_alert_pixels"] == 3 and outside["footprint_freshest_date"] == "2026-12-12"


# ---- tile maths ------------------------------------------------------------------------

def test_tile_xy_known_points():
    assert gfwalerts.tile_xy(0.0, 0.0, 1) == (1, 1)
    assert gfwalerts.tile_xy(114.0, 1.0, 14) == (13380, 8146)  # the fixture tile
    assert gfwalerts.tile_xy(-180.0, 85.0, 3) == (0, 0)


def test_pick_zoom_keeps_tile_count_bounded():
    small = (114.0, 1.0, 114.01, 1.01)
    assert gfwalerts.pick_zoom(small) == 14
    big = (114.0, 1.0, 115.0, 2.0)  # one degree
    z = gfwalerts.pick_zoom(big)
    x0, x1, y0, y1 = gfwalerts.tile_range(big, z)
    assert z < 14 and (x1 - x0 + 1) * (y1 - y0 + 1) <= gfwalerts.MAX_TILES


# ---- analyse end to end on in-memory tiles ---------------------------------------------

def test_analyse_counts_hectares_inside_polygon_only(monkeypatch):
    # every pixel of every tile is an alert from 3 days ago
    calls = serve(monkeypatch, png(day_bands(TODAY_DAY - 3, blue=210, alpha=8)))
    geom = box(114.000, 1.000, 114.010, 1.010)  # about 123 ha at the equator
    res = gfwalerts.analyse(geom, "gfw_integrated_alerts", 30, today=TODAY)
    assert res["zoom"] == 14 and res["version"] == "v20261212" and res["content_date"] == "2026-12-12"
    assert abs(res["alert_ha_in_window"] - 123.4) / 123.4 < 0.03
    assert res["alert_ha_high_confidence_in_window"] == res["alert_ha_in_window"]
    assert res["freshest_alert_date"] == "2026-12-09"
    assert res["window_start"] == "2026-11-12" and res["window_end"] == "2026-12-12"
    assert any("/gfw_integrated_alerts/v20261212/default/14/" in u and u.endswith(".png") for u in calls)


def test_analyse_old_alerts_fall_outside_the_window(monkeypatch):
    serve(monkeypatch, png(day_bands(TODAY_DAY - 200, blue=150, alpha=4)))
    res = gfwalerts.analyse(box(114.0, 1.0, 114.01, 1.01), "gfw_integrated_alerts", 30, today=TODAY)
    assert res["alert_ha_in_window"] == 0.0 and res["alert_ha_any_date"] > 100
    assert res["freshest_alert_date"] == "2026-05-26"


def test_analyse_fails_with_keyfree_error_when_a_tile_fails(monkeypatch):
    serve(monkeypatch, None)
    with pytest.raises(nasa.UpstreamError, match="GFW tile request failed"):
        gfwalerts.analyse(box(114.0, 1.0, 114.01, 1.01), "wur_radd_alerts", 30, today=TODAY)


def test_missing_tile_counts_as_empty_not_as_failure(monkeypatch):
    def fake_open(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 500, "x", {}, None)

    monkeypatch.setattr(gfwalerts.urllib.request, "urlopen", fake_open)
    assert gfwalerts._get("https://x.test/t.png", accept_missing=True) is None
    with pytest.raises(nasa.UpstreamError):
        gfwalerts._get("https://x.test/t.png")


def test_latest_is_cached_and_parse_errors_are_soft(monkeypatch):
    calls = serve(monkeypatch, png(day_bands(1)))
    assert gfwalerts.latest("wur_radd_alerts") == ("v20261212", "2026-12-12")
    gfwalerts.latest("wur_radd_alerts")
    assert sum("dataset/" in u for u in calls) == 1
    gfwalerts._latest_cache.clear()
    serve(monkeypatch, png(day_bands(1)), content_date="not a date")
    with pytest.raises(nasa.UpstreamError, match="not understood"):
        gfwalerts.latest("wur_radd_alerts")


# ---- source choice in recent.build ------------------------------------------------------

SQUARE = shape({"type": "Polygon", "coordinates": [[[114.0, 1.0], [114.01, 1.0], [114.01, 1.01], [114.0, 1.01], [114.0, 1.0]]]})


def stub_sources(monkeypatch, behaviour):
    """behaviour: dataset -> 'data' | 'empty' | 'error'. Replaces probe and analyse; records the order tried."""
    order = []

    def probe(dataset, geom):
        order.append(dataset)
        b = behaviour[dataset]
        if b == "error":
            raise nasa.UpstreamError("GFW tile request failed")
        return (500, "2026-12-11") if b == "data" else (0, None)

    def analyse(geom, dataset, days, today=None):
        return {"version": "v1", "content_date": "2026-12-11", "window_start": "2026-11-12", "window_end": "2026-12-12",
                "days": days, "alert_ha_in_window": 1.5, "alert_ha_high_confidence_in_window": 1.0, "alert_ha_any_date": 9.0,
                "freshest_alert_date": "2026-12-10", "pixel_size_m": 9.5, "tiles": 1, "zoom": 14, "footprint_alert_pixels": 3,
                "footprint_freshest_date": "2026-12-11"}

    monkeypatch.setattr(gfwalerts, "probe", probe)
    monkeypatch.setattr(gfwalerts, "analyse", analyse)
    monkeypatch.setattr(nasa, "recent_fires", lambda *a, **k: (_ for _ in ()).throw(nasa.UpstreamError("FIRMS request failed")))
    return order


def test_integrated_is_preferred_and_dist_is_not_queried(monkeypatch):
    order = stub_sources(monkeypatch, {"gfw_integrated_alerts": "data", "wur_radd_alerts": "data"})
    monkeypatch.setattr(nasa, "dist_alerts", lambda *a, **k: pytest.fail("DIST must not run when GFW has data"))
    out = recent.build(SQUARE)
    assert order == ["gfw_integrated_alerts"]
    assert out["alert_source"] == "gfw_integrated_alerts" and out["alert_freshest_date"] == "2026-12-10"
    assert out["alerts"]["area_freshest_alert_date"] == "2026-12-11" and out["dist_alert"]["queried"] is False
    assert out["available"] is True


def test_falls_through_empty_and_failing_sources_to_radd_then_records_why(monkeypatch):
    order = stub_sources(monkeypatch, {"gfw_integrated_alerts": "error", "wur_radd_alerts": "data"})
    out = recent.build(SQUARE)
    assert order == ["gfw_integrated_alerts", "wur_radd_alerts"] and out["alert_source"] == "wur_radd_alerts"
    assert len(out["alerts"]["skipped_sources"]) == 1 and "GFW tile request failed" in out["alerts"]["skipped_sources"][0]
    order = stub_sources(monkeypatch, {"gfw_integrated_alerts": "empty", "wur_radd_alerts": "data"})
    out = recent.build(SQUARE)
    assert out["alert_source"] == "wur_radd_alerts" and "no alerts anywhere near" in out["alerts"]["skipped_sources"][0]


def test_dist_alert_is_the_last_resort(monkeypatch):
    stub_sources(monkeypatch, {"gfw_integrated_alerts": "empty", "wur_radd_alerts": "error"})
    monkeypatch.setattr(nasa, "dist_alerts", lambda geom, days: {
        "alert_ha_in_window": 2.0, "alert_ha_any_date": 3.0, "granules": ["G"], "window_start": "a", "window_end": "b",
        "latest_alert_date": "2026-12-08", "latest_granule_date": "2026-12-09"})
    out = recent.build(SQUARE)
    assert out["alert_source"] == "opera_dist_alert" and out["alert_freshest_date"] == "2026-12-08"
    assert out["dist_alert"]["available"] is True and len(out["alerts"]["skipped_sources"]) == 2


def test_no_source_returns_data_says_so_and_claims_nothing(monkeypatch):
    stub_sources(monkeypatch, {"gfw_integrated_alerts": "empty", "wur_radd_alerts": "empty"})
    monkeypatch.setattr(nasa, "dist_alerts", lambda *a, **k: (_ for _ in ()).throw(nasa.CredentialsMissing("DIST-ALERT data needs an Earthdata login")))
    out = recent.build(SQUARE)
    assert out["alert_source"] is None and out["alert_freshest_date"] is None
    assert out["alerts"]["available"] is False and len(out["alerts"]["tried"]) == 3
    assert "alert_ha_in_window" not in out["alerts"]  # no zero that could be read as "checked and clean"


def test_named_source_is_the_only_one_tried(monkeypatch):
    order = stub_sources(monkeypatch, {"gfw_integrated_alerts": "data", "wur_radd_alerts": "empty"})
    out = recent.build(SQUARE, alert_source="wur_radd_alerts")
    assert order == ["wur_radd_alerts"] and out["alert_source"] is None
    assert out["alerts"]["available"] is False


# ---- through /v1/check ------------------------------------------------------------------

def test_check_reports_alert_source_and_freshest_date_and_validates_inputs(monkeypatch):
    from fastapi.testclient import TestClient
    from rasterio.transform import from_origin

    from deforestation_engine import hansen
    from deforestation_engine.main import app

    client = TestClient(app)
    poly = {"type": "Polygon", "coordinates": [[[114.0, 1.0], [114.01, 1.0], [114.01, 1.01], [114.0, 1.01], [114.0, 1.0]]]}

    def fake_read(tid, bbox):
        tc = np.full((40, 40), 90, dtype=np.uint8)
        return np.zeros((40, 40), dtype=np.uint8), tc, from_origin(bbox[0], bbox[3], hansen.PIXEL_DEG, hansen.PIXEL_DEG)

    monkeypatch.setattr(hansen, "read_window", fake_read)
    seen = []
    stub_sources(monkeypatch, {"gfw_integrated_alerts": "data", "wur_radd_alerts": "data"})
    monkeypatch.setattr(gfwalerts, "analyse", lambda geom, ds, days, today=None: seen.append(days) or {
        "version": "v1", "content_date": "2026-12-11", "window_start": "x", "window_end": "y", "days": days,
        "alert_ha_in_window": 1.0, "alert_ha_high_confidence_in_window": 0.5, "alert_ha_any_date": 2.0,
        "freshest_alert_date": "2026-12-10", "pixel_size_m": 9.5, "tiles": 1, "zoom": 14})
    r = client.post("/v1/check", json={"geometry": poly, "baseline": "none", "alert_days": 14})
    ra = r.json()["recent_activity"]
    assert r.status_code == 200 and seen == [14]
    assert ra["alert_source"] == "gfw_integrated_alerts" and ra["alert_freshest_date"] == "2026-12-10"
    assert "freshness" in r.json()["method"] and "alerts" in r.json()["method"]["freshness"]
    for bad in ({"alert_source": "../../x"}, {"alert_days": 0}, {"alert_days": 400}):
        assert client.post("/v1/check", json={"geometry": poly, **bad}).status_code == 422
