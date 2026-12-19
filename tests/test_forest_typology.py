"""Forest Typology (ForTy) v2 beta check: band order and class rule, year clamping, transition direction, no data, UTM reads per year,
opt-out, env switch, wording, licence claim, escaping. No network. Live reads of the real bucket are in test_forest_typology_live.py
(FOREST_TYPOLOGY_LIVE=1).
"""
import asyncio
import json
import pathlib
import random
import re

import numpy as np
import pytest
import rasterio
from fastapi.testclient import TestClient
from rasterio.transform import Affine, from_origin
from rasterio.warp import transform as warp_transform

from deforestation_engine import agent_tools as tools
from deforestation_engine import batch, hansen, main, report
from deforestation_engine import forest_typology as ft
from deforestation_engine.main import app
from webpage import page_source
from deforestation_engine.summary import CAVEAT, summarize_check
from test_api import SQUARE, fake_read
from test_natural_forest import BAND, LAT, LON, ZONE, expected_value, square, window
from test_summary import BANNED

client = TestClient(app)
REAL_READ = ft.read_labels  # conftest replaces the module attribute for every test
BAND_OF_CLASS = {0: 0, 1: 1, 2: 2, 3: 3, 4: 4, 5: 5}  # class code -> stored band index (primary uses band 0 here, band 6 is regrowing primary)


def stack(values, h=1, w=1):
    """A (7, h, w) uint8 array whose band i is constant values[i]."""
    return np.stack([np.full((h, w), v, dtype=np.uint8) for v in values])


def one_hot(band, value=200, rest=10):
    v = [rest] * 7
    v[band] = value
    return v


# ---- the class rule: band order, primary merge, confidence, no data ------------------------------

@pytest.mark.parametrize("band,label", [(0, 0), (1, 1), (2, 2), (3, 3), (4, 4), (5, 5), (6, 0)])
def test_band_order_and_class_assignment(band, label):
    # STAC order: 1 PrimaryForestMature, 2 NaturallyRegeneratingForest, 3 PlantedForest, 4 PlantationForest, 5 TreeCropsAndAgroforestry, 6 OtherLand,
    # 7 PrimaryForestRegrowing (which is also primary forest). Band 6 is stored OtherLand and band 7 is NOT other land.
    assert ft.classify(stack(one_hot(band)))[0, 0] == label
    assert ft.BAND_NAMES[band] == ["PrimaryForestMature", "NaturallyRegeneratingForest", "PlantedForest", "PlantationForest",
                                   "TreeCropsAndAgroforestry", "OtherLand", "PrimaryForestRegrowing"][band]
    assert ft.CLASSES[label] == ["primary_forest", "naturally_regenerating_forest", "planted_forest", "plantation_forest",
                                 "tree_crops_agroforestry", "other_land"][label]


def test_mature_and_regrowing_primary_forest_are_one_class():
    # 70 + 70 = 140 primary beats 110 naturally regenerating. An argmax over the seven bands would wrongly pick the regenerating band.
    assert ft.classify(stack([70, 110, 0, 0, 0, 0, 70]))[0, 0] == 0


def test_other_land_is_the_stored_band_not_250_minus_the_rest():
    # All scores 0 would be "other land" under the v1 complement formula. Here it is just low confidence.
    assert ft.classify(stack([0] * 7))[0, 0] == ft.UNCERTAIN
    assert ft.classify(stack([0, 0, 0, 0, 0, 200, 0]))[0, 0] == 5


@pytest.mark.parametrize("top,label", [(124, ft.UNCERTAIN), (125, 3), (126, 3), (250, 3)])
def test_confidence_boundary_is_one_half(top, label):
    assert ft.classify(stack([0, 0, 0, top, 0, 0, 0]))[0, 0] == label
    assert ft.MIN_CONFIDENCE == 0.5 and ft.MIN_CONFIDENCE_VALUE == 125 and ft.MIN_CONFIDENCE_VALUE / ft.SCALE == 0.5


def test_ties_are_uncertain_never_a_silent_pick():
    assert ft.classify(stack([0, 125, 0, 125, 0, 0, 0]))[0, 0] == ft.UNCERTAIN
    assert ft.classify(stack([125, 0, 0, 0, 0, 0, 125]))[0, 0] == 0   # both primary bands sum to one class, so this is not a tie


@pytest.mark.parametrize("nodata_band", range(7))
def test_any_band_at_nodata_makes_the_pixel_no_data(nodata_band):
    v = one_hot(3)
    v[nodata_band] = 255
    assert ft.classify(stack(v))[0, 0] == ft.LABEL_NODATA


@pytest.mark.parametrize("value", [251, 255])
def test_out_of_range_values_are_no_data_never_a_class(value):
    assert ft.classify(stack([value] * 7))[0, 0] == ft.LABEL_NODATA


def test_classify_is_the_same_in_strips_as_in_one_piece():
    rng = np.random.default_rng(3)
    a = rng.integers(0, 256, size=(7, 1300, 17), dtype=np.uint8)
    assert (ft.classify(a, chunk=512) == ft.classify(a, chunk=100000)).all()


# ---- years ----------------------------------------------------------------------------------

def test_default_plan_reads_exactly_two_years():
    p = ft.make_plan(2020, 2025)
    assert p["years"] == [2020, 2025] and p["transition"] is True and not p["from_year_clamped"] and not p["to_year_clamped"]


@pytest.mark.parametrize("frm,to,used0,used1,c0,c1", [(2010, 2025, 2017, 2025, True, False), (2000, 2012, 2017, 2017, True, True), (2024, 2025, 2024, 2025, False, False)])
def test_years_are_clamped_into_the_series_and_reported(frm, to, used0, used1, c0, c1):
    p = ft.make_plan(frm, to)
    assert (p["from_year_used"], p["to_year_used"], p["from_year_clamped"], p["to_year_clamped"]) == (used0, used1, c0, c1)
    assert p["from_year_requested"] == frm and p["to_year_requested"] == to
    assert p["transition"] is (used0 < used1) and p["years"] == sorted({used0, used1})


def test_extra_years_are_added_validated_and_capped():
    assert ft.make_plan(2020, 2025, [2017, 2022])["years"] == [2017, 2020, 2022, 2025]
    assert len(ft.make_plan(2020, 2025, list(range(2017, 2026)))["years"]) == 9
    for bad in ([2016], [2026], [2020, 2020], [True], ["2020"], list(range(2017, 2026)) + [2017]):
        with pytest.raises(ValueError):
            ft.make_plan(2020, 2025, bad)


# ---- maths on label rasters --------------------------------------------------------------------

def labels_const(code, rows=1, cols=4, k=3):
    return np.full((rows * k, cols * k), code, dtype=np.uint8)


def run_summarize(l0, l1, loss=None, tc=None, mask=None, to_year=2025, k_rows=1, cols=4, plan=None):
    loss = np.zeros((k_rows, cols), dtype=int) if loss is None else loss
    tc = np.full((k_rows, cols), 80) if tc is None else tc
    mask = np.ones((k_rows, cols), dtype=bool) if mask is None else mask
    plan = plan or ft.make_plan(2020, 2025)
    out, k1 = ft.summarize(loss, tc, {2020: l0, 2025: l1}, mask, np.ones(k_rows), 30, to_year, plan)
    return out


