"""/v1/check returns Hansen, the WorldCover baseline, the disagreement flag and recent activity in one response."""
import threading
from datetime import date, timedelta

import numpy as np
import pytest
from fastapi.testclient import TestClient
from rasterio.transform import from_origin
from shapely.geometry import shape

from deforestation_engine import hansen, limits, nasa, worldcover
from deforestation_engine.main import app

client = TestClient(app)
SQUARE = {"type": "Polygon", "coordinates": [[[7.0, 6.0], [7.01, 6.0], [7.01, 6.01], [7.0, 6.01], [7.0, 6.0]]]}
TODAY = date(2026, 12, 12)
REAL_READ_CLASSES = worldcover.read_classes  # conftest replaces the module attribute for every test


def fake_read(tid, bbox):
    tc = np.full((40, 40), 90, dtype=np.uint8)
    loss = np.zeros((40, 40), dtype=np.uint8)
    loss[:, :20] = 22
    return loss, tc, from_origin(bbox[0], bbox[3], hansen.PIXEL_DEG, hansen.PIXEL_DEG)


@pytest.fixture
def hansen_fake(monkeypatch):
    monkeypatch.setattr(hansen, "read_window", fake_read)


def wc_all(value):
    return lambda x, y, r, c: np.full((r * 3, c * 3), value, dtype=np.uint8)


def fires_ok(geom, days, source=None):
    return {"source": source or "VIIRS_NOAA21_NRT", "window_start": "2026-12-06", "window_end": "2026-12-12",
            "days": days, "count": 2, "latest_detection_date": "2026-12-11",
            "fires": [{"latitude": 6.0, "longitude": 7.0, "acq_date": "2026-12-11"}] * 2}


def dist_ok(geom, days):
    return {"alert_ha_in_window": 1.2345, "alert_ha_any_date": 3.0, "pixels_by_status": {}, "granules": ["G1"], "days": days,
            "window_start": "2026-11-12", "window_end": "2026-12-12", "latest_alert_date": "2026-12-09",
            "latest_granule_date": "2026-12-10"}


# ---- disagreement rule ----------------------------------------------------------------

def test_disagreement_needs_both_relative_and_absolute_margin():
    assert worldcover.disagreement(100, 100, 30) == (False, None)
    assert worldcover.disagreement(0, 0, 30) == (False, None)
    assert worldcover.disagreement(0.5, 0.9, 30)[0] is False  # 44 percent apart, and under 1 ha
    assert worldcover.disagreement(0.1, 0.9, 30)[0] is False  # 89 percent apart but only 0.8 ha: rounding noise
    assert worldcover.disagreement(100, 140, 30)[0] is False  # 29 percent apart, large absolute
    assert worldcover.disagreement(100, 200, 30)[0] is False  # exactly 50 percent: the rule is "more than"
    d, note = worldcover.disagreement(12, 144, 30)
    assert d is True and "WorldCover sees more forest than Hansen" in note and "neither is ground truth" in note


def test_disagreement_is_symmetric_in_who_is_higher():
    d, note = worldcover.disagreement(400, 100, 30)
    assert d is True and "Hansen sees more forest than WorldCover" in note


# ---- /v1/check ------------------------------------------------------------------------

def test_default_check_has_baseline_and_recent_activity(monkeypatch, hansen_fake):
    monkeypatch.setattr(worldcover, "read_classes", wc_all(10))
    monkeypatch.setattr(nasa, "recent_fires", fires_ok)
    monkeypatch.setattr(nasa, "dist_alerts", dist_ok)
    j = client.post("/v1/check", json={"geometry": SQUARE}).json()
    assert j["worldcover2020"]["available"] is True
    assert j["datasets_disagree"] is False and j["disagreement_note"] is None
    ra = j["recent_activity"]
    assert ra["available"] is True and ra["as_of"]
    assert ra["dist_alert"]["window_start"] == "2026-11-12" and ra["dist_alert"]["latest_alert_date"] == "2026-12-09"
    assert ra["dist_alert"]["days"] == 30 and ra["fires"]["days"] == 7
    assert ra["fires"]["source"] == "VIIRS_NOAA21_NRT" and ra["fires"]["latest_detection_date"] == "2026-12-11"
    assert "Status code mapping unverified" in ra["dist_alert"]["note"]
    assert "not legal deforestation" in j["method"]["measures"] and "freshness" in j["method"]
    assert "50 percent" in j["method"]["disagreement_rule"] and "1 ha" in j["method"]["disagreement_rule"]


def test_disagreement_flag_in_response(monkeypatch, hansen_fake):
    monkeypatch.setattr(worldcover, "read_classes", wc_all(0))  # WorldCover sees no trees, Hansen sees about 120 ha
    j = client.post("/v1/check", json={"geometry": SQUARE, "recent_activity": False}).json()
    assert j["datasets_disagree"] is True
    assert "disagree" in j["disagreement_note"] and "ground truth" in j["disagreement_note"]


