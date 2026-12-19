"""Natural Forests of the World 2020 check: overlap maths, UTM projection handling, threshold boundary, failure paths, opt-out,
env switch, wording, escaping. No network. Live reads of the real bucket are in test_natural_forest_live.py (NATURAL_FOREST_LIVE=1).
"""
import json
import pathlib
import random
import re

import numpy as np
import pytest
import rasterio
from fastapi.testclient import TestClient
from rasterio.transform import from_origin
from rasterio.warp import transform as warp_transform

from deforestation_engine import agent_tools as tools
from deforestation_engine import batch, hansen, main, report
from deforestation_engine import natural_forest as nf
from deforestation_engine.main import app
from webpage import page_source
from deforestation_engine.summary import CAVEAT, summarize_check
from test_api import SQUARE, fake_read
from test_summary import BANNED

client = TestClient(app)
ONES = np.ones((1, 4), dtype=bool)
REAL_READ = nf.read_natural_fraction  # conftest replaces the module attribute for every test
HANSEN_PX = 0.00025


def reads(natural, no_data=0.0, decimated=False):
    """A fake read: constant fractions on the Hansen grid."""
    return lambda x, y, r, c: (np.full((r, c), natural, dtype=np.float32), np.full((r, c), no_data, dtype=np.float32), decimated)


# ---- overlap maths ------------------------------------------------------------------------

def test_summarize_overlap_loss_split_and_no_data_class():
    # 5 Hansen pixels of 1 ha. p0 forest in both; p1 forest in both, lost 2022; p2 Hansen forest but only 4 of 9 natural sub-pixels
    # (a minority: NOT natural); p3 natural forest where Hansen canopy is too low; p4 Hansen forest, the map has no data there.
    tc = np.array([[80, 80, 80, 10, 80]])
    loss = np.array([[0, 22, 22, 0, 22]])
    natural = np.array([[1.0, 1.0, 4 / 9, 1.0, 0.0]], dtype=np.float32)
    no_data = np.array([[0.0, 0.0, 0.0, 0.0, 1.0]], dtype=np.float32)
    r = nf.summarize(loss, tc, natural, no_data, np.ones((1, 5), dtype=bool), np.array([1.0]), 30, 2025)
    assert r["hansen_forest_ha_2020"] == 4.0
    assert abs(r["natural_forest_ha_2020"] - (1 + 1 + 4 / 9 + 1)) < 1e-6   # exact fraction, not the majority count
    assert r["both_forest_ha_2020"] == 2.0                                  # p0, p1
    assert r["hansen_forest_not_natural_ha_2020"] == 1.0                    # p2 only: mapped, below the majority
    assert r["hansen_forest_no_data_ha_2020"] == 1.0                        # p4: a gap is NOT "not natural"
    assert r["natural_only_forest_ha_2020"] == 1.0                          # p3
    assert r["no_data_ha"] == 1.0
    assert r["loss_ha_after_2020_on_natural_forest"] == 1.0                 # p1
    assert r["loss_ha_after_2020_outside_natural_forest"] == 2.0            # p2 and p4
    # identities the reader relies on
    assert r["loss_ha_after_2020_on_natural_forest"] + r["loss_ha_after_2020_outside_natural_forest"] == 3.0
    assert r["both_forest_ha_2020"] + r["hansen_forest_not_natural_ha_2020"] + r["hansen_forest_no_data_ha_2020"] == r["hansen_forest_ha_2020"]


def test_majority_is_five_of_nine_inclusive():
    tc, loss, mask = np.full((1, 2), 80), np.full((1, 2), 22), np.ones((1, 2), dtype=bool)
    natural = np.array([[5 / 9, 4 / 9]], dtype=np.float32)
    r = nf.summarize(loss, tc, natural, np.zeros((1, 2), dtype=np.float32), mask, np.array([1.0]), 30, 2025)
    assert r["loss_ha_after_2020_on_natural_forest"] == 1.0 and r["loss_ha_after_2020_outside_natural_forest"] == 1.0
    assert r["hansen_forest_not_natural_ha_2020"] == 1.0


def test_natural_pixel_with_some_no_data_is_still_natural_and_a_no_data_majority_is_a_gap():
    tc, loss, mask = np.full((1, 2), 80), np.zeros((1, 2), dtype=int), np.ones((1, 2), dtype=bool)
    natural = np.array([[5 / 9, 0.0]], dtype=np.float32)
    no_data = np.array([[4 / 9, 5 / 9]], dtype=np.float32)
    r = nf.summarize(loss, tc, natural, no_data, mask, np.array([1.0]), 30, 2025)
    assert r["both_forest_ha_2020"] == 1.0 and r["hansen_forest_no_data_ha_2020"] == 1.0 and r["hansen_forest_not_natural_ha_2020"] == 0.0


def test_loss_in_2020_or_earlier_and_after_to_year_is_not_counted_after_2020():
    tc, mask = np.full((1, 3), 80), np.ones((1, 3), dtype=bool)
    loss = np.array([[20, 21, 25]])  # 2020, 2021, 2025
    ones = np.ones((1, 3), dtype=np.float32)
    r = nf.summarize(loss, tc, ones, np.zeros((1, 3), dtype=np.float32), mask, np.array([1.0]), 30, 2023)
    assert r["loss_ha_after_2020_on_natural_forest"] == 1.0   # only 2021
    assert r["hansen_forest_ha_2020"] == 2.0                  # a pixel lost in 2020 is not forest at 2020


