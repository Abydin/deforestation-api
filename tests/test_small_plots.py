"""Plots smaller than one 30 m Hansen pixel (and slivers) must give a result or a clear 4xx, never a 500.

Real Hansen reads are replaced by two small GeoTIFFs on the true Hansen grid (0.00025 degree pixels), so these tests
run the real rasterio window maths offline.
"""
import numpy as np
import pytest
import rasterio
from fastapi.testclient import TestClient
from rasterio.transform import from_origin
from shapely.geometry import Polygon, shape

from deforestation_engine import forest_typology, hansen, jrc, natural_forest, worldcover
from deforestation_engine.main import app

client = TestClient(app, raise_server_exceptions=False)
PX = hansen.PIXEL_DEG
ORIGIN = (3.9, 6.9)  # on the Hansen grid: 3.9 / 0.00025 and 6.9 / 0.00025 are whole numbers
SIZE = 800

# the two plots the owner drew near Ijebu-Ode, Nigeria (the first is ~25 m x 13 m, the second a ~7 m x 2 m sliver)
PLOT_A = {"type": "Polygon", "coordinates": [[[3.915097, 6.813963], [3.915097, 6.814077], [3.915326, 6.814077], [3.915326, 6.813963], [3.915097, 6.813963]]]}
PLOT_B = {"type": "Polygon", "coordinates": [[[3.915149, 6.81402], [3.915173, 6.81402], [3.91518, 6.814004], [3.915168, 6.814004], [3.915149, 6.81402]]]}