def test_worldcover_failure_degrades_with_note_and_keeps_hansen(hansen_fake):
    # conftest makes WorldCover reads fail
    r = client.post("/v1/check", json={"geometry": SQUARE, "recent_activity": False})
    assert r.status_code == 200
    j = r.json()
    assert j["loss_ha_between"] > 0
    assert j["worldcover2020"]["available"] is False and j["worldcover2020"]["reason"] == "blocked in tests"
    assert j["datasets_disagree"] is None and j["disagreement_note"] is None


def test_worldcover_unexpected_error_also_degrades(monkeypatch, hansen_fake):
    def boom(*a):
        raise RuntimeError("secret detail")

    monkeypatch.setattr(worldcover, "read_classes", boom)
    j = client.post("/v1/check", json={"geometry": SQUARE, "recent_activity": False}).json()
    assert j["worldcover2020"]["available"] is False and "RuntimeError" in j["worldcover2020"]["reason"]
    assert "secret detail" not in str(j)


def test_baseline_opt_out(hansen_fake):
    j = client.post("/v1/check", json={"geometry": SQUARE, "baseline": "none", "recent_activity": False}).json()
    assert "worldcover2020" not in j and j["datasets_disagree"] is None
    j = client.post("/v1/check", json={"geometry": SQUARE, "baseline": None, "recent_activity": False}).json()
    assert "worldcover2020" not in j


def test_default_baseline_skipped_for_period_ending_2020(hansen_fake):
    j = client.post("/v1/check", json={"geometry": SQUARE, "from_year": 2010, "to_year": 2020, "recent_activity": False}).json()
    assert j["worldcover2020"]["available"] is False and "to_year" in j["worldcover2020"]["reason"]


def test_recent_activity_fails_soft_when_nasa_is_down(hansen_fake):
    # conftest blocks every network call; the real FIRMS key (if any) is never used
    r = client.post("/v1/check", json={"geometry": SQUARE, "baseline": "none"})
    assert r.status_code == 200
    ra = r.json()["recent_activity"]
    assert ra["available"] is False and "reason" in ra
    assert ra["fires"]["available"] is False and ra["dist_alert"]["available"] is False
    assert r.json()["loss_ha_between"] > 0


def test_recent_activity_partial(monkeypatch, hansen_fake):
    monkeypatch.setattr(nasa, "recent_fires", fires_ok)
    ra = client.post("/v1/check", json={"geometry": SQUARE, "baseline": "none"}).json()["recent_activity"]
    assert ra["available"] is True and ra["fires"]["available"] is True and ra["dist_alert"]["available"] is False


def test_recent_activity_missing_keys(monkeypatch, hansen_fake):
    monkeypatch.setattr(nasa, "firms_key", lambda: (_ for _ in ()).throw(nasa.CredentialsMissing("FIRMS_MAP_KEY is not configured on the server")))
    monkeypatch.delenv("EARTHDATA_TOKEN", raising=False)
    monkeypatch.setattr(nasa, "_env_file_value", lambda name: None)
    monkeypatch.setattr(nasa.os.path, "expanduser", lambda p: "/nonexistent/.netrc")
    ra = client.post("/v1/check", json={"geometry": SQUARE, "baseline": "none"}).json()["recent_activity"]
    assert ra["available"] is False
    assert "FIRMS_MAP_KEY" in ra["fires"]["reason"] and "EARTHDATA_TOKEN" in ra["dist_alert"]["reason"]


def test_recent_activity_error_does_not_leak_key(monkeypatch, hansen_fake):
    def leaky(geom, days, source=None):
        raise RuntimeError("GET https://firms/api/SECRETKEY123/x failed")

    monkeypatch.setattr(nasa, "recent_fires", leaky)
    r = client.post("/v1/check", json={"geometry": SQUARE, "baseline": "none"})
    assert "SECRETKEY123" not in r.text and "RuntimeError" in r.json()["recent_activity"]["fires"]["reason"]


def test_recent_activity_opt_out_makes_no_nasa_calls(monkeypatch, hansen_fake):
    def forbidden(*a, **k):
        raise AssertionError("NASA must not be called when recent_activity is false")

    monkeypatch.setattr(nasa, "recent_fires", forbidden)
    monkeypatch.setattr(nasa, "dist_alerts", forbidden)
    ra = client.post("/v1/check", json={"geometry": SQUARE, "baseline": "none", "recent_activity": False}).json()["recent_activity"]
    assert ra["requested"] is False and ra["available"] is False and ra["reason"] == "not requested"