def test_pixels_outside_polygon_never_count():
    tc, loss = np.full((1, 2), 80), np.full((1, 2), 22)
    mask = np.array([[True, False]])
    one = np.ones((1, 2), dtype=np.float32)
    r = nf.summarize(loss, tc, one, np.zeros((1, 2), dtype=np.float32), mask, np.array([2.0]), 30, 2025)
    assert r["natural_forest_ha_2020"] == 2.0 and r["loss_ha_after_2020_on_natural_forest"] == 2.0 and r["no_data_ha"] == 0.0


# ---- reading real UTM rasters: projection, orientation, threshold ---------------------------------

ZONE, BAND, LON, LAT = 32, "N", 7.0, 6.0  # zone 32 has its central meridian at 9E, so lon/lat lines are tilted against the UTM grid


@pytest.fixture
def utm_tile(tmp_path, monkeypatch):
    """A 2000 x 2000 pixel (20 km) UTM tile around (LON, LAT), registered in a one-tile index. Returns make(arr) and the geometry."""
    x, y = warp_transform("EPSG:4326", "EPSG:32632", [LON], [LAT])
    x0, y0 = round(x[0] / 10) * 10 - 10000, round(y[0] / 10) * 10 + 10000  # upper left corner
    monkeypatch.setattr(nf, "BASE", str(tmp_path))
    monkeypatch.setattr(nf, "_INDEX", {f"{ZONE}{BAND}": {"x": [[x0, x0 + 20000]] + [None] * 9, "y": [[y0, y0 - 20000]] + [None] * 9, "tiles": {(0, 0)}}})

    def make(arr, name=None, corner=(x0, y0)):
        with rasterio.open(str(tmp_path / (name or nf.tile_name(ZONE, BAND, 0, 0))), "w", driver="GTiff", height=arr.shape[0], width=arr.shape[1], count=1,
                           dtype="uint8", crs="EPSG:32632", transform=from_origin(corner[0], corner[1], 10, 10), nodata=255) as ds:
            ds.write(arr, 1)

    return make, x0, y0


def window(n=20):
    """Upper-left corner on the Hansen grid of an n x n Hansen pixel window centred on (LON, LAT), the middle of the test tile."""
    return round((LON - n * HANSEN_PX / 2) / HANSEN_PX) * HANSEN_PX, round((LAT + n * HANSEN_PX / 2) / HANSEN_PX) * HANSEN_PX, n


def square(n):
    ox, oy, _ = window(n)
    return ox, oy, n, n


def expected_value(tile_value_at, x0, y0, ox, oy, rows, cols):
    """Independent expectation: for every 1/12000 degree sub-pixel centre, project to UTM and look the tile value up."""
    sub = HANSEN_PX / 3
    lons = ox + (np.arange(cols * 3) + 0.5) * sub
    lats = oy - (np.arange(rows * 3) + 0.5) * sub
    gx, gy = np.meshgrid(lons, lats)
    ux, uy = warp_transform("EPSG:4326", "EPSG:32632", gx.ravel().tolist(), gy.ravel().tolist())
    ux, uy = np.array(ux).reshape(gx.shape), np.array(uy).reshape(gx.shape)
    return tile_value_at(ux - x0, y0 - uy)  # metres east and south of the tile's upper left corner


def test_read_projects_utm_to_the_hansen_grid_without_swapping_axes(utm_tile):
    make, x0, y0 = utm_tile
    arr = np.zeros((2000, 2000), dtype=np.uint8)
    cols, rows_ = np.meshgrid(np.arange(2000), np.arange(2000))
    arr[(cols < 1000) & (rows_ >= 1000)] = 200     # natural only in the south-west quadrant, split on UTM axes not on lon/lat lines
    make(arr)
    ox, oy, n = window(40)
    nat, nod, dec = REAL_READ(ox, oy, n, n)
    assert dec is False and nat.shape == (n, n) and nat.dtype == np.float32 and nod.max() == 0.0
    exp = expected_value(lambda east, south: ((east < 10000) & (south >= 10000)).astype(float), x0, y0, ox, oy, n, n)
    exp_frac = exp.reshape(n, 3, n, 3).mean(axis=(1, 3))
    assert 0.1 < exp_frac.mean() < 0.9, "the test window must straddle the split or it proves nothing"
    assert np.abs(nat - exp_frac).max() <= 3 / 9 + 1e-6      # only a few sub-pixels on the seam may differ
    assert (np.abs(nat - exp_frac) > 1e-6).mean() < 0.06     # and only along the seam, not across the window
    assert abs(nat.mean() - exp_frac.mean()) < 0.01


