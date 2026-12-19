"""A slow or hung data source must not eat the whole request budget.

Hansen is the core read: bounded per attempt, one automatic retry, then a clear 504 or 502. Every comparison layer
(WorldCover, JRC, Natural Forests, Forest Typology) runs in parallel with its own short deadline and fails soft into its
*_error field, so a plot whose Hansen read worked always comes back as a 200.
"""
import threading
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient
from rasterio.transform import from_origin
from shapely.geometry import shape

from deforestation_engine import deadline, forest_typology, hansen, jrc, limits, natural_forest, worldcover
from deforestation_engine.main import app

client = TestClient(app, raise_server_exceptions=False)
SQUARE = {"type": "Polygon", "coordinates": [[[7.0, 6.0], [7.01, 6.0], [7.01, 6.01], [7.0, 6.01], [7.0, 6.0]]]}
STUCK = threading.Event()  # set at teardown so a stuck stub thread ends


@pytest.fixture(autouse=True)
def release_stuck_threads():
    STUCK.clear()
    yield
    STUCK.set()


def fake_read(tid, bbox):
    tc = np.full((40, 40), 90, dtype=np.uint8)
    loss = np.zeros((40, 40), dtype=np.uint8)
    loss[:, :20] = 22
    return loss, tc, from_origin(bbox[0], bbox[3], hansen.PIXEL_DEG, hansen.PIXEL_DEG)


def hang(*a, **k):
    STUCK.wait(30)
    raise AssertionError("a hung layer must never be waited for")


@pytest.fixture
def quick(monkeypatch):
    """Short deadlines so the tests run in well under a second."""
    monkeypatch.setattr(deadline, "LAYER_S", 0.3, raising=False)
    monkeypatch.setattr(deadline, "HANSEN_ATTEMPT_S", 0.3, raising=False)
    monkeypatch.setattr(hansen, "read_window", fake_read)


# ---- comparison layers -----------------------------------------------------------------

def test_hung_worldcover_and_jrc_still_return_200_in_bounded_time(monkeypatch, quick):
    monkeypatch.setattr(worldcover, "read_classes", hang)
    monkeypatch.setattr(jrc, "read_forest_fraction", hang)
    t0 = time.monotonic()
    r = client.post("/v1/check", json={"geometry": SQUARE, "jrc_baseline": True, "recent_activity": False})
    took = time.monotonic() - t0
    assert r.status_code == 200, r.text
    assert took < 2.0
    j = r.json()
    assert j["area_ha"] > 0 and j["forest_ha_at_from_year"] > 0  # Hansen is intact
    assert j["worldcover2020"]["available"] is False
    assert "timed out" in j["worldcover2020"]["reason"]
    assert j["jrc_gfc2020"]["available"] is False and "timed out" in j["jrc_gfc2020"]["reason"]


def test_layers_run_in_parallel_not_one_after_another(monkeypatch, quick):
    def slow_wc(ox, oy, rows, cols):
        time.sleep(0.25)
        return np.full((rows * 3, cols * 3), 10, dtype=np.uint8)

    def slow_jrc(ox, oy, rows, cols):
        time.sleep(0.25)
        return np.ones((rows, cols), dtype=np.float32), False

    monkeypatch.setattr(deadline, "LAYER_S", 1.0)
    monkeypatch.setattr(worldcover, "read_classes", slow_wc)
    monkeypatch.setattr(jrc, "read_forest_fraction", slow_jrc)
    t0 = time.monotonic()
    res = hansen.analyse(shape(SQUARE), 30, 2020, 2025, baseline="worldcover2020", jrc_baseline=True)
    assert time.monotonic() - t0 < 0.45  # 0.25 + 0.25 would be 0.5 one after another
    assert "worldcover" in res and "jrc" in res


def test_every_optional_layer_has_its_own_deadline(monkeypatch, quick):
    monkeypatch.setattr(worldcover, "read_classes", hang)
    monkeypatch.setattr(jrc, "read_forest_fraction", hang)
    monkeypatch.setattr(natural_forest, "read_natural_fraction", hang)
    monkeypatch.setattr(forest_typology, "analyse", hang)
    t0 = time.monotonic()
    res = hansen.analyse(shape(SQUARE), 30, 2020, 2025, baseline="worldcover2020", jrc_baseline=True, natural_forest=True, typology=object())
    assert time.monotonic() - t0 < 1.5  # four hung layers in parallel: about one deadline, not four
    for key in ("worldcover_error", "jrc_error", "natural_forest_error", "forest_typology_error"):
        assert "timed out" in res[key], key
    assert res["area_ha"] > 0 and "worldcover" not in res