def test_recent_activity_windows_and_source_are_passed_through(monkeypatch, hansen_fake):
    seen = {}

    def f(geom, days, source=None):
        seen["fires"] = (days, source)
        return fires_ok(geom, days, source)

    monkeypatch.setattr(nasa, "recent_fires", f)
    monkeypatch.setattr(nasa, "dist_alerts", lambda geom, days: seen.setdefault("dist", days) and dist_ok(geom, days))
    client.post("/v1/check", json={"geometry": SQUARE, "baseline": "none", "dist_days": 14, "fires_days": 3, "fires_source": "VIIRS_NOAA20_NRT"})
    assert seen == {"fires": (3, "VIIRS_NOAA20_NRT"), "dist": 14}


def test_bad_recent_inputs_are_422(hansen_fake):
    for extra in ({"fires_source": "../../etc"}, {"fires_days": 11}, {"dist_days": 0}):
        assert client.post("/v1/check", json={"geometry": SQUARE, **extra}).status_code == 422


def test_recent_busy_slots_do_not_fail_the_check(monkeypatch, hansen_fake):
    monkeypatch.setattr(limits, "recent_slots", threading.BoundedSemaphore(1))
    limits.recent_slots.acquire()
    r = client.post("/v1/check", json={"geometry": SQUARE, "baseline": "none"})
    assert r.status_code == 200 and r.json()["recent_activity"]["available"] is False
    assert "busy" in r.json()["recent_activity"]["reason"]


# ---- nasa helpers ---------------------------------------------------------------------

def test_recent_fires_stitches_five_day_requests_and_reports_freshest_date(monkeypatch):
    calls = []
    csv_head = "latitude,longitude,acq_date,acq_time,satellite,confidence,frp,daynight\n"

    def fake(bbox, days, source=None, start=None):
        calls.append((days, source, start))
        return csv_head + f"6.005,7.005,{start + timedelta(days=days - 1)},1305,N21,n,4.5,D\n"

    monkeypatch.setattr(nasa, "fetch_firms_csv", fake)
    res = nasa.recent_fires(shape(SQUARE), 7, today=TODAY)
    assert calls == [(5, "VIIRS_NOAA21_NRT", date(2026, 12, 6)), (2, "VIIRS_NOAA21_NRT", date(2026, 12, 11))]
    assert res["window_start"] == "2026-12-06" and res["window_end"] == "2026-12-12"
    assert res["count"] == 2 and res["latest_detection_date"] == "2026-12-12"


def test_recent_fires_no_detections_has_no_freshest_date(monkeypatch):
    monkeypatch.setattr(nasa, "fetch_firms_csv", lambda *a, **k: "latitude,longitude,acq_date\n")
    res = nasa.recent_fires(shape(SQUARE), 3, today=TODAY)
    assert res["count"] == 0 and res["latest_detection_date"] is None
    assert [f for f in res["fires"]] == []


def test_dist_alerts_reports_window_and_freshest_dates(monkeypatch):
    now = (TODAY - nasa.DIST_EPOCH).days
    monkeypatch.setattr(nasa, "search_dist_granules", lambda bbox, days: [
        {"title": "OPERA_L3_DIST-ALERT-HLS_T32NMM_20261210T101010Z_20261211T000000Z_S2A_30_v1", "tile": "T32NMM"}])
    monkeypatch.setattr(nasa, "earthdata_env", lambda: {})

    def reader(g, geom):
        return np.array([[3, 3, 0]]), np.array([[now - 4, now - 40, 0]]), np.ones((1, 3), dtype=bool)

    res = nasa.dist_alerts(shape(SQUARE), 30, reader=reader, today=TODAY)
    assert res["window_start"] == "2026-11-12" and res["window_end"] == "2026-12-12"
    assert res["latest_alert_date"] == (nasa.DIST_EPOCH + timedelta(days=now - 4)).isoformat()
    assert res["latest_granule_date"] == "2026-12-10"
    assert abs(res["alert_ha_in_window"] - 0.09) < 1e-9


def test_read_classes_separates_missing_tile_from_network_fault(monkeypatch):
    import rasterio
    from rasterio.errors import RasterioIOError

    def opener(msg):
        def _open(path, *a, **k):
            raise RasterioIOError(msg)
        return _open

    monkeypatch.setattr(rasterio, "open", opener("HTTP response code: 404"))
    out = REAL_READ_CLASSES(7.0, 6.01, 4, 4)  # an ocean tile reads as no data
    assert out.shape == (12, 12) and not out.any()
    monkeypatch.setattr(rasterio, "open", opener("CURL error: Could not resolve host: x"))
    with pytest.raises(worldcover.WorldCoverUnavailable):
        REAL_READ_CLASSES(7.0, 6.01, 4, 4)


def test_earthdata_token_falls_back_to_env_file(monkeypatch):
    monkeypatch.delenv("EARTHDATA_TOKEN", raising=False)
    monkeypatch.setattr(nasa, "_env_file_value", lambda name: "filetok" if name == "EARTHDATA_TOKEN" else None)
    assert nasa.earthdata_env() == {"GDAL_HTTP_HEADERS": "Authorization: Bearer filetok"}