def test_areas_add_up_to_the_polygon_and_follow_the_year():
    l0 = np.zeros((3, 12), dtype=np.uint8)
    l0[:, 3:6] = 2
    l0[:, 6:9] = ft.UNCERTAIN
    l0[:, 9:] = ft.LABEL_NODATA
    out = run_summarize(l0, labels_const(5))
    a = out["area_ha_by_year"]["2020"]
    assert a == {"primary_forest": 1.0, "naturally_regenerating_forest": 0.0, "planted_forest": 1.0, "plantation_forest": 0.0, "tree_crops_agroforestry": 0.0,
                 "other_land": 0.0, "uncertain": 1.0, "no_data": 1.0}
    assert abs(sum(a.values()) - 4.0) < 1e-9
    assert out["area_ha_by_year"]["2025"]["other_land"] == 4.0 and set(out["area_ha_by_year"]) == {"2020", "2025"}


def test_pixels_outside_the_polygon_never_count():
    mask = np.array([[True, True, False, False]])
    out = run_summarize(labels_const(0), labels_const(3), mask=mask)
    assert out["area_ha_by_year"]["2020"]["primary_forest"] == 2.0
    assert out["transition"]["natural_forest_to_ha"]["plantation_forest"] == 2.0


def test_transition_direction_natural_to_plantation_is_loss_and_plantation_to_natural_is_regrowth():
    n_to_p = run_summarize(labels_const(1), labels_const(3))["transition"]            # naturally regenerating in 2020, plantation in 2025
    assert n_to_p["natural_forest_ha_at_from_year"] == 4.0 and n_to_p["natural_forest_ha_at_to_year"] == 0.0
    assert n_to_p["natural_forest_to_ha"]["plantation_forest"] == 4.0 and n_to_p["natural_forest_to_planted_plantation_or_tree_crops_ha"] == 4.0
    assert n_to_p["regrowth_to_natural_forest_ha"] == 0.0 and n_to_p["natural_forest_stayed_ha"] == 0.0
    p_to_n = run_summarize(labels_const(3), labels_const(1))["transition"]            # the same raster pair, years swapped
    assert p_to_n["natural_forest_ha_at_from_year"] == 0.0 and p_to_n["natural_forest_to_planted_plantation_or_tree_crops_ha"] == 0.0
    assert p_to_n["regrowth_to_natural_forest_ha"] == 4.0 and p_to_n["regrowth_to_natural_forest_from_ha"]["plantation_forest"] == 4.0


def test_transition_destinations_and_identities():
    l0 = labels_const(0)                       # 4 Hansen pixels, all primary forest in 2020
    l1 = np.zeros((3, 12), dtype=np.uint8)
    l1[:, 0:3] = 0                             # stays natural
    l1[:, 3:6] = 2                             # planted forest
    l1[:, 6:9] = 5                             # other land
    l1[:, 9:12] = ft.LABEL_NODATA              # no data, NOT a conversion
    t = run_summarize(l0, l1)["transition"]
    to = t["natural_forest_to_ha"]
    assert t["natural_forest_stayed_ha"] == 1.0 and to["planted_forest"] == 1.0 and to["other_land"] == 1.0 and to["no_data"] == 1.0
    assert to["plantation_forest"] == to["tree_crops_agroforestry"] == to["uncertain"] == 0.0
    assert t["natural_forest_to_planted_plantation_or_tree_crops_ha"] == 1.0           # other land and no data are not counted as conversion
    assert t["natural_forest_stayed_ha"] + sum(to.values()) == t["natural_forest_ha_at_from_year"] == 4.0


def test_tree_crops_count_as_managed_and_uncertain_is_neither_natural_nor_managed():
    t = run_summarize(labels_const(0), labels_const(4))["transition"]
    assert t["natural_forest_to_planted_plantation_or_tree_crops_ha"] == 4.0 and t["natural_forest_to_ha"]["tree_crops_agroforestry"] == 4.0
    t = run_summarize(labels_const(0), labels_const(ft.UNCERTAIN))["transition"]
    assert t["natural_forest_to_planted_plantation_or_tree_crops_ha"] == 0.0 and t["natural_forest_to_ha"]["uncertain"] == 4.0


def test_a_partial_hansen_pixel_is_split_by_sub_pixel_not_by_majority():
    l0 = labels_const(0)
    l1 = labels_const(0)
    l1[0, 0:4] = 3                              # 4 of the 9 sub-pixels of the first Hansen pixel become plantation
    t = run_summarize(l0, l1)["transition"]
    assert abs(t["natural_forest_to_ha"]["plantation_forest"] - 4 / 9) < 1e-9 and abs(t["natural_forest_stayed_ha"] - (4 - 4 / 9)) < 1e-9


def test_same_year_after_clamping_has_no_transition():
    plan = ft.make_plan(2000, 2010)
    out, _ = ft.summarize(np.zeros((1, 4), dtype=int), np.full((1, 4), 80), {2017: labels_const(0)}, np.ones((1, 4), dtype=bool), np.ones(1), 30, 2010, plan)
    assert "transition" not in out and out["area_ha_by_year"]["2017"]["primary_forest"] == 4.0


def test_year_table_covers_every_year_read():
    plan = ft.make_plan(2020, 2025, [2018, 2022])
    labs = {y: labels_const(y % 6) for y in plan["years"]}
    out, _ = ft.summarize(np.zeros((1, 4), dtype=int), np.full((1, 4), 80), labs, np.ones((1, 4), dtype=bool), np.ones(1), 30, 2025, plan)
    assert sorted(out["area_ha_by_year"]) == ["2018", "2020", "2022", "2025"]
    assert out["area_ha_by_year"]["2018"][ft.AREA_KEYS[2018 % 6]] == 4.0


def test_hansen_overlap_loss_split_and_gaps():
    tc = np.array([[80, 80, 80, 10, 80]])
    loss = np.array([[0, 22, 22, 0, 22]])
    nat = np.zeros((3, 15), dtype=np.uint8)            # p0, p1 natural (class 0)
    nat[:, 6:9] = 3                                    # p2: plantation everywhere ...
    nat[2, 6:9] = 0                                    # ... except one row of 3 sub-pixels: 3 of 9 is a minority
    nat[:, 12:15] = ft.LABEL_NODATA                    # p4 no data; p3 (cols 9-12) is natural but Hansen canopy is too low
    ov = ft.summarize(loss, tc, {2020: nat, 2025: nat}, np.ones((1, 5), dtype=bool), np.ones(1), 30, 2025, ft.make_plan(2020, 2025))[0]["hansen_overlap"]
    assert ov["hansen_forest_ha"] == 4.0
    assert ov["both_forest_ha"] == 2.0                                      # p0, p1
    assert ov["hansen_forest_not_natural_ha"] == 1.0                        # p2: 3 of 9 is a minority
    assert ov["hansen_forest_no_data_ha"] == 1.0                            # p4: a gap is not "not natural"
    assert ov["natural_only_forest_ha"] == 1.0                              # p3
    assert abs(ov["natural_forest_ha"] - (1 + 1 + 3 / 9 + 1)) < 1e-6
    assert ov["loss_ha_after_year_on_natural_forest"] == 1.0                # p1
    assert ov["loss_ha_after_year_outside_natural_forest"] == 2.0           # p2, p4
    assert ov["both_forest_ha"] + ov["hansen_forest_not_natural_ha"] + ov["hansen_forest_no_data_ha"] == ov["hansen_forest_ha"]


