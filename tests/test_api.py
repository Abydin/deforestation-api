import numpy as np
from fastapi.testclient import TestClient
from rasterio.transform import from_origin

from deforestation_engine import hansen
from deforestation_engine.main import app
from webpage import page_source

client = TestClient(app)
SQUARE = {"type": "Polygon", "coordinates": [[[7.0, 6.0], [7.01, 6.0], [7.01, 6.01], [7.0, 6.01], [7.0, 6.0]]]}


def fake_read(tid, bbox):
    # 40x40 pixels, all forest, one loss year 2022 in the left half
    tc = np.full((40, 40), 90, dtype=np.uint8)
    loss = np.zeros((40, 40), dtype=np.uint8)
    loss[:, :20] = 22
    return loss, tc, from_origin(bbox[0], bbox[3], hansen.PIXEL_DEG, hansen.PIXEL_DEG)


def test_check_returns_two_period_numbers(monkeypatch):
    monkeypatch.setattr(hansen, "read_window", fake_read)
    r = client.post("/v1/check", json={"geometry": SQUARE, "from_year": 2020, "to_year": 2025})
    assert r.status_code == 200
    j = r.json()
    assert j["loss_ha_by_year"] == {"2022": j["loss_ha_between"]}
    assert 0.45 < j["loss_ha_between"] / j["forest_ha_at_from_year"] < 0.55
    assert "tree cover loss" in j["method"]["measures"]


def test_rejects_bad_years():
    r = client.post("/v1/check", json={"geometry": SQUARE, "from_year": 2025, "to_year": 2020})
    assert r.status_code == 422


def test_rejects_point_geometry():
    r = client.post("/v1/check", json={"geometry": {"type": "Point", "coordinates": [7, 6]}})
    assert r.status_code == 422


def test_rejects_huge_polygon():
    big = {"type": "Polygon", "coordinates": [[[0, 0], [5, 0], [5, 5], [0, 5], [0, 0]]]}
    assert client.post("/v1/check", json={"geometry": big}).status_code == 422


def test_cors_allows_browser_preflight():
    r = client.options(
        "/v1/check",
        headers={"Origin": "https://example.org", "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type"},
    )
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] in ("*", "https://example.org")


def test_web_page_is_served_with_attribution():
    r = client.get("/")
    assert r.status_code == 200
    assert "OpenStreetMap" in r.text and "/v1/check" in page_source()
    assert client.get("/health").json() == {"ok": True}