def test_a_naive_lon_lat_reading_would_fail_this_test(utm_tile):
    # The grid convergence at this site tilts UTM north by about 0.2 degrees against true north: over a 600 pixel (17 km) window the
    # vertical UTM seam drifts by about 2 Hansen pixels from top to bottom. The read has to follow that tilt, so a shift is not enough.
    make, x0, y0 = utm_tile
    arr = np.zeros((2000, 2000), dtype=np.uint8)
    arr[:, 1000:] = 200  # everything east of the vertical UTM line 10 km from the tile edge
    make(arr)
    ox, oy, n = window(600)
    nat, _, _ = REAL_READ(ox, oy, n, n)
    exp = expected_value(lambda east, south: (east >= 10000).astype(float), x0, y0, ox, oy, n, n).reshape(n, 3, n, 3).mean(axis=(1, 3))
    # the seam column differs by row because the UTM line is tilted on the lon/lat grid; the read must follow the tilt
    seam_read = [int(np.argmax(nat[r] > 0.5)) for r in (0, n - 1)]
    seam_exp = [int(np.argmax(exp[r] > 0.5)) for r in (0, n - 1)]
    assert seam_read == seam_exp and abs(seam_exp[0] - seam_exp[1]) >= 1, "tilt must be visible in the expectation"
    assert (np.abs(nat - exp) > 1e-6).mean() < 0.02


@pytest.mark.parametrize("value,natural", [(0, False), (129, False), (130, True), (131, True), (250, True)])
def test_threshold_boundary_is_probability_052(utm_tile, value, natural):
    make, *_ = utm_tile
    make(np.full((2000, 2000), value, dtype=np.uint8))
    nat, nod, _ = REAL_READ(*square(8))
    assert nod.max() == 0.0
    assert (nat.min() == 1.0) if natural else (nat.max() == 0.0)
    assert nf.THRESHOLD == 0.52 and nf.THRESHOLD_VALUE == 130 and nf.THRESHOLD_VALUE / nf.SCALE == 0.52


@pytest.mark.parametrize("value,natural", [(129, False), (130, True)])
def test_threshold_boundary_also_holds_on_the_decimated_path(utm_tile, monkeypatch, value, natural):
    make, *_ = utm_tile
    make(np.full((2000, 2000), value, dtype=np.uint8))
    monkeypatch.setattr(nf, "FULL_RES_MAX_HANSEN_PX", 10)
    nat, nod, dec = REAL_READ(*square(8))
    assert dec is True and nod.max() == 0.0
    assert (nat.min() == 1.0) if natural else (nat.max() == 0.0)


@pytest.mark.parametrize("value", [251, 255])
def test_nodata_and_out_of_range_values_are_no_data_never_natural(utm_tile, value):
    make, *_ = utm_tile
    make(np.full((2000, 2000), value, dtype=np.uint8))
    nat, nod, _ = REAL_READ(*square(8))
    assert nat.max() == 0.0 and nod.min() == 1.0


def test_window_with_no_tile_is_all_no_data_not_an_error(utm_tile):
    make, *_ = utm_tile
    make(np.full((2000, 2000), 200, dtype=np.uint8))
    nat, nod, dec = REAL_READ(-60.0, -10.0, 6, 6)  # far from the only tile in the index
    assert nat.max() == 0.0 and nod.min() == 1.0 and dec is False


def test_window_half_off_the_tile_is_no_data_on_the_missing_side(utm_tile):
    make, x0, y0 = utm_tile
    make(np.full((2000, 2000), 200, dtype=np.uint8))
    # shrink what the file covers to its western half; the east of the window has no pixels
    make(np.full((2000, 1000), 200, dtype=np.uint8))
    ox, oy, n = window(160)
    nat, nod, _ = REAL_READ(ox, oy, n, n)
    assert np.allclose(nat + nod, 1.0, atol=1e-6)            # every sub-pixel is natural or no data, none "not natural"
    assert nat[:, :4].min() == 1.0 and nod[:, -4:].min() == 1.0 and 0.2 < nod.mean() < 0.8


def test_overlapping_tiles_first_tile_with_data_wins_and_gaps_are_filled(tmp_path, monkeypatch):
    x, y = warp_transform("EPSG:4326", "EPSG:32632", [LON], [LAT])
    x0, y0 = round(x[0] / 10) * 10 - 10000, round(y[0] / 10) * 10 + 10000
    monkeypatch.setattr(nf, "BASE", str(tmp_path))
    g = {"x": [[x0, x0 + 20000], [x0 + 4000, x0 + 24000]] + [None] * 8, "y": [[y0, y0 - 20000]] + [None] * 9, "tiles": {(0, 0), (0, 1)}}
    monkeypatch.setattr(nf, "_INDEX", {f"{ZONE}{BAND}": g})
    # tile (0,0) is natural but has a no-data stripe; tile (0,1) is declared to start 4 km inside it with 20 (not natural) everywhere
    a = np.full((2000, 2000), 200, dtype=np.uint8)
    a[:, 950:1050] = 255
    b = np.full((2000, 2000), 20, dtype=np.uint8)
    for name, arr, corner in ((nf.tile_name(ZONE, BAND, 0, 0), a, (x0, y0)), (nf.tile_name(ZONE, BAND, 0, 1), b, (x0 + 4000, y0))):
        with rasterio.open(str(tmp_path / name), "w", driver="GTiff", height=2000, width=2000, count=1, dtype="uint8", crs="EPSG:32632",
                           transform=from_origin(corner[0], corner[1], 10, 10), nodata=255) as ds:
            ds.write(arr, 1)
    ox, oy, n = window(160)
    nat, nod, _ = REAL_READ(ox, oy, n, n)
    assert nod.max() == 0.0                                   # the stripe is covered by the second tile
    assert nat.min() == 0.0 and nat.max() == 1.0              # natural where only tile one has data, 20 (not natural) where it is the fallback
    assert 0.0 < nat.mean() < 1.0


