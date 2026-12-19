import numpy as np
from deforestation_engine import hansen


def test_tile_id_matches_hansen_naming():
    assert hansen.tile_id(-10.2, -62.3) == "10S_070W"
    assert hansen.tile_id(9.0, 7.5) == "10N_000E"   # West Africa
    assert hansen.tile_id(12.0, 12.0) == "20N_010E"  # Lake Chad region
    assert hansen.tile_bounds("10S_070W") == (-70, -20, -60, -10)


def test_tiles_for_bbox_spanning_two_tiles():
    ids = hansen.tiles_for_bbox(9.9, 8.0, 10.1, 8.5)
    assert ids == ["10N_000E", "10N_010E"]


def test_summarize_two_periods():
    # 5 pixels in a row, each 1 ha. canopy >= 30 on the first four.
    tc = np.array([[80, 80, 80, 10, 80]])
    loss = np.array([[0, 5, 22, 3, 20]])  # lost 2005, 2022, 2020 (exactly the baseline year); pixel 4 has no forest
    mask = np.array([[True, True, True, True, True]])
    r = hansen.summarize(loss, tc, mask, np.array([1.0]), 30, 2020, 2025)
    assert r["area_ha"] == 5.0
    assert r["forest_ha_2000"] == 4.0
    assert r["loss_ha_by_year"] == {2005: 1.0, 2020: 1.0, 2022: 1.0}
    # forest AT the 2020 cut-off excludes losses up to and including 2020
    assert r["forest_ha_at_from_year"] == 2.0
    assert r["loss_ha_between"] == 1.0          # only the 2022 loss is after the cut-off


def test_summarize_respects_polygon_mask():
    tc = np.array([[80, 80]])
    loss = np.array([[22, 22]])
    mask = np.array([[True, False]])
    r = hansen.summarize(loss, tc, mask, np.array([1.0]), 30, 2020, 2025)
    assert r["loss_ha_between"] == 1.0


def test_layer_path_prefers_cache_then_falls_back_to_http(tmp_path, monkeypatch):
    monkeypatch.setattr(hansen, "HANSEN_CACHE", str(tmp_path))
    monkeypatch.setattr(hansen, "HANSEN_BASE", "https://example.test/h")
    monkeypatch.setattr(hansen, "HANSEN_NAME", "H")
    assert hansen.layer_path("lossyear", "10N_000E") == "https://example.test/h/H_lossyear_10N_000E.tif"
    (tmp_path / "H_lossyear_10N_000E.tif").write_bytes(b"x")
    assert hansen.layer_path("lossyear", "10N_000E") == str(tmp_path / "H_lossyear_10N_000E.tif")
    # other tile / layer still falls back
    assert hansen.layer_path("treecover2000", "10N_000E").startswith("https://")
