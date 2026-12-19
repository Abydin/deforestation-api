import numpy as np
from fastapi.testclient import TestClient
from rasterio.transform import from_origin

from deforestation_engine import hansen, worldcover
from deforestation_engine.main import app

client = TestClient(app)
SQUARE = {"type": "Polygon", "coordinates": [[[7.0, 6.0], [7.01, 6.0], [7.01, 6.01], [7.0, 6.01], [7.0, 6.0]]]}


def test_tile_name_matches_esa_naming():
    assert worldcover.tile_name(8.0, 10.0) == "N06E009"
    assert worldcover.tile_name(6.0, 6.0) == "N06E006"
    assert worldcover.tile_name(-10.2, -62.3) == "S12W063"
    assert worldcover.tile_name(0.5, -0.5) == "N00W003"


def test_tiles_for_bbox_spans_tiles():
    assert worldcover.tiles_for_bbox(8.9, 6.1, 9.1, 6.2) == ["N06E006", "N06E009"]
    assert worldcover.tiles_for_bbox(9.0, 6.0, 9.5, 6.5) == ["N06E009"]  # edge exactly on tile corner


def test_summarize_blocks_and_agreement():
    # 1x4 Hansen pixels, 1 ha each. WorldCover 3x12 sub-pixels.
    tc = np.array([[80, 80, 80, 10]])
    loss = np.array([[0, 22, 22, 0]])
    mask = np.ones((1, 4), dtype=bool)
    wc = np.zeros((3, 12), dtype=np.uint8)
    wc[:, 0:3] = 10        # pixel 0: all trees
    wc[:, 3:6] = 10        # pixel 1: all trees (lost 2022)
    wc[0:2, 6:9] = 10      # pixel 2: 6 of 9 trees (majority, lost 2022)
    wc[0, 9:12] = 10       # pixel 3: 3 of 9 trees (minority), canopy too low in Hansen
    r = worldcover.summarize(loss, tc, wc, mask, np.array([1.0]), 30, 2025)
    assert abs(r["worldcover_forest_ha_2020"] - (1 + 1 + 6 / 9 + 3 / 9)) < 1e-9
    assert r["hansen_forest_ha_2020"] == 3.0
    assert r["both_forest_ha_2020"] == 3.0                      # pixels 0, 1, 2
    assert r["hansen_only_forest_ha_2020"] == 0.0
    assert r["worldcover_only_forest_ha_2020"] == 0.0           # pixel 3 is a WC minority
    assert r["loss_ha_after_2020_in_worldcover_forest"] == 2.0  # pixels 1 and 2


def test_summarize_block_orientation_regression():
    # Trees only in the top row of sub-pixels of every block: 3 of 9, so NOT forest by majority.
    # A wrong reshape (mixing neighbouring blocks) would pool them into a false majority.
    tc = np.full((2, 2), 80)
    loss = np.full((2, 2), 22)
    mask = np.ones((2, 2), dtype=bool)
    wc = np.zeros((6, 6), dtype=np.uint8)
    wc[0::3, :] = 10
    r = worldcover.summarize(loss, tc, wc, mask, np.array([1.0, 1.0]), 30, 2025)
    assert r["loss_ha_after_2020_in_worldcover_forest"] == 0.0
    assert r["worldcover_forest_ha_2020"] == 4 * 3 / 9


def test_api_baseline_with_fake_reader(monkeypatch):
    def fake_read(tid, bbox):
        tc = np.full((40, 40), 90, dtype=np.uint8)
        loss = np.zeros((40, 40), dtype=np.uint8)
        loss[:, :20] = 22
        return loss, tc, from_origin(bbox[0], bbox[3], hansen.PIXEL_DEG, hansen.PIXEL_DEG)

    monkeypatch.setattr(hansen, "read_window", fake_read)
    monkeypatch.setattr(worldcover, "read_classes", lambda x, y, r, c: np.full((r * 3, c * 3), 10, dtype=np.uint8))
    r = client.post("/v1/check", json={"geometry": SQUARE, "baseline": "worldcover2020"})
    assert r.status_code == 200
    wc = r.json()["worldcover2020"]
    assert wc["loss_ha_after_2020_in_worldcover_forest"] == r.json()["loss_ha_between"]
    assert "2020 snapshot" in wc["note"]["dataset"]
    # opting out leaves the block absent
    r2 = client.post("/v1/check", json={"geometry": SQUARE, "baseline": "none"})
    assert "worldcover2020" not in r2.json()


def test_baseline_needs_to_year_after_2020():
    r = client.post("/v1/check", json={"geometry": SQUARE, "from_year": 2010, "to_year": 2020, "baseline": "worldcover2020"})
    assert r.status_code == 422