def test_hansen_overlap_is_anchored_at_the_baseline_year_not_always_2020():
    # loss in 2021 (code 21) is "after" 2020 but already "lost by" the 2022 baseline
    loss, tc = np.array([[21, 21, 0, 0]]), np.full((1, 4), 80)
    plan = ft.make_plan(2020, 2025)
    ov20 = ft.summarize(loss, tc, {2020: labels_const(0), 2025: labels_const(0)}, np.ones((1, 4), dtype=bool), np.ones(1), 30, 2025, plan)[0]["hansen_overlap"]
    assert ov20["loss_ha_after_year_on_natural_forest"] == 2.0 and ov20["hansen_forest_ha"] == 4.0
    plan22 = ft.make_plan(2022, 2025)
    ov22 = ft.summarize(loss, tc, {2022: labels_const(0), 2025: labels_const(0)}, np.ones((1, 4), dtype=bool), np.ones(1), 30, 2025, plan22)[0]["hansen_overlap"]
    assert ov22["loss_ha_after_year_on_natural_forest"] == 0.0 and ov22["hansen_forest_ha"] == 2.0


def test_decimated_labels_use_the_same_maths_with_one_pixel_per_hansen_pixel():
    l0, l1 = np.zeros((1, 4), dtype=np.uint8), np.full((1, 4), 3, dtype=np.uint8)
    out = run_summarize(l0, l1)
    assert out["transition"]["natural_forest_to_ha"]["plantation_forest"] == 4.0 and out["hansen_overlap"]["natural_forest_ha"] == 4.0


# ---- reading real UTM rasters, per year ---------------------------------------------------------

@pytest.fixture(params=["south_up", "north_up"])
def utm_tiles(request, tmp_path, monkeypatch):
    """The real tiles are stored SOUTH-UP (positive y pixel size), so every read test also runs on north-up files. A 2000 x 2000 pixel (20 km) 7-band UTM tile around (LON, LAT) per year, registered in a one-tile 20 x 20 index. make(year, arr) writes it."""
    x, y = warp_transform("EPSG:4326", "EPSG:32632", [LON], [LAT])
    x0, y0 = round(x[0] / 10) * 10 - 10000, round(y[0] / 10) * 10 + 10000
    monkeypatch.setattr(ft, "BASE", str(tmp_path))
    monkeypatch.setattr(ft, "_INDEX", {f"{ZONE}{BAND}": {"x": [[x0, x0 + 20000]] + [None] * 19, "y": [[y0, y0 - 20000]] + [None] * 19, "tiles": {(0, 0)}}})

    def make(year, arr, name=None, corner=(x0, y0), count=7):
        (tmp_path / str(year)).mkdir(exist_ok=True)
        if arr.ndim == 2:
            arr = np.stack([arr] * count)
        if request.param == "south_up":   # the same picture, stored with row 0 at the south edge and a positive pixel height, like the real files
            transform = Affine(10, 0, corner[0], 0, 10, corner[1] - arr.shape[1] * 10)
            arr = arr[:, ::-1]
        else:
            transform = from_origin(corner[0], corner[1], 10, 10)
        with rasterio.open(str(tmp_path / str(year) / (name or ft.tile_name(ZONE, BAND, 0, 0))), "w", driver="GTiff", height=arr.shape[1], width=arr.shape[2],
                           count=arr.shape[0], dtype="uint8", crs="EPSG:32632", transform=transform, nodata=255) as ds:
            ds.write(arr)
        assert (ds_transform_e(tmp_path / str(year) / (name or ft.tile_name(ZONE, BAND, 0, 0))) > 0) is (request.param == "south_up")

    return make, x0, y0


def ds_transform_e(path):
    with rasterio.open(str(path)) as ds:
        return ds.transform.e


def class_tile(code, size=2000):
    """A 7-band tile that classifies as `code` everywhere."""
    band = {0: 0, 1: 1, 2: 2, 3: 3, 4: 4, 5: 5}[code]
    return stack(one_hot(band), size, size)


def test_each_year_is_read_from_its_own_folder(utm_tiles):
    make, *_ = utm_tiles
    make(2020, class_tile(0))
    make(2025, class_tile(3))
    l20, dec = REAL_READ(2020, *square(8))
    l25, _ = REAL_READ(2025, *square(8))
    assert dec is False and l20.shape == (24, 24) and l20.dtype == np.uint8
    assert set(np.unique(l20)) == {0} and set(np.unique(l25)) == {3}


def test_read_years_returns_every_year_and_a_missing_year_is_unavailable_not_empty(utm_tiles, monkeypatch):
    make, *_ = utm_tiles
    make(2020, class_tile(0))
    make(2025, class_tile(3))
    monkeypatch.setattr(ft, "read_labels", REAL_READ)
    labs, dec = ft.read_years([2020, 2025], *square(8))
    assert sorted(labs) == [2020, 2025] and dec is False and set(np.unique(labs[2025])) == {3}
    with pytest.raises(ft.ForestTypologyUnavailable):
        ft.read_years([2020, 2021], *square(8))   # 2021 was never written: a fault, not a map without forest


def test_projection_and_orientation_follow_utm_not_lon_lat(utm_tiles):
    make, x0, y0 = utm_tiles
    arr = stack([10] * 7, 2000, 2000)
    cols, rows_ = np.meshgrid(np.arange(2000), np.arange(2000))
    arr[0][(cols < 1000) & (rows_ >= 1000)] = 200    # primary only in the south-west quadrant, split on UTM axes
    make(2020, arr)
    ox, oy, n = window(40)
    lab, dec = REAL_READ(2020, ox, oy, n, n)
    exp = expected_value(lambda east, south: ((east < 10000) & (south >= 10000)).astype(float), x0, y0, ox, oy, n, n)
    assert 0.1 < exp.mean() < 0.9, "the window must straddle the split or it proves nothing"
    got = (lab == 0).astype(float)
    assert (np.abs(got - exp) > 0.5).mean() < 0.03    # only seam sub-pixels may differ
    assert set(np.unique(lab)) <= {0, ft.UNCERTAIN}


def test_nodata_in_the_tile_stays_no_data_and_is_not_a_class(utm_tiles):
    make, *_ = utm_tiles
    arr = class_tile(3)
    arr[:, :, :] = 255
    make(2020, arr)
    lab, _ = REAL_READ(2020, *square(8))
    assert set(np.unique(lab)) == {ft.LABEL_NODATA}


def test_window_with_no_tile_is_all_no_data_not_an_error(utm_tiles):
    make, *_ = utm_tiles
    make(2020, class_tile(0))
    lab, dec = REAL_READ(2020, -60.0, -10.0, 6, 6)
    assert set(np.unique(lab)) == {ft.LABEL_NODATA} and dec is False