def test_large_window_uses_decimated_overview_read(utm_tile, monkeypatch):
    make, *_ = utm_tile
    arr = np.zeros((2000, 2000), dtype=np.uint8)
    arr[:, :1000] = 200  # west half natural
    make(arr)
    monkeypatch.setattr(nf, "FULL_RES_MAX_HANSEN_PX", 10)
    ox, oy, n = window(40)
    nat, nod, dec = REAL_READ(ox, oy, n, n)
    assert dec is True and nat.shape == (n, n) and nat.dtype == np.float32 and nod.dtype == np.float32
    assert set(np.unique(nat)) <= {0.0, 1.0} and nod.max() == 0.0
    exp = expected_value(lambda east, south: (east < 10000).astype(float), *utm_tile[1:], ox, oy, n, n).reshape(n, 3, n, 3).mean(axis=(1, 3))
    assert abs(nat.mean() - exp.mean()) < 0.1                 # approximate by design, but the same landscape


def test_unreadable_tile_raises_unavailable_never_a_zero_map(utm_tile):
    # the index says the tile exists, but it is not there: that is a fault, not "no natural forest"
    with pytest.raises(nf.NaturalForestUnavailable) as e:
        REAL_READ(*square(8))
    assert "could not be read" in str(e.value) and "raster_" not in str(e.value) and "/" not in str(e.value)


def test_missing_or_corrupt_index_raises_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr(nf, "_INDEX", None)
    monkeypatch.setattr(nf, "INDEX_PATH", tmp_path / "nope.json")
    with pytest.raises(nf.NaturalForestUnavailable) as e:
        REAL_READ(7.0, 6.0, 4, 4)
    assert str(tmp_path) not in str(e.value)
    (tmp_path / "bad.json").write_text("{not json")
    monkeypatch.setattr(nf, "INDEX_PATH", tmp_path / "bad.json")
    with pytest.raises(nf.NaturalForestUnavailable):
        REAL_READ(7.0, 6.0, 4, 4)


# ---- the committed tile index ----------------------------------------------------------------

def test_index_round_trips_for_random_tiles():
    """Every sampled tile must be found from a point at its own centre (so a plot is never matched to the wrong file)."""
    idx = nf.load_index()
    rng = random.Random(7)
    keys = sorted(idx)
    checked = 0
    while checked < 120:
        key = rng.choice(keys)
        zone, band = int(key[:-1]), key[-1]
        g = idx[key]
        i, j = rng.choice(sorted(g["tiles"]))
        cx, cy = sum(g["x"][j]) / 2, sum(g["y"][i]) / 2
        lon, lat = warp_transform(f"EPSG:{nf.tile_epsg(zone, band)}", "EPSG:4326", [cx], [cy])
        lon, lat = lon[0], lat[0]
        if not (-180 < lon < 180 and -80 < lat < 80):
            continue
        names = [n for n, _ in nf.tiles_for_bbox(lon - 1e-4, lat - 1e-4, lon + 1e-4, lat + 1e-4)]
        assert nf.tile_name(zone, band, i, j) in names, (key, i, j, lon, lat, names)
        checked += 1


def test_index_matches_the_published_size_and_naming():
    raw = json.loads(nf.INDEX_PATH.read_text())
    assert raw["tile_count"] == 37166 and raw["source"] == "gs://forest_typology/natural_forest_2020_v1_0"
    idx = nf.load_index()
    assert sum(len(g["tiles"]) for g in idx.values()) == 37166 and len(idx) == 613
    assert nf.tile_name(10, "S", 0, 3) == "raster_10S_10_0_3.tif" and nf.tile_epsg(10, "S") == 32610 and nf.tile_epsg(10, "J") == 32710
    # a header read of the real tile gave these edges (verified live when the index was built)
    g = idx["10S"]
    assert g["x"][3] == [384000.0, 440320.0] and g["y"][0] == [4433920.0, 4346880.0]


def test_known_places_map_to_the_expected_tiles():
    assert nf.tiles_for_bbox(-62.80, -10.14, -62.75, -10.09) == [("raster_20L_10_2_5.tif", 32720)]   # Rondonia, Brazil
    assert nf.tiles_for_bbox(-2.20, 6.15, -2.15, 6.20) == [("raster_30N_10_2_6.tif", 32630)]          # Ghana, a cocoa belt
    assert nf.tiles_for_bbox(101.80, 0.50, 101.85, 0.55) == [("raster_47N_10_9_9.tif", 32647)]         # Riau, Sumatra
    assert nf.tiles_for_bbox(0.0, -75.0, 0.1, -74.9) == []                                            # Antarctica: no tile, not an error