def test_layer_deadline_is_capped_by_what_is_left_of_the_request_budget(monkeypatch, quick):
    monkeypatch.setattr(deadline, "LAYER_S", 30.0)
    monkeypatch.setattr(deadline, "BUDGET_S", 0.4, raising=False)
    monkeypatch.setattr(worldcover, "read_classes", hang)
    t0 = time.monotonic()
    res = hansen.analyse(shape(SQUARE), 30, 2020, 2025, baseline="worldcover2020")
    assert time.monotonic() - t0 < 1.5
    assert "timed out" in res["worldcover_error"]


# ---- the core Hansen read ----------------------------------------------------------------

def test_hansen_read_is_retried_once_after_a_hang(monkeypatch, quick):
    calls = []

    def flaky(tid, bbox):
        calls.append(1)
        if len(calls) == 1:
            hang()
        return fake_read(tid, bbox)

    monkeypatch.setattr(hansen, "read_window", flaky)
    res = hansen.analyse(shape(SQUARE), 30, 2020, 2025)
    assert len(calls) == 2 and res["area_ha"] > 0


def test_hansen_read_is_retried_once_after_a_network_error(monkeypatch, quick):
    calls = []

    def flaky(tid, bbox):
        calls.append(1)
        if len(calls) == 1:
            raise OSError("connection reset")
        return fake_read(tid, bbox)

    monkeypatch.setattr(hansen, "read_window", flaky)
    assert hansen.analyse(shape(SQUARE), 30, 2020, 2025)["area_ha"] > 0 and len(calls) == 2


def test_hansen_gives_up_after_exactly_one_retry(monkeypatch, quick):
    calls = []

    def down(tid, bbox):
        calls.append(1)
        raise OSError("connection reset")

    monkeypatch.setattr(hansen, "read_window", down)
    with pytest.raises(hansen.HansenUnavailable):
        hansen.analyse(shape(SQUARE), 30, 2020, 2025)
    assert len(calls) == 2


def test_hung_hansen_gives_504_in_bounded_time_with_accurate_wording(monkeypatch, quick):
    monkeypatch.setattr(hansen, "read_window", hang)
    t0 = time.monotonic()
    r = client.post("/v1/check", json={"geometry": SQUARE, "recent_activity": False})
    assert time.monotonic() - t0 < 2.0
    assert r.status_code == 504 and r.headers["content-type"].startswith("application/json")
    j = r.json()
    assert j["error"]["code"] == "timeout"
    assert "smaller polygon" not in r.text and "too large" not in r.text
    assert "satellite data" in j["error"]["message"] and "try again" in j["error"]["hint"].lower()
    assert r.headers.get("retry-after")


def test_hansen_network_failure_is_502_upstream_unavailable(monkeypatch, quick):
    def down(tid, bbox):
        raise OSError("connection reset")

    monkeypatch.setattr(hansen, "read_window", down)
    r = client.post("/v1/check", json={"geometry": SQUARE, "recent_activity": False})
    assert r.status_code == 502 and r.json()["error"]["code"] == "upstream_unavailable"


# ---- the 504 wording ---------------------------------------------------------------------

def test_request_timeout_message_does_not_blame_the_polygon(monkeypatch):
    def slow(*a, **k):
        time.sleep(0.3)

    monkeypatch.setattr(hansen, "analyse", slow)
    monkeypatch.setattr(limits, "REQUEST_TIMEOUT_S", 0.05)
    r = client.post("/v1/check", json={"geometry": SQUARE, "recent_activity": False})
    assert r.status_code == 504
    assert "smaller polygon" not in r.text
    assert "try again" in r.json()["error"]["hint"].lower()
    assert r.headers.get("retry-after")
    from deforestation_engine.errors import ERROR_CODES
    assert "smaller polygon" not in ERROR_CODES["timeout"]