def test_overlapping_tiles_first_tile_with_data_wins_and_gaps_are_filled(tmp_path, monkeypatch, utm_tiles):
    make, x0, y0 = utm_tiles
    g = {"x": [[x0, x0 + 20000], [x0 + 4000, x0 + 24000]] + [None] * 18, "y": [[y0, y0 - 20000]] + [None] * 19, "tiles": {(0, 0), (0, 1)}}
    monkeypatch.setattr(ft, "_INDEX", {f"{ZONE}{BAND}": g})
    a = class_tile(0)
    a[:, :, 950:1050] = 255
    make(2020, a)
    make(2020, class_tile(3), name=ft.tile_name(ZONE, BAND, 0, 1), corner=(x0 + 4000, y0))
    lab, _ = REAL_READ(2020, *square(160))
    assert set(np.unique(lab)) == {0, 3}               # class 0 where tile one has data, tile two fills the stripe, nothing left as no data


def test_large_window_uses_the_overview_read_one_pixel_per_hansen_pixel(utm_tiles, monkeypatch):
    make, *_ = utm_tiles
    arr = np.concatenate([class_tile(0, 2000)[:, :, :1000], class_tile(3, 2000)[:, :, 1000:]], axis=2)
    make(2020, arr)
    monkeypatch.setattr(ft, "FULL_RES_MAX_HANSEN_PX", 10)
    ox, oy, n = window(40)
    lab, dec = REAL_READ(2020, ox, oy, n, n)
    assert dec is True and lab.shape == (n, n) and set(np.unique(lab)) <= {0, 3, ft.UNCERTAIN}
    assert 0.2 < (lab == 0).mean() < 0.8 and 0.2 < (lab == 3).mean() < 0.8


def test_a_tile_with_the_wrong_band_count_is_unavailable_not_misread(utm_tiles):
    make, *_ = utm_tiles
    make(2020, stack(one_hot(3), 2000, 2000)[:5])
    with pytest.raises(ft.ForestTypologyUnavailable) as e:
        REAL_READ(2020, *square(8))
    assert "band layout" in str(e.value)


def test_unreadable_tile_raises_unavailable_with_no_path_in_the_message(utm_tiles):
    with pytest.raises(ft.ForestTypologyUnavailable) as e:
        REAL_READ(2020, *square(8))
    assert "could not be read" in str(e.value) and "raster_" not in str(e.value) and "/" not in str(e.value)


def test_missing_or_corrupt_index_raises_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr(ft, "_INDEX", None)
    monkeypatch.setattr(ft, "INDEX_PATH", tmp_path / "nope.json")
    with pytest.raises(ft.ForestTypologyUnavailable) as e:
        REAL_READ(2020, 7.0, 6.0, 4, 4)
    assert str(tmp_path) not in str(e.value)
    (tmp_path / "bad.json").write_text("{not json")
    monkeypatch.setattr(ft, "INDEX_PATH", tmp_path / "bad.json")
    with pytest.raises(ft.ForestTypologyUnavailable):
        REAL_READ(2020, 7.0, 6.0, 4, 4)


# ---- the committed tile index -------------------------------------------------------------------

def test_index_round_trips_for_random_tiles():
    idx = ft.load_index()
    rng = random.Random(7)
    keys = sorted(idx)
    checked = 0
    while checked < 120:
        key = rng.choice(keys)
        zone, band = int(key[:-1]), key[-1]
        g = idx[key]
        i, j = rng.choice(sorted(g["tiles"]))
        cx, cy = sum(g["x"][j]) / 2, sum(g["y"][i]) / 2
        lon, lat = warp_transform(f"EPSG:{ft.tile_epsg(zone, band)}", "EPSG:4326", [cx], [cy])
        lon, lat = lon[0], lat[0]
        if not (-180 < lon < 180 and -80 < lat < 80):
            continue
        names = [n for n, _ in ft.tiles_for_bbox(lon - 1e-4, lat - 1e-4, lon + 1e-4, lat + 1e-4)]
        assert ft.tile_name(zone, band, i, j) in names, (key, i, j, lon, lat, names)
        checked += 1


def test_index_matches_the_published_size_and_naming():
    raw = json.loads(ft.INDEX_PATH.read_text())
    assert raw["tile_count"] == 135542 and raw["grid"] == 20 and raw["years"] == [2017, 2025] and raw["source"].startswith("gs://nature-trace/")
    idx = ft.load_index()
    assert sum(len(g["tiles"]) for g in idx.values()) == 135542 and len(idx) == 613
    assert ft.tile_name(10, "J", 18, 3) == "raster_10J_20_18_3.tif" and ft.tile_epsg(10, "J") == 32710
    g = idx["10J"]   # header read of the real 2017, 2020 and 2025 tile raster_10J_20_18_3.tif gave exactly these edges
    assert g["x"][3] == [286720.0, 317440.0] and g["y"][18] == [7307200.0, 7262080.0] and (18, 3) in g["tiles"]


# ---- operator switch ---------------------------------------------------------------------------

@pytest.mark.parametrize("value,on", [(None, True), ("true", True), ("1", True), ("yes", True), ("false", False), ("False", False), ("0", False), ("off", False), ("no", False), ("", False)])
def test_env_switch(monkeypatch, value, on):
    if value is None:
        monkeypatch.delenv("FOREST_TYPOLOGY_ENABLED", raising=False)
    else:
        monkeypatch.setenv("FOREST_TYPOLOGY_ENABLED", value)
    assert ft.enabled() is on


# ---- /v1/check ---------------------------------------------------------------------------

@pytest.fixture
def hansen_fake(monkeypatch):
    monkeypatch.setattr(hansen, "read_window", fake_read)


def reads(by_year=None, default=0, decimated=False, spy=None):
    """A fake read_labels: a constant class per year, on the sub-pixel grid (or the Hansen grid when decimated)."""
    by_year = by_year or {}

    def fn(year, x, y, r, c):
        if spy is not None:
            spy.append(year)
        k = 1 if decimated else 3
        return np.full((r * k, c * k), by_year.get(year, default), dtype=np.uint8), decimated

    return fn


def check(**kw):
    return client.post("/v1/check", json={"geometry": SQUARE, "baseline": "none", "jrc_baseline": False, "natural_forest_baseline": False, "recent_activity": False, **kw})