# ---- operator switch ---------------------------------------------------------------------------

@pytest.mark.parametrize("value,on", [(None, True), ("true", True), ("1", True), ("yes", True), ("false", False), ("False", False), ("0", False), ("off", False), ("no", False), ("", False)])
def test_env_switch(monkeypatch, value, on):
    if value is None:
        monkeypatch.delenv("NATURAL_FOREST_ENABLED", raising=False)
    else:
        monkeypatch.setenv("NATURAL_FOREST_ENABLED", value)
    assert nf.enabled() is on


# ---- /v1/check ---------------------------------------------------------------------------

@pytest.fixture
def hansen_fake(monkeypatch):
    monkeypatch.setattr(hansen, "read_window", fake_read)


def check(**kw):
    return client.post("/v1/check", json={"geometry": SQUARE, "baseline": "none", "jrc_baseline": False, "recent_activity": False, **kw})


def test_default_check_has_the_block_with_attribution_threshold_and_unresolved_licence(monkeypatch, hansen_fake):
    monkeypatch.setattr(nf, "read_natural_fraction", reads(1.0))
    j = check().json()
    b = j["natural_forest_2020"]
    assert b["available"] is True and b["threshold"] == 0.52 and b["decimated_read"] is False
    assert b["loss_ha_after_2020_on_natural_forest"] == j["loss_ha_between"] and b["loss_ha_after_2020_outside_natural_forest"] == 0
    assert b["hansen_forest_not_natural_ha_2020"] == 0 and b["hansen_forest_not_natural_pct"] == 0.0
    assert b["attribution"].startswith("This dataset is produced by Google") and "doi:10.1038/s41597-025-06097-z" in b["attribution"]
    assert b["licence_status"] == "unresolved" and "Licence terms unresolved, see DATA-LICENCES.md" in b["attribution"]
    assert "shaded tree crops" in b["note"]["known_issues"] and "cocoa" in b["note"]["known_issues"] and "92 percent" in b["note"]["known_issues"]
    assert "not legal proof" in b["note"]["not_legal_proof"] and "not an EUDR forest definition" in b["note"]["not_legal_proof"]
    assert "0.52" in j["method"]["natural_forest"] and "unresolved" in j["method"]["natural_forest"] and "worldcover2020" not in j
    assert not re.search(r"CC[- ]BY|Creative Commons", json.dumps(b), re.I), "the licence must never be claimed in product output"


def test_check_with_all_extras_in_one_response_keeps_blocks_independent(monkeypatch, hansen_fake):
    from deforestation_engine import jrc

    monkeypatch.setattr(jrc, "read_forest_fraction", lambda x, y, r, c: (np.ones((r, c), dtype=np.float32), False))
    monkeypatch.setattr(nf, "read_natural_fraction", reads(0.0))
    j = check(jrc_baseline=True).json()
    assert j["jrc_gfc2020"]["available"] and j["natural_forest_2020"]["available"]
    assert j["jrc_gfc2020"]["jrc_forest_ha_2020"] > 0 and j["natural_forest_2020"]["natural_forest_ha_2020"] == 0


def test_plantation_case_hansen_forest_the_map_does_not_call_natural(monkeypatch, hansen_fake):
    monkeypatch.setattr(nf, "read_natural_fraction", reads(0.0))
    b = check().json()["natural_forest_2020"]
    assert b["natural_forest_ha_2020"] == 0 and b["hansen_forest_not_natural_ha_2020"] == b["hansen_forest_ha_2020"] > 0
    assert b["hansen_forest_not_natural_pct"] == 100.0 and b["loss_ha_after_2020_on_natural_forest"] == 0 and b["loss_ha_after_2020_outside_natural_forest"] > 0


def test_no_data_is_reported_and_never_called_not_natural(monkeypatch, hansen_fake):
    monkeypatch.setattr(nf, "read_natural_fraction", reads(0.0, no_data=1.0))
    b = check().json()["natural_forest_2020"]
    assert b["hansen_forest_not_natural_ha_2020"] == 0 and b["hansen_forest_no_data_ha_2020"] == b["hansen_forest_ha_2020"] > 0
    assert b["no_data_ha"] > 0 and b["hansen_forest_not_natural_pct"] == 0.0


def test_opt_out_skips_the_block_and_never_reads(monkeypatch, hansen_fake):
    calls = []

    def spy(x, y, r, c):
        calls.append(1)
        return np.ones((r, c), dtype=np.float32), np.zeros((r, c), dtype=np.float32), False

    monkeypatch.setattr(nf, "read_natural_fraction", spy)
    j = check(natural_forest_baseline=False).json()
    assert calls == [] and "natural_forest_2020" not in j and "Natural Forests" not in j["summary"]
    assert check().json()["natural_forest_2020"]["available"] is True and calls  # and the same spy is hit when it is on