@pytest.fixture
def tiles(tmp_path, monkeypatch):
    loss = np.zeros((SIZE, SIZE), dtype=np.uint8)
    loss[:, SIZE // 2:] = 22
    tc = np.full((SIZE, SIZE), 90, dtype=np.uint8)
    paths = {}
    for name, arr in (("lossyear", loss), ("treecover2000", tc)):
        p = tmp_path / f"{name}.tif"
        with rasterio.open(p, "w", driver="GTiff", height=SIZE, width=SIZE, count=1, dtype="uint8", crs="EPSG:4326",
                           transform=from_origin(ORIGIN[0], ORIGIN[1], PX, PX)) as ds:
            ds.write(arr, 1)
        paths[name] = str(p)
    monkeypatch.setattr(hansen, "layer_path", lambda layer, tid: paths[layer])
    return paths


def _px_box(col, row, w, h, dx=0.0, dy=0.0):
    """A polygon w x h (in fractions of a pixel) whose upper-left is at pixel (col, row) plus a fractional offset."""
    x0 = ORIGIN[0] + (col + dx) * PX
    y1 = ORIGIN[1] - (row + dy) * PX
    return Polygon([(x0, y1 - h * PX), (x0 + w * PX, y1 - h * PX), (x0 + w * PX, y1), (x0, y1)])


CASES = {
    "owner_plot_a": shape(PLOT_A),
    "owner_plot_b_sliver": shape(PLOT_B),
    "inside_one_pixel_misses_centre": _px_box(100, 100, 0.2, 0.2, 0.1, 0.1),
    "covers_pixel_centre": _px_box(100, 100, 0.2, 0.2, 0.4, 0.4),
    "straddles_pixel_corner": _px_box(100, 100, 0.2, 0.2, 0.9, 0.9),
    "thin_horizontal_sliver": _px_box(100, 100, 0.9, 0.001, 0.05, 0.3),
    "thin_vertical_sliver": _px_box(100, 100, 0.001, 0.9, 0.3, 0.05),
    "on_pixel_boundary_exactly": _px_box(100, 100, 0.5, 0.5, 0.0, 0.0),
    "triangle": Polygon([(3.9 + 100.2 * PX, 6.9 - 100.2 * PX), (3.9 + 100.6 * PX, 6.9 - 100.2 * PX), (3.9 + 100.4 * PX, 6.9 - 100.7 * PX)]),
    "across_the_loss_edge": _px_box(SIZE // 2 - 1, 100, 0.3, 0.3, 0.9, 0.2),
    "tiny_multi_pixel": _px_box(200, 200, 2.5, 1.5, 0.3, 0.3),
}


@pytest.mark.parametrize("name", list(CASES))
def test_analyse_never_raises_and_area_matches_the_plot(tiles, name):
    geom = CASES[name]
    res = hansen.analyse(geom, 30, 2020, 2025)
    true_ha = geom.area * (hansen.M_PER_DEG ** 2) * np.cos(np.radians(geom.centroid.y)) / 1e4
    assert res["area_ha"] == pytest.approx(true_ha, rel=0.6 if geom.area > PX * PX else 0.01)  # over one pixel the mask samples pixel centres; under one pixel the area is the plot's own
    assert 0 <= res["forest_ha_2000"] <= res["area_ha"] * 1.0001
    assert res["loss_ha_between"] <= res["forest_ha_at_from_year"] + 1e-12


def test_sub_pixel_plot_reports_forest_from_the_pixel_it_touches(tiles):
    res = hansen.analyse(CASES["inside_one_pixel_misses_centre"], 30, 2020, 2025)
    assert res["area_ha"] > 0
    assert res["forest_ha_2000"] == pytest.approx(res["area_ha"])  # canopy is 90 everywhere
    assert res["sub_pixel_plot"] is True


def test_sub_pixel_plot_on_the_loss_side_counts_loss(tiles):
    res = hansen.analyse(_px_box(SIZE // 2 + 50, 100, 0.2, 0.2, 0.1, 0.1), 30, 2020, 2025)
    assert res["loss_ha_between"] == pytest.approx(res["area_ha"])


def test_ordinary_plot_is_not_flagged_sub_pixel(tiles):
    res = hansen.analyse(_px_box(100, 100, 10, 10), 30, 2020, 2025)
    assert "sub_pixel_plot" not in res


@pytest.mark.parametrize("name", list(CASES))
def test_every_layer_gets_a_valid_nonempty_window(tiles, monkeypatch, name):
    """WorldCover, JRC, Natural Forests and Forest Typology are all handed (origin, rows, cols) from the Hansen window."""
    seen = {}

    def wc(ox, oy, rows, cols):
        seen["wc"] = (rows, cols)
        return np.full((rows * 3, cols * 3), 10, dtype=np.uint8)

    def jr(ox, oy, rows, cols):
        seen["jrc"] = (rows, cols)
        return np.ones((rows, cols), dtype=np.float32), False

    def nf(ox, oy, rows, cols):
        seen["nf"] = (rows, cols)
        return np.ones((rows, cols), dtype=bool), np.zeros((rows, cols), dtype=bool), False

    monkeypatch.setattr(worldcover, "read_classes", wc)
    monkeypatch.setattr(jrc, "read_forest_fraction", jr)
    monkeypatch.setattr(natural_forest, "read_natural_fraction", nf)
    res = hansen.analyse(CASES[name], 30, 2020, 2025, baseline="worldcover2020", jrc_baseline=True, natural_forest=True)
    assert {"wc", "jrc", "nf"} <= set(seen)
    assert all(r >= 1 and c >= 1 for r, c in seen.values())
    assert "worldcover_error" not in res and "jrc_error" not in res and "natural_forest_error" not in res
    assert "worldcover" in res and "jrc" in res and "natural_forest" in res


def test_forest_typology_receives_a_valid_window(tiles, monkeypatch):
    seen = {}

    def fake_analyse(plan, loss, tc, mask, row_ha, *a):
        seen["shape"] = loss.shape
        assert mask.shape == loss.shape
        return {}, False

    monkeypatch.setattr(forest_typology, "analyse", fake_analyse)
    hansen.analyse(CASES["owner_plot_b_sliver"], 30, 2020, 2025, typology=object())
    assert min(seen["shape"]) >= 1


@pytest.mark.parametrize("body", [PLOT_A, PLOT_B])
def test_api_check_returns_json_for_owner_plots(tiles, body):
    r = client.post("/v1/check", json={"geometry": body, "from_year": 2020, "to_year": 2025, "min_canopy": 30,
                                       "natural_forest_baseline": False, "forest_typology_baseline": False, "recent_activity": False})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["area_ha"] > 0 and "summary" in j  # sub-pixel areas are not rounded away to 0.0
    assert j["sub_pixel_plot"] is True


def test_unexpected_exception_returns_json_error_in_the_usual_shape(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("secret internal detail /etc/passwd")

    monkeypatch.setattr(hansen, "analyse", boom)
    r = client.post("/v1/check", json={"geometry": PLOT_A, "recent_activity": False})
    assert r.status_code == 500
    assert r.headers["content-type"].startswith("application/json")
    j = r.json()
    assert j["error"]["code"] == "internal_error"
    assert j["error"]["message"] and j["error"]["hint"]
    assert j["detail"] == j["error"]["message"]
    assert "secret" not in r.text and "passwd" not in r.text and "RuntimeError" not in r.text


def test_web_client_turns_non_json_and_5xx_into_a_plain_message():
    """Runs readApi from web/app.js under node with fake responses; skipped when node is absent."""
    import json
    import os
    import re
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    src = open(os.path.join(os.path.dirname(__file__), "..", "web", "app.js"), encoding="utf-8").read()
    fn = re.search(r"async function readApi\(r\) \{.*?\n\}\n", src, re.S).group(0)
    script = fn + """
const mk = (status, body) => ({ status, ok: status < 400, json: async () => { if (body === null) throw new SyntaxError("Unexpected token 'I'"); return body; } });
(async () => {
  const out = [];
  for (const r of [mk(500, null), mk(502, null), mk(500, { error: { message: 'x' } }), mk(200, null), mk(422, { detail: 'bad' }), mk(200, { a: 1 })]) {
    try { out.push({ ok: await readApi(r) }); } catch (e) { out.push({ err: e.message }); }
  }
  console.log(JSON.stringify(out));
})();
"""
    res = json.loads(subprocess.run([node, "-e", script], capture_output=True, text=True, check=True).stdout)
    for i in (0, 1, 2, 3):
        assert "The server hit a problem checking this plot" in res[i]["err"]
        assert "try a slightly larger area" in res[i]["err"].lower()
        assert "Unexpected token" not in res[i]["err"]
    assert "HTTP 500" in res[0]["err"] and "HTTP 502" in res[1]["err"] and "HTTP 200" in res[3]["err"]
    assert res[4] == {"ok": {"detail": "bad"}}  # 4xx JSON passes through for the caller's own message
    assert res[5] == {"ok": {"a": 1}}