def test_default_check_reads_two_years_and_has_every_honesty_field(monkeypatch, hansen_fake):
    seen = []
    monkeypatch.setattr(ft, "read_labels", reads({2020: 0, 2025: 3}, spy=seen))
    j = check().json()
    b = j["forest_typology"]
    assert sorted(set(seen)) == [2020, 2025], "default cost is two tile sets, not nine"
    assert b["available"] is True and b["beta"] is True and b["change_validated"] is False and b["licence_status"] == "UNVERIFIED at source"
    assert b["years"] == {"from_year_requested": 2020, "from_year_used": 2020, "from_year_clamped": False, "to_year_requested": 2025, "to_year_used": 2025,
                          "to_year_clamped": False, "years": [2020, 2025]}
    assert sorted(b["area_ha_by_year"]) == ["2020", "2025"] and b["decimated_read"] is False
    area = b["area_ha_by_year"]
    assert abs(sum(area["2020"].values()) - j["area_ha"]) < 0.01 and area["2020"]["primary_forest"] > 0 and area["2025"]["plantation_forest"] > 0
    t = b["transition"]
    assert abs(t["natural_forest_to_planted_plantation_or_tree_crops_ha"] - j["area_ha"]) < 0.01 and t["regrowth_to_natural_forest_ha"] == 0
    ov = b["hansen_overlap"]
    assert ov["loss_ha_after_year_on_natural_forest"] == j["loss_ha_between"] and ov["loss_ha_after_year_outside_natural_forest"] == 0
    assert set(b["timings_s"]) == {"read", "summarize"} and all(isinstance(v, float) and v >= 0 for v in b["timings_s"].values())
    n = b["note"]
    assert "BETA" in n["known_issues"] and "No accuracy statement has been published for the annual series" in n["known_issues"]
    assert "90.2 percent" in n["known_issues"] and "94.8 percent" in n["known_issues"] and "2020 map (v1)" in n["known_issues"]
    assert "F1 58.2 percent" in n["known_issues"] and "NOT validated change" in n["known_issues"]
    assert "not legal proof" in n["not_legal_proof"] and "not an EUDR forest definition" in n["not_legal_proof"]
    assert "highest score" in n["classification"] and "0.5" in n["classification"] and "no data" in n["classification"]
    assert "NOT a stored layer" in n["transition"]
    assert b["attribution"].startswith("This dataset is produced by Google") and "doi:10.1038/s41597-026-08299-5" in b["attribution"]
    assert "ForTy) v2 beta" in b["attribution"] and "years 2020, 2025" in b["attribution"] and "UNVERIFIED at source" in b["attribution"]
    assert "forest_typology" in j["method"] and "BETA" in j["method"]["forest_typology"] and "change_validated" in j["method"]["forest_typology"]


def test_the_licence_is_never_claimed_in_product_output(monkeypatch, hansen_fake):
    monkeypatch.setattr(ft, "read_labels", reads({2020: 0, 2025: 3}))
    body = {"geometry": SQUARE, "baseline": "none", "jrc_baseline": False, "natural_forest_baseline": False, "recent_activity": False}
    j = client.post("/v1/check", json=body).json()
    pat = re.compile(r"CC[- ]?BY|Creative Commons|open licen[cs]e|public domain", re.I)
    assert not pat.search(json.dumps(j["forest_typology"])) and not pat.search(j["summary"]) and not pat.search(j["method"]["forest_typology"])
    h = client.post("/v1/report", json={**body, "format": "html"}).text
    section = h[h.index("Forest Typology (ForTy) v2 beta: forest type by year"):]
    section = section[:section.index("Recent activity")]
    assert not pat.search(section)
    rep = client.post("/v1/report", json=body).json()
    used = {d["id"]: d for d in rep["data_used"]}["forest_typology"]
    assert "UNVERIFIED" in used["licence"] and not pat.search(json.dumps(used))
    out = asyncio.run(tools.check_deforestation(bbox=[7.0, 6.0, 7.01, 6.01], include_recent=False, include_jrc=False, include_natural_forest=False))
    assert not pat.search(json.dumps(out["forest_typology"])) and "UNVERIFIED at source" in out["attribution"]


def test_replaced_by_plantation_case_and_the_reverse(monkeypatch, hansen_fake):
    monkeypatch.setattr(ft, "read_labels", reads({2020: 1, 2025: 4}))        # naturally regenerating, then tree crops
    t = check().json()["forest_typology"]["transition"]
    assert t["natural_forest_to_ha"]["tree_crops_agroforestry"] > 0 and t["regrowth_to_natural_forest_ha"] == 0
    monkeypatch.setattr(ft, "read_labels", reads({2020: 4, 2025: 1}))
    t = check().json()["forest_typology"]["transition"]
    assert t["natural_forest_to_planted_plantation_or_tree_crops_ha"] == 0 and t["regrowth_to_natural_forest_from_ha"]["tree_crops_agroforestry"] > 0


def test_no_data_and_uncertain_are_reported_and_never_a_conversion(monkeypatch, hansen_fake):
    monkeypatch.setattr(ft, "read_labels", reads({2020: 0, 2025: ft.LABEL_NODATA}))
    b = check().json()["forest_typology"]
    assert b["area_ha_by_year"]["2025"]["no_data"] > 0 and b["transition"]["natural_forest_to_planted_plantation_or_tree_crops_ha"] == 0
    assert b["transition"]["natural_forest_to_ha"]["no_data"] > 0
    monkeypatch.setattr(ft, "read_labels", reads({2020: 0, 2025: ft.UNCERTAIN}))
    b = check().json()["forest_typology"]
    assert b["area_ha_by_year"]["2025"]["uncertain"] > 0 and b["transition"]["natural_forest_to_planted_plantation_or_tree_crops_ha"] == 0


def test_years_before_the_series_are_clamped_and_the_block_says_so(monkeypatch, hansen_fake):
    seen = []
    monkeypatch.setattr(ft, "read_labels", reads({2017: 0, 2025: 3}, spy=seen))
    b = check(from_year=2010).json()["forest_typology"]
    assert sorted(set(seen)) == [2017, 2025]
    assert b["years"]["from_year_requested"] == 2010 and b["years"]["from_year_used"] == 2017 and b["years"]["from_year_clamped"] is True
    assert "clamped" in b["years_note"] and "years 2017, 2025" in b["attribution"]
    assert "2017" in b["area_ha_by_year"] and "2010" not in b["area_ha_by_year"]


def test_both_years_in_the_clamped_zone_give_one_year_and_no_transition(monkeypatch, hansen_fake):
    seen = []
    monkeypatch.setattr(ft, "read_labels", reads({2017: 0}, spy=seen))
    b = check(from_year=2005, to_year=2012).json()["forest_typology"]
    assert set(seen) == {2017} and b["available"] is True and b["transition"] is None and "same typology year" in b["transition_note"]
    assert b["years"]["to_year_clamped"] is True and list(b["area_ha_by_year"]) == ["2017"]


def test_typology_years_opt_in_reads_extra_years_and_returns_the_table(monkeypatch, hansen_fake):
    seen = []
    monkeypatch.setattr(ft, "read_labels", reads(spy=seen))
    b = check(typology_years=[2017, 2018, 2019]).json()["forest_typology"]
    assert sorted(set(seen)) == [2017, 2018, 2019, 2020, 2025] and sorted(b["area_ha_by_year"]) == ["2017", "2018", "2019", "2020", "2025"]
    seen.clear()
    nine = check(typology_years=list(range(2017, 2026))).json()["forest_typology"]
    assert len(nine["area_ha_by_year"]) == 9 and sorted(set(seen)) == list(range(2017, 2026))


@pytest.mark.parametrize("bad", [[2016], [2026], [2020, 2020], list(range(2017, 2026)) + [2017], ["x"]])
def test_bad_typology_years_are_a_422(monkeypatch, hansen_fake, bad):
    monkeypatch.setattr(ft, "read_labels", reads())
    r = check(typology_years=bad)
    assert r.status_code == 422