def test_env_switch_off_reports_unavailable_with_the_reason_and_never_reads(monkeypatch, hansen_fake):
    calls = []

    def spy(x, y, r, c):
        calls.append(1)
        return np.ones((r, c), dtype=np.float32), np.zeros((r, c), dtype=np.float32), False

    monkeypatch.setattr(nf, "read_natural_fraction", spy)
    monkeypatch.setenv("NATURAL_FOREST_ENABLED", "false")
    j = check().json()
    b = j["natural_forest_2020"]
    assert calls == [] and b["available"] is False and "NATURAL_FOREST_ENABLED" in b["reason"] and "DATA-LICENCES.md" in b["reason"]
    assert j["loss_ha_between"] > 0 and "not available" in j["summary"] and j["summary"].endswith(CAVEAT)
    assert check(natural_forest_baseline=False).json().get("natural_forest_2020") is None   # an explicit opt-out still wins
    monkeypatch.delenv("NATURAL_FOREST_ENABLED")
    assert check().json()["natural_forest_2020"]["available"] is True and calls          # flipped back on at runtime, no restart


def test_read_failure_is_a_soft_unavailable_and_hansen_survives(hansen_fake):
    r = check()  # conftest: the read is down
    assert r.status_code == 200
    j = r.json()
    b = j["natural_forest_2020"]
    assert b["available"] is False and "blocked in tests" in b["reason"] and b["attribution"].startswith("This dataset is produced by Google")
    assert j["loss_ha_between"] > 0 and "natural_forest_ha_2020" not in b
    assert "not available" in j["summary"] and j["summary"].endswith(CAVEAT)


def test_unexpected_error_in_the_read_is_also_soft(monkeypatch, hansen_fake):
    def weird(*a, **k):
        raise ValueError("secret internal path /etc/x")

    monkeypatch.setattr(nf, "read_natural_fraction", weird)
    j = check().json()
    assert j["natural_forest_2020"]["available"] is False and "ValueError" in j["natural_forest_2020"]["reason"]
    assert "/etc/x" not in json.dumps(j)


def test_skipped_when_to_year_is_not_after_2020(monkeypatch, hansen_fake):
    monkeypatch.setattr(nf, "read_natural_fraction", reads(1.0))
    b = check(from_year=2010, to_year=2020).json()["natural_forest_2020"]
    assert b["available"] is False and "to_year" in b["reason"]


def test_decimated_flag_reaches_the_response(monkeypatch, hansen_fake):
    monkeypatch.setattr(nf, "read_natural_fraction", reads(1.0, decimated=True))
    assert check().json()["natural_forest_2020"]["decimated_read"] is True


def test_combine_drops_partial_sums_when_one_tile_fails():
    ok = {"area_ha": 1, "forest_ha_2000": 1, "forest_ha_at_from_year": 1, "loss_ha_between": 0, "loss_ha_by_year": {}, "natural_forest": {"natural_forest_ha_2020": 1.0}, "natural_forest_decimated": False}
    bad = {**ok, "natural_forest_error": "Natural Forests of the World map could not be read"}
    del bad["natural_forest"]
    out = hansen.combine([ok, bad])
    assert out["natural_forest_error"] and "natural_forest" not in out
    assert hansen.combine([ok, ok])["natural_forest"]["natural_forest_ha_2020"] == 2.0


def test_batch_and_report_options_default_on_and_opt_out_per_plot(monkeypatch, hansen_fake):
    monkeypatch.setattr(nf, "read_natural_fraction", reads(1.0))
    body = {"csv": "a,6.0,7.0,100\nb,6.1,7.1,100", "baseline": "none", "jrc_baseline": False, "recent_activity": False}
    j = client.post("/v1/check-batch", json=body).json()
    assert all(p["result"]["natural_forest_2020"]["available"] for p in j["plots"]) and j["summary"]["plots_natural_forest_available"] == 2
    j = client.post("/v1/check-batch", json={**body, "natural_forest_baseline": False}).json()
    assert all("natural_forest_2020" not in p["result"] for p in j["plots"]) and j["options"]["natural_forest_baseline"] is False


# ---- summary wording ---------------------------------------------------------------------

def nf_result(kind):
    out = {"from_year": 2020, "to_year": 2025, "min_canopy": 30, "area_ha": 12.0, "forest_ha_at_from_year": 10.0, "loss_ha_between": 1.5,
           "datasets_disagree": None, "recent_activity": {"requested": False}}
    base = {"available": True, "natural_forest_ha_2020": 6.0, "hansen_forest_ha_2020": 10.0, "both_forest_ha_2020": 6.0,
            "hansen_forest_not_natural_ha_2020": 4.0, "loss_ha_after_2020_on_natural_forest": 0.9}
    if kind == "ok":
        out["natural_forest_2020"] = base
    elif kind == "no_hansen_forest":
        out["natural_forest_2020"] = {**base, "hansen_forest_ha_2020": 0.0, "both_forest_ha_2020": 0.0, "hansen_forest_not_natural_ha_2020": 0.0}
    elif kind == "down":
        out["natural_forest_2020"] = {"available": False, "reason": "Natural Forests of the World map could not be read"}
    return out


