from datetime import date

import numpy as np
import pytest
from fastapi.testclient import TestClient
from shapely.geometry import shape

from deforestation_engine import nasa
from deforestation_engine.main import app

client = TestClient(app)
SQUARE = {"type": "Polygon", "coordinates": [[[7.0, 6.0], [7.01, 6.0], [7.01, 6.01], [7.0, 6.01], [7.0, 6.0]]]}
CSV = (
    "latitude,longitude,bright_ti4,scan,track,acq_date,acq_time,satellite,instrument,confidence,version,bright_ti5,frp,daynight\n"
    "6.005,7.005,340.1,0.4,0.4,2026-12-10,1305,N21,VIIRS,n,2.0NRT,300.1,4.5,D\n"
    "6.5,7.5,340.1,0.4,0.4,2026-12-10,1305,N21,VIIRS,h,2.0NRT,300.1,9.0,D\n"
)


def test_parse_fires_keeps_only_points_inside_polygon():
    rows = nasa.parse_fires(CSV, shape(SQUARE))
    assert len(rows) == 1 and rows[0]["frp_mw"] == 4.5


def test_fires_endpoint_without_leaking_key(monkeypatch):
    monkeypatch.setattr(nasa, "fetch_firms_csv", lambda bbox, days, source=None: CSV)
    r = client.post("/v1/fires", json={"geometry": SQUARE, "days": 3})
    assert r.status_code == 200 and r.json()["count"] == 1


def test_fires_missing_key_is_503_not_leak(monkeypatch):
    monkeypatch.delenv("FIRMS_MAP_KEY", raising=False)
    monkeypatch.setattr(nasa, "_env_file_value", lambda n: None)
    r = client.post("/v1/fires", json={"geometry": SQUARE})
    assert r.status_code == 503


def test_fires_rejects_more_than_five_days():
    assert client.post("/v1/fires", json={"geometry": SQUARE, "days": 6}).status_code == 422


def test_firms_failure_message_has_no_key(monkeypatch):
    monkeypatch.setenv("FIRMS_MAP_KEY", "SECRETKEY123")
    monkeypatch.setattr(nasa.urllib.request, "urlopen", lambda *a, **k: (_ for _ in ()).throw(OSError("boom SECRETKEY123")))
    with pytest.raises(nasa.UpstreamError) as e:
        nasa.fetch_firms_csv((7, 6, 7.01, 6.01), 1)
    assert "SECRETKEY123" not in str(e.value) and e.value.__cause__ is None


def test_summarize_dist_window():
    today = date(2026, 12, 12)
    now = (today - nasa.DIST_EPOCH).days
    status = np.array([[0, 3, 3, 6]])
    dd = np.array([[0, now - 5, now - 80, now - 1]])
    mask = np.ones((1, 4), dtype=bool)
    s = nasa.summarize_dist(status, dd, mask, 30, today)
    assert abs(s["alert_ha_in_window"] - 2 * 0.09) < 1e-9
    assert abs(s["alert_ha_any_date"] - 3 * 0.09) < 1e-9


def test_dist_without_credentials_is_503_with_instructions(monkeypatch):
    monkeypatch.delenv("EARTHDATA_TOKEN", raising=False)
    monkeypatch.setattr(nasa, "_env_file_value", lambda name: None)  # a developer .env must not leak into the test
    monkeypatch.setattr(nasa.os.path, "expanduser", lambda p: "/nonexistent/.netrc")
    r = client.post("/v1/dist-alerts", json={"geometry": SQUARE})
    assert r.status_code == 503 and "EARTHDATA_TOKEN" in r.json()["detail"]


def test_dist_endpoint_with_fake_reader(monkeypatch):
    today = date.today()
    now = (today - nasa.DIST_EPOCH).days
    monkeypatch.setattr(nasa, "search_dist_granules", lambda bbox, days: [{"title": "G1", "tile": "T1"}])
    monkeypatch.setattr(nasa, "earthdata_env", lambda: {})

    def fake(g, geom):
        return np.array([[3, 0]]), np.array([[now - 2, 0]]), np.ones((1, 2), dtype=bool)

    real = nasa.dist_alerts
    monkeypatch.setattr(nasa, "dist_alerts", lambda geom, days: real(geom, days, reader=fake))
    r = client.post("/v1/dist-alerts", json={"geometry": SQUARE, "days": 10})
    assert r.status_code == 200
    assert r.json()["alert_ha_in_window"] == 0.09 and r.json()["granules"] == ["G1"]


def test_earthdata_token_builds_bearer_header(monkeypatch):
    monkeypatch.setenv("EARTHDATA_TOKEN", "tok")
    assert nasa.earthdata_env() == {"GDAL_HTTP_HEADERS": "Authorization: Bearer tok"}


def test_env_file_is_read_only_from_a_checkout(monkeypatch, tmp_path):
    root = tmp_path / "pkgroot"
    (root / "pkg").mkdir(parents=True)
    (root / ".env").write_text("FIRMS_MAP_KEY=from_file\n")
    monkeypatch.setattr(nasa, "__file__", str(root / "pkg" / "nasa.py"))
    assert nasa._env_file_value("FIRMS_MAP_KEY") is None  # no pyproject.toml beside the package: installed, site-packages is not ours
    (root / "pyproject.toml").write_text("")
    assert nasa._env_file_value("FIRMS_MAP_KEY") == "from_file"