def test_opt_out_skips_the_block_and_never_reads(monkeypatch, hansen_fake):
    seen = []
    monkeypatch.setattr(ft, "read_labels", reads(spy=seen))
    j = check(forest_typology_baseline=False).json()
    assert seen == [] and "forest_typology" not in j and "Forest Typology" not in j["summary"]
    assert check().json()["forest_typology"]["available"] is True and seen
    assert check(forest_typology_baseline=False, typology_years=[2016]).status_code == 200   # an opted-out block is not validated


def test_env_switch_off_reports_unavailable_with_the_reason_and_never_reads(monkeypatch, hansen_fake):
    seen = []
    monkeypatch.setattr(ft, "read_labels", reads(spy=seen))
    monkeypatch.setenv("FOREST_TYPOLOGY_ENABLED", "false")
    j = check().json()
    b = j["forest_typology"]
    assert seen == [] and b["available"] is False and "FOREST_TYPOLOGY_ENABLED" in b["reason"] and "DATA-LICENCES.md" in b["reason"]
    assert b["beta"] is True and b["change_validated"] is False and b["licence_status"] == "UNVERIFIED at source" and "known_issues" in b["note"]
    assert j["loss_ha_between"] > 0 and "not available" in j["summary"] and j["summary"].endswith(CAVEAT)
    assert check(forest_typology_baseline=False).json().get("forest_typology") is None
    monkeypatch.delenv("FOREST_TYPOLOGY_ENABLED")
    assert check().json()["forest_typology"]["available"] is True and seen          # flipped back on at runtime


def test_read_failure_is_a_soft_unavailable_and_hansen_survives(hansen_fake):
    r = check()  # conftest: the read is down
    assert r.status_code == 200
    j = r.json()
    b = j["forest_typology"]
    assert b["available"] is False and "blocked in tests" in b["reason"] and b["beta"] is True and b["change_validated"] is False
    assert b["attribution"].startswith("This dataset is produced by Google") and "area_ha_by_year" not in b
    assert j["loss_ha_between"] > 0 and "not available" in j["summary"] and j["summary"].endswith(CAVEAT)


def test_unexpected_error_in_the_read_is_also_soft(monkeypatch, hansen_fake):
    def weird(*a, **k):
        raise ValueError("secret internal path /etc/x")

    monkeypatch.setattr(ft, "read_labels", weird)
    j = check().json()
    assert j["forest_typology"]["available"] is False and "ValueError" in j["forest_typology"]["reason"] and "/etc/x" not in json.dumps(j)


def test_one_failing_year_fails_the_block_rather_than_comparing_with_a_gap(monkeypatch, hansen_fake):
    def flaky(year, x, y, r, c):
        if year == 2025:
            raise ft.ForestTypologyUnavailable("Forest Typology map could not be read")
        return np.zeros((r * 3, c * 3), dtype=np.uint8), False

    monkeypatch.setattr(ft, "read_labels", flaky)
    b = check().json()["forest_typology"]
    assert b["available"] is False and "could not be read" in b["reason"] and "transition" not in b


def test_decimated_flag_reaches_the_response(monkeypatch, hansen_fake):
    monkeypatch.setattr(ft, "read_labels", reads({2020: 0, 2025: 3}, decimated=True))
    b = check().json()["forest_typology"]
    assert b["decimated_read"] is True and b["transition"]["natural_forest_to_ha"]["plantation_forest"] > 0


def test_works_next_to_the_other_blocks(monkeypatch, hansen_fake):
    from deforestation_engine import jrc, natural_forest

    monkeypatch.setattr(jrc, "read_forest_fraction", lambda x, y, r, c: (np.ones((r, c), dtype=np.float32), False))
    monkeypatch.setattr(natural_forest, "read_natural_fraction", lambda x, y, r, c: (np.ones((r, c), dtype=np.float32), np.zeros((r, c), dtype=np.float32), False))
    monkeypatch.setattr(ft, "read_labels", reads({2020: 0, 2025: 0}))
    j = check(jrc_baseline=True, natural_forest_baseline=True).json()
    assert j["jrc_gfc2020"]["available"] and j["natural_forest_2020"]["available"] and j["forest_typology"]["available"]
    assert j["forest_typology"]["transition"]["natural_forest_to_planted_plantation_or_tree_crops_ha"] == 0


def test_combine_sums_nested_results_and_drops_partial_sums_when_one_tile_fails():
    base = {"area_ha": 1, "forest_ha_2000": 1, "forest_ha_at_from_year": 1, "loss_ha_between": 0, "loss_ha_by_year": {}}
    one = {"area_ha_by_year": {"2020": {"primary_forest": 1.0}}, "transition": {"natural_forest_to_ha": {"other_land": 0.5}, "regrowth_to_natural_forest_ha": 0.25},
           "timings_s": {"read": 1.0, "summarize": 0.5}}
    a, b = {**base, "forest_typology": one, "forest_typology_decimated": False}, {**base, "forest_typology": one, "forest_typology_decimated": True}
    out = hansen.combine([a, b])
    assert out["forest_typology"]["area_ha_by_year"]["2020"]["primary_forest"] == 2.0 and out["forest_typology"]["transition"]["natural_forest_to_ha"]["other_land"] == 1.0
    assert out["forest_typology"]["timings_s"]["read"] == 2.0 and out["forest_typology_decimated"] is True and one["transition"]["regrowth_to_natural_forest_ha"] == 0.25
    bad = {**base, "forest_typology_error": "Forest Typology map could not be read"}
    out = hansen.combine([a, bad])
    assert out["forest_typology_error"] and "forest_typology" not in out


def test_batch_and_report_options_default_on_and_opt_out_per_plot(monkeypatch, hansen_fake):
    seen = []
    monkeypatch.setattr(ft, "read_labels", reads({2020: 0, 2025: 3}, spy=seen))
    body = {"csv": "a,6.0,7.0,100\nb,6.1,7.1,100", "baseline": "none", "jrc_baseline": False, "natural_forest_baseline": False, "recent_activity": False}
    j = client.post("/v1/check-batch", json=body).json()
    assert all(p["result"]["forest_typology"]["available"] for p in j["plots"])
    assert j["summary"]["plots_forest_typology_available"] == 2 and j["summary"]["plots_natural_forest_to_managed"] == 2
    assert j["options"]["forest_typology_baseline"] is True and j["options"]["typology_years"] is None
    seen.clear()
    j = client.post("/v1/check-batch", json={**body, "forest_typology_baseline": False}).json()
    assert seen == [] and all("forest_typology" not in p["result"] for p in j["plots"]) and j["options"]["forest_typology_baseline"] is False
    j = client.post("/v1/check-batch", json={**body, "typology_years": [2018]}).json()
    assert "2018" in j["plots"][0]["result"]["forest_typology"]["area_ha_by_year"]