@pytest.mark.parametrize("kind", ["ok", "no_hansen_forest", "down", None])
def test_summary_never_overclaims_and_keeps_the_eudr_caveat_last(kind):
    s = summarize_check(nf_result(kind))
    for pat in BANNED:
        assert not re.search(pat, s, re.I), (pat, s)
    assert s.endswith(CAVEAT) and "EUDR" in CAVEAT
    if kind in ("ok", "no_hansen_forest"):
        assert "Natural Forests of the World 2020" in s and "model estimate" in s and "not legal proof" in s and "accuracy varies by region" in s
        assert "plantation" in s or kind == "no_hansen_forest"
    if kind == "down":
        assert "not available" in s
    if kind is None:
        assert "Natural Forests" not in s


def test_summary_mentions_the_map_in_one_sentence_and_never_says_plantation_as_fact():
    s = summarize_check(nf_result("ok"))
    sentence = [x for x in s.split(". ") if "Natural Forests" in x]
    assert len(sentence) == 1 and s.count("Natural Forests") == 1 and len(sentence[0]) < 560
    assert "possibly plantation" in s and not re.search(r"\bis (a )?plantation\b|\bare plantations?\b", s)


# ---- batch -------------------------------------------------------------------------------

def test_batch_summary_counts_natural_forest_plots():
    def item(not_nat, on, avail=True):
        n = {"available": True, "hansen_forest_not_natural_ha_2020": not_nat, "loss_ha_after_2020_on_natural_forest": on} if avail else {"available": False}
        return {"ok": True, "result": {"loss_ha_between": 1.0, "area_ha": 2.0, "datasets_disagree": None, "natural_forest_2020": n}}

    t = batch.summarize([item(0.5, 0.2), item(0.0, 0.0), item(0, 0, avail=False)])
    assert t["plots_natural_forest_available"] == 2 and t["plots_hansen_forest_not_natural"] == 1 and t["plots_loss_on_natural_forest"] == 1
    text = batch.summary_text(t, 2020, 2025)
    assert "available for 2 plots" in text and "not a finding of plantation" in text and "not legal proof" in text and text.endswith(CAVEAT)
    for pat in BANNED:
        assert not re.search(pat, text, re.I)
    plain = batch.summary_text(batch.summarize([{"ok": True, "result": {"loss_ha_between": 1.0, "area_ha": 2.0, "datasets_disagree": None}}]), 2020, 2025)
    assert "Natural Forests" not in plain


# ---- report ------------------------------------------------------------------------------

HOSTILE = '<script>alert(1)</script>"><img src=x onerror=alert(2)>'


def hostile_report(**block):
    note = {k: HOSTILE for k in ("known_issues", "not_legal_proof")}
    j = {"available": True, "natural_forest_ha_2020": 1.0, "hansen_forest_ha_2020": 2.0, "both_forest_ha_2020": 1.0, "hansen_forest_not_natural_ha_2020": 1.0,
         "hansen_forest_not_natural_pct": 50.0, "hansen_forest_no_data_ha_2020": 0.0, "natural_only_forest_ha_2020": 0.0, "no_data_ha": 0.0,
         "loss_ha_after_2020_on_natural_forest": 0.5, "loss_ha_after_2020_outside_natural_forest": 0.1, "threshold": HOSTILE,
         "attribution": HOSTILE, "decimated_read": True, "note": note, **block}
    res = {"summary": HOSTILE, "from_year": 2020, "to_year": 2025, "min_canopy": 30, "area_ha": 3.0, "forest_ha_2000": 3.0, "forest_ha_at_from_year": 3.0,
           "loss_ha_between": 0.6, "loss_ha_by_year": {"2022": 0.6}, "datasets_disagree": None, "disagreement_note": None,
           "recent_activity": {"requested": False}, "natural_forest_2020": j}
    method = {**main.METHOD, "natural_forest": HOSTILE}
    plots = [{"id": HOSTILE, "ok": True, "geometry": SQUARE, "input": None, "result": res}]
    return report.build("check", {"from_year": 2020, "to_year": 2025, "min_canopy": 30, "natural_forest_baseline": True}, plots, method)


def test_html_report_escapes_every_natural_forest_string():
    h = report.render_html(hostile_report())
    assert "<script" not in h and "<img" not in h and "onerror=alert(2)>" not in h.replace("&gt;", "")
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in h
    assert "Natural forest 2020 (ha)" in h and "Hansen loss after 2020 on natural forest (ha)" in h


def test_html_report_escapes_unavailable_reason_too():
    h = report.render_html(hostile_report(available=False, reason=HOSTILE))
    assert "<script" not in h and "<img" not in h and "&lt;script&gt;" in h and "Not available" in h


def test_report_data_used_marks_the_licence_unresolved_and_only_when_used():
    used = {d["id"]: d for d in hostile_report()["data_used"]}
    d = used["natural_forest_2020"]
    assert d["attribution"] == nf.ATTRIBUTION and "UNRESOLVED" in d["licence"] and "CC BY" not in d["licence"]
    rep = hostile_report(available=False)
    assert "natural_forest_2020" not in {x["id"] for x in rep["data_used"]}
    assert any("Natural Forests of the World" in c and "not legal proof" in c and "unresolved" in c for c in rep["caveats"])


def test_report_endpoint_echoes_the_option_and_block(monkeypatch, hansen_fake):
    monkeypatch.setattr(nf, "read_natural_fraction", reads(1.0))
    body = {"geometry": SQUARE, "baseline": "none", "jrc_baseline": False, "recent_activity": False}
    j = client.post("/v1/report", json=body).json()
    assert j["request"]["natural_forest_baseline"] is True and j["plots"][0]["result"]["natural_forest_2020"]["available"] is True
    h = client.post("/v1/report", json={**body, "format": "html"}).text
    assert "Natural Forests of the World 2020" in h and "doi:10.1038/s41597-025-06097-z" in h and "UNRESOLVED" in h and "<script" not in h


# ---- agent tool (MCP output) ---------------------------------------------------------------

def test_agent_tool_output_has_the_block_and_fits_the_cap(monkeypatch, hansen_fake):
    import asyncio

    from deforestation_engine import jrc

    monkeypatch.setattr(jrc, "read_forest_fraction", lambda x, y, r, c: (np.ones((r, c), dtype=np.float32), False))
    monkeypatch.setattr(nf, "read_natural_fraction", reads(1.0))
    out = asyncio.run(tools.check_deforestation(bbox=[7.0, 6.0, 7.01, 6.01], include_recent=False))
    b = out["natural_forest_2020"]
    assert b["available"] is True and "note" not in b and "shaded tree crops" in b["known_issues"] and "not legal proof" in b["not_legal_proof"]
    assert "doi:10.1038/s41597-025-06097-z" in out["attribution"] and "Licence terms unresolved" in out["attribution"]
    assert len(json.dumps(out, indent=2)) <= tools.MAX_OUTPUT_CHARS
    off = asyncio.run(tools.check_deforestation(bbox=[7.0, 6.0, 7.01, 6.01], include_recent=False, include_natural_forest=False))
    assert "natural_forest_2020" not in off and "doi:10.1038/s41597-025-06097-z" not in off["attribution"]


def test_agent_tool_unavailable_block_is_compact_and_says_why(hansen_fake):
    import asyncio

    out = asyncio.run(tools.check_deforestation(bbox=[7.0, 6.0, 7.01, 6.01], include_recent=False))
    assert out["natural_forest_2020"]["available"] is False and "blocked in tests" in out["natural_forest_2020"]["reason"]


def test_cap_output_trims_natural_forest_detail_but_keeps_honesty_fields():
    obj = {"summary": "s", "loss_ha_by_year": {"2022": 1.0}, "recent_activity": {},
           "natural_forest_2020": {"available": True, "natural_forest_ha_2020": 1.0, "hansen_forest_ha_2020": 2.0, "natural_only_forest_ha_2020": 0.0,
                                   "known_issues": "k" * 50, "not_legal_proof": "n" * 50, "licence_status": "unresolved", "threshold": 0.52, "padding": "p" * 3000}}
    out = tools.cap_output(obj, limit=800)
    assert out["truncated"] and "natural forest detail" in out["truncated_note"]
    b = out["natural_forest_2020"]
    assert b["known_issues"] and b["not_legal_proof"] and b["licence_status"] == "unresolved" and b["threshold"] == 0.52 and "padding" not in b


def test_coverage_info_lists_the_layer_and_what_it_does_not_prove():
    c = tools.coverage_info()
    assert "Natural Forests of the World" in c["datasets"]["natural_forest_baseline"] and "unresolved" in c["datasets"]["natural_forest_baseline"]
    assert any("Natural Forests" in x for x in c["does_not_prove"])


# ---- discovery docs, licences, README, web page ---------------------------------------------

ROOT = pathlib.Path(__file__).parent.parent


def test_llms_txt_openapi_and_licences_document_the_block():
    txt = client.get("/llms.txt").text
    assert "natural_forest_2020" in txt and "natural_forest_baseline" in txt and "NATURAL_FOREST_ENABLED" in txt
    assert "This dataset is produced by Google" in txt and "Licence terms unresolved, see DATA-LICENCES.md" in txt
    spec = client.get("/openapi.json").json()
    for schema in ("CheckRequest", "BatchRequest"):
        assert spec["components"]["schemas"][schema]["properties"]["natural_forest_baseline"]["default"] is True
    assert "natural_forest_2020" in json.dumps(spec)
    lic = (ROOT / "DATA-LICENCES.md").read_text()
    assert nf.ATTRIBUTION in lic and "LICENCE STATUS: UNRESOLVED" in lic
    assert "openly available for research and non-commercial use" in lic and "All non-software materials are licensed under the Creative Commons Attribution" in lic


def test_readme_and_web_page_carry_the_licence_warning_and_the_opt_out():
    readme = (ROOT / "README.md").read_text()
    assert "NATURAL_FOREST_ENABLED" in readme and "Public hosting needs the licence clarified with the authors first" in readme
    assert readme.index("## Public instance and self-hosting") < readme.index("Licence notice: Natural Forests") < readme.index("## For AI agents")
    html = page_source()
    assert 'id="nonf"' in html and html.count("natural_forest_baseline = false") == 2 and "natural_forest_2020" in html
    assert "licence terms unresolved" in html.lower()