def test_batch_with_bad_typology_years_fails_whole_not_per_plot(monkeypatch, hansen_fake):
    monkeypatch.setattr(ft, "read_labels", reads())
    r = client.post("/v1/check-batch", json={"csv": "a,6.0,7.0,100", "typology_years": [1999]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_years"


# ---- summary wording ---------------------------------------------------------------------------

def ft_result(kind):
    out = {"from_year": 2020, "to_year": 2025, "min_canopy": 30, "area_ha": 12.0, "forest_ha_at_from_year": 10.0, "loss_ha_between": 1.5,
           "datasets_disagree": None, "recent_activity": {"requested": False}}
    zero = {k: 0.0 for k in ft.AREA_KEYS}
    years = {"from_year_used": 2020, "to_year_used": 2025}
    if kind == "ok":
        out["forest_typology"] = {"available": True, "years": years, "area_ha_by_year": {
            "2020": {**zero, "primary_forest": 6.0, "naturally_regenerating_forest": 2.0}, "2025": {**zero, "primary_forest": 5.0, "plantation_forest": 3.0}},
            "transition": {"natural_forest_to_planted_plantation_or_tree_crops_ha": 3.0, "natural_forest_to_ha": {"other_land": 0.5}}}
    elif kind == "same_year":
        out["forest_typology"] = {"available": True, "years": {"from_year_used": 2017, "to_year_used": 2017}, "area_ha_by_year": {"2017": {**zero, "primary_forest": 6.0}}, "transition": None}
    elif kind == "down":
        out["forest_typology"] = {"available": False, "reason": "Forest Typology map could not be read"}
    return out


@pytest.mark.parametrize("kind", ["ok", "same_year", "down", None])
def test_summary_never_overclaims_keeps_the_caveat_last_and_flags_the_beta(kind):
    s = summarize_check(ft_result(kind))
    for pat in BANNED:
        assert not re.search(pat, s, re.I), (pat, s)
    assert s.endswith(CAVEAT) and "EUDR" in CAVEAT
    assert not re.search(r"CC[- ]?BY|Creative Commons", s, re.I)
    if kind in ("ok", "same_year"):
        assert "Forest Typology" in s and "v2 beta" in s and "no published accuracy" in s and "not validated change" in s and "not legal proof" in s
    if kind == "ok":
        assert "8.0 ha of this area as natural forest in 2020 and 5.0 ha in 2025" in s
        assert "3.0 ha classed as natural forest in 2020 is classed as planted forest, plantation or tree crops in 2025" in s
        assert not re.search(r"\breplaced\b|\bis (a )?plantation\b|\bdeforest(ed|ation) (occurred|happened)", s)
    if kind == "down":
        assert "not available" in s
    if kind is None:
        assert "Forest Typology" not in s


def test_summary_mentions_the_series_in_one_sentence():
    s = summarize_check(ft_result("ok"))
    sentence = [x for x in re.split(r"(?<=\))\. ", s) if "Forest Typology" in x]
    assert s.count("Forest Typology") == 1 and len(sentence) == 1 and len(sentence[0]) < 700


def test_batch_summary_text_mentions_the_beta():
    def item(managed, avail=True):
        b = {"available": True, "transition": {"natural_forest_to_planted_plantation_or_tree_crops_ha": managed}} if avail else {"available": False}
        return {"ok": True, "result": {"loss_ha_between": 1.0, "area_ha": 2.0, "datasets_disagree": None, "forest_typology": b}}

    t = batch.summarize([item(0.5), item(0.0), item(0, avail=False)])
    assert t["plots_forest_typology_available"] == 2 and t["plots_natural_forest_to_managed"] == 1
    text = batch.summary_text(t, 2020, 2025)
    assert "v2 beta" in text and "no published accuracy" in text and "not validated change" in text and "not legal proof" in text and text.endswith(CAVEAT)
    for pat in BANNED:
        assert not re.search(pat, text, re.I)
    plain = batch.summary_text(batch.summarize([{"ok": True, "result": {"loss_ha_between": 1.0, "area_ha": 2.0, "datasets_disagree": None}}]), 2020, 2025)
    assert "Forest Typology" not in plain


# ---- report ------------------------------------------------------------------------------

HOSTILE = '<script>alert(1)</script>"><img src=x onerror=alert(2)>'


def hostile_report(**block):
    zero = {k: 1.0 for k in ft.AREA_KEYS}
    note = {k: HOSTILE for k in ("known_issues", "not_legal_proof")}
    b = {"available": True, "beta": True, "change_validated": False, "licence_status": HOSTILE, "attribution": HOSTILE, "note": note, "decimated_read": True,
         "years": {"from_year_used": HOSTILE, "to_year_used": HOSTILE, "years": [HOSTILE]}, "years_note": HOSTILE,
         "area_ha_by_year": {HOSTILE: zero, "2025": zero},
         "transition": {"natural_forest_ha_at_from_year": 1.0, "natural_forest_ha_at_to_year": 1.0, "natural_forest_stayed_ha": 1.0,
                        "natural_forest_to_ha": zero, "natural_forest_to_planted_plantation_or_tree_crops_ha": 1.0,
                        "regrowth_to_natural_forest_from_ha": zero, "regrowth_to_natural_forest_ha": 1.0},
         "hansen_overlap": {k: 1.0 for k in ("natural_forest_ha", "hansen_forest_ha", "both_forest_ha", "hansen_forest_not_natural_ha", "hansen_forest_no_data_ha",
                                             "natural_only_forest_ha", "loss_ha_after_year_on_natural_forest", "loss_ha_after_year_outside_natural_forest")},
         **block}
    res = {"summary": HOSTILE, "from_year": 2020, "to_year": 2025, "min_canopy": 30, "area_ha": 3.0, "forest_ha_2000": 3.0, "forest_ha_at_from_year": 3.0,
           "loss_ha_between": 0.6, "loss_ha_by_year": {"2022": 0.6}, "datasets_disagree": None, "disagreement_note": None,
           "recent_activity": {"requested": False}, "forest_typology": b}
    method = {**main.METHOD, "forest_typology": HOSTILE}
    plots = [{"id": HOSTILE, "ok": True, "geometry": SQUARE, "input": None, "result": res}]
    return report.build("check", {"from_year": 2020, "to_year": 2025, "min_canopy": 30, "forest_typology_baseline": True}, plots, method)


def test_html_report_escapes_every_forest_typology_string():
    h = report.render_html(hostile_report())
    assert "<script" not in h and "<img" not in h and "onerror=alert(2)>" not in h.replace("&gt;", "")
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in h
    assert "Natural forest classed as planted, plantation or tree crops (ha)" in h and "Beta, change not validated" in h


def test_html_report_escapes_unavailable_reason_and_the_note_text():
    h = report.render_html(hostile_report(available=False, reason=HOSTILE))
    assert "<script" not in h and "<img" not in h and "&lt;script&gt;" in h and "Not available" in h
    h = report.render_html(hostile_report(transition=None, transition_note=HOSTILE))
    assert "<script" not in h and "<img" not in h and "&lt;script&gt;" in h


def test_report_data_used_marks_the_licence_unverified_and_only_when_used():
    used = {d["id"]: d for d in hostile_report()["data_used"]}
    d = used["forest_typology"]
    assert "UNVERIFIED" in d["licence"] and "CC BY" not in d["licence"] and d["attribution"].startswith("This dataset is produced by Google")
    assert "doi:10.1038/s41597-026-08299-5" in d["attribution"]
    rep = hostile_report(available=False)
    assert "forest_typology" not in {x["id"] for x in rep["data_used"]}
    assert any("Forest Typology" in c and "BETA" in c and "not validated change" in c and "unverified at source" in c for c in rep["caveats"])


def test_report_endpoint_echoes_the_option_and_block(monkeypatch, hansen_fake):
    monkeypatch.setattr(ft, "read_labels", reads({2020: 0, 2025: 3}))
    body = {"geometry": SQUARE, "baseline": "none", "jrc_baseline": False, "natural_forest_baseline": False, "recent_activity": False}
    j = client.post("/v1/report", json=body).json()
    assert j["request"]["forest_typology_baseline"] is True and j["request"]["typology_years"] is None
    assert j["plots"][0]["result"]["forest_typology"]["available"] is True
    h = client.post("/v1/report", json={**body, "format": "html"}).text
    assert "Forest Typology (ForTy) v2 beta" in h and "doi:10.1038/s41597-026-08299-5" in h and "UNVERIFIED" in h and "<script" not in h
    off = client.post("/v1/report", json={**body, "forest_typology_baseline": False}).json()
    assert off["request"]["forest_typology_baseline"] is False and "forest_typology" not in off["plots"][0]["result"]


# ---- agent tool (MCP output) ---------------------------------------------------------------

def test_agent_tool_output_has_the_block_and_fits_the_cap(monkeypatch, hansen_fake):
    monkeypatch.setattr(ft, "read_labels", reads({2020: 0, 2025: 3}))
    out = asyncio.run(tools.check_deforestation(bbox=[7.0, 6.0, 7.01, 6.01], include_recent=False, include_jrc=False, include_natural_forest=False))
    b = out["forest_typology"]
    assert b["available"] is True and "note" not in b and b["beta"] is True and b["change_validated"] is False and b["licence_status"] == "UNVERIFIED at source"
    assert "BETA" in b["known_issues"] and "not legal proof" in b["not_legal_proof"]
    assert "doi:10.1038/s41597-026-08299-5" in out["attribution"] and len(json.dumps(out, indent=2)) <= tools.MAX_OUTPUT_CHARS
    off = asyncio.run(tools.check_deforestation(bbox=[7.0, 6.0, 7.01, 6.01], include_recent=False, include_forest_typology=False))
    assert "forest_typology" not in off and "doi:10.1038/s41597-026-08299-5" not in off["attribution"]
    nine = asyncio.run(tools.check_deforestation(bbox=[7.0, 6.0, 7.01, 6.01], include_recent=False, typology_years=list(range(2017, 2026))))
    assert len(json.dumps(nine, indent=2)) <= tools.MAX_OUTPUT_CHARS and nine["forest_typology"]["beta"] is True and nine["forest_typology"]["change_validated"] is False


def test_agent_tool_unavailable_block_is_compact_and_says_why(hansen_fake):
    out = asyncio.run(tools.check_deforestation(bbox=[7.0, 6.0, 7.01, 6.01], include_recent=False))
    b = out["forest_typology"]
    assert b["available"] is False and "blocked in tests" in b["reason"] and b["beta"] is True and b["change_validated"] is False


def test_check_many_passes_the_option_and_rows_carry_the_headline(monkeypatch, hansen_fake):
    monkeypatch.setattr(ft, "read_labels", reads({2020: 0, 2025: 3}))
    out = asyncio.run(tools.check_many(csv="a,6.0,7.0,100", include_recent=False))
    assert out["plots"][0]["forest_typology_natural_to_planted_plantation_or_tree_crops_ha"] > 0 and out["summary"]["plots_forest_typology_available"] == 1
    off = asyncio.run(tools.check_many(csv="a,6.0,7.0,100", include_recent=False, include_forest_typology=False))
    assert "forest_typology_natural_to_planted_plantation_or_tree_crops_ha" not in off["plots"][0]


def test_cap_output_trims_forest_typology_detail_but_keeps_honesty_fields():
    obj = {"summary": "s", "loss_ha_by_year": {"2022": 1.0}, "recent_activity": {},
           "forest_typology": {"available": True, "beta": True, "change_validated": False, "licence_status": "UNVERIFIED at source", "years": {"years": [2020, 2025]},
                               "transition": {"x": 1}, "known_issues": "k" * 50, "not_legal_proof": "n" * 50, "area_ha_by_year": {"padding": "p" * 3000}}}
    out = tools.cap_output(obj, limit=800)
    assert out["truncated"] and "forest typology detail" in out["truncated_note"]
    b = out["forest_typology"]
    assert b["known_issues"] and b["not_legal_proof"] and b["beta"] is True and b["change_validated"] is False and b["licence_status"] == "UNVERIFIED at source"
    assert "area_ha_by_year" not in b


def test_coverage_info_lists_the_layer_and_what_it_does_not_prove():
    c = tools.coverage_info()
    d = c["datasets"]["forest_typology_baseline"]
    assert "v2 beta" in d and "UNVERIFIED at source" in d and "BETA" in d and not re.search(r"CC[- ]?BY", d)
    assert any("Forest Typology" in x and "not validated" in x for x in c["does_not_prove"])


# ---- discovery docs, licences, README, web page ---------------------------------------------

ROOT = pathlib.Path(__file__).parent.parent


def test_llms_txt_openapi_and_licences_document_the_block():
    txt = client.get("/llms.txt").text
    assert "forest_typology" in txt and "forest_typology_baseline" in txt and "typology_years" in txt and "FOREST_TYPOLOGY_ENABLED" in txt
    assert "This dataset is produced by Google" in txt and "doi:10.1038/s41597-026-08299-5" in txt and "UNVERIFIED at source" in txt
    line = [x for x in txt.splitlines() if x.startswith("- `forest_typology`")][0]
    assert not re.search(r"CC[- ]?BY|Creative Commons", line, re.I) and "BETA" in line and "change_validated" in line
    spec = client.get("/openapi.json").json()
    for schema in ("CheckRequest", "BatchRequest"):
        props = spec["components"]["schemas"][schema]["properties"]
        assert props["forest_typology_baseline"]["default"] is True and props["typology_years"]["anyOf"][0]["maxItems"] == 9
    assert "forest_typology" in json.dumps(spec)
    lic = (ROOT / "DATA-LICENCES.md").read_text()
    section = lic[lic.index("## Forest Typology (ForTy) v2 beta"):]
    section = section[:section.index("\n## ", 10)]
    assert "UNVERIFIED at source" in section and "FOREST_TYPOLOGY_ENABLED" in section and "10.1038/s41597-026-08299-5" in section
    assert "This dataset is produced by Google" in section and "Do not claim CC BY" in section and "byte-identical" in section
    assert "export_rasters/forest_typology/v2_beta" in section and "_20_" in section and "PrimaryForestMature" in section


def test_readme_and_web_page_carry_the_beta_warning_and_the_opt_out():
    readme = (ROOT / "README.md").read_text()
    assert "FOREST_TYPOLOGY_ENABLED" in readme and "forest_typology_baseline" in readme and "typology_years" in readme and "include_forest_typology" in readme
    assert "BETA" in readme and "not validated change" in readme and "UNVERIFIED at source" in readme
    html = page_source()
    assert 'id="nofty"' in html and html.count("forest_typology_baseline = false") == 2 and "forest_typology" in html
    assert "BETA" in html and "not validated" in html
