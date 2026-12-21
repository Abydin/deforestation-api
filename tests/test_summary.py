"""The summary string must claim no more than the data supports."""
import itertools
import re

import numpy as np
import pytest
from rasterio.transform import from_origin
from fastapi.testclient import TestClient

from deforestation_engine import hansen
from deforestation_engine.main import app
from deforestation_engine.summary import CAVEAT, summarize_check
from test_api import SQUARE, fake_read

client = TestClient(app)

BANNED = [
    r"deforestation[- ]free", r"\bcompliant\b", r"\bcompliance\b", r"\bsafe\b", r"\bclean\b", r"\bno deforestation\b",
    r"\bproves\b", r"\bconfirm", r"\bconfirmed deforestation\b", r"\billegal\b", r"\bEUDR[- ]ready\b",
]


def result(loss=1.5, forest=10.0, area=12.0, wc="agree", alerts="data", fires="data", requested=True):
    out = {
        "from_year": 2020, "to_year": 2025, "min_canopy": 30,
        "area_ha": area, "forest_ha_at_from_year": forest, "loss_ha_between": loss,
        "datasets_disagree": None,
    }
    if wc == "agree":
        out["worldcover2020"] = {"available": True, "worldcover_forest_ha_2020": 9.0, "hansen_forest_ha_2020": 10.0}
        out["datasets_disagree"] = False
    elif wc == "disagree":
        out["worldcover2020"] = {"available": True, "worldcover_forest_ha_2020": 2.0, "hansen_forest_ha_2020": 10.0}
        out["datasets_disagree"] = True
    elif wc == "down":
        out["worldcover2020"] = {"available": False, "reason": "WorldCover tile could not be read"}
    ra = {"requested": requested, "available": True, "alert_source": None, "alert_freshest_date": None, "alerts": {"available": False}, "fires": {"available": False}}
    if alerts == "data":
        ra.update(alert_source="gfw_integrated_alerts", alert_freshest_date="2026-12-02")
        ra["alerts"] = {"available": True, "days": 30, "alert_ha_in_window": 0.0}
    if fires == "data":
        ra["fires"] = {"available": True, "count": 0, "days": 7}
    out["recent_activity"] = ra
    return out


GRID = list(itertools.product([0.0, 0.04, 1.5, 10.0], [0.0, 10.0], ["agree", "disagree", "down", None], ["data", "none"], ["data", "none"], [True, False]))


@pytest.mark.parametrize("loss,forest,wc,alerts,fires,requested", [(g[0], g[1], g[2], g[3], g[4], g[5]) for g in GRID])
def test_summary_never_overclaims(loss, forest, wc, alerts, fires, requested):
    s = summarize_check(result(loss=min(loss, forest), forest=forest, wc=wc, alerts=alerts, fires=fires, requested=requested))
    for pat in BANNED:
        assert not re.search(pat, s, re.I), (pat, s)
    assert s.endswith(CAVEAT)
    assert "tree cover" in s


def test_zero_loss_is_not_called_deforestation_free():
    s = summarize_check(result(loss=0.0))
    assert "no tree cover loss" in s and "deforestation" in s  # only in the caveat
    assert "not a legal finding" in s


def test_missing_alerts_read_as_unknown_not_none():
    s = summarize_check(result(alerts="none", fires="none"))
    assert "unknown" in s and "different from no clearing" in s


def test_disagreement_and_baseline_down_are_stated():
    assert "disagree" in summarize_check(result(wc="disagree"))
    assert "not available" in summarize_check(result(wc="down"))


def test_no_forest_at_threshold_is_explained():
    s = summarize_check(result(loss=0.0, forest=0.0))
    assert "no forest at that threshold" in s and "min_canopy" in s


def test_check_response_carries_summary_first(monkeypatch):
    monkeypatch.setattr(hansen, "read_window", fake_read)
    j = client.post("/v1/check", json={"geometry": SQUARE, "from_year": 2020, "to_year": 2025}).json()
    assert next(iter(j)) == "summary"
    assert "tree cover loss" in j["summary"] and j["summary"].endswith(CAVEAT)
    assert "unknown" in j["summary"]  # network blocked in tests: alerts and fires are unavailable


# ---- plots under 1 ha ---------------------------------------------------------------------

SMALL_MARK = "Hansen pixel"


def test_small_plot_sentence_uses_real_pixel_count_and_share():
    px = hansen.pixel_area_ha(6.0)
    s = summarize_check(result(area=0.5), lat=6.0)
    n = 0.5 / px
    assert SMALL_MARK in s and f"{n:.1f} Hansen pixels" in s and f"{100 / n:.0f} percent of it" in s
    assert "flag to look at, not a measurement" in s


def test_sub_pixel_plot_says_smaller_than_one_pixel():
    area = 0.049
    out = {**result(area=area), "sub_pixel_plot": True}
    s = summarize_check(out, lat=5.9)
    share = 100 * area / hansen.pixel_area_ha(5.9)
    assert "smaller than one Hansen pixel" in s and f"{share:.0f} percent of one pixel" in s
    assert "flag to look at, not a measurement" in s


def test_small_plot_sentence_absent_for_large_plot_and_without_latitude():
    assert SMALL_MARK not in summarize_check(result(area=12.0), lat=6.0)
    assert SMALL_MARK not in summarize_check(result(area=0.5))  # no latitude, no honest pixel size
    assert SMALL_MARK not in summarize_check(result(area=1.0), lat=6.0)  # the line is under 1 ha


@pytest.mark.parametrize("area", [0.001, 0.049, 0.08, 0.3, 0.99])
def test_small_plot_summary_never_overclaims(area):
    s = summarize_check({**result(area=area), "sub_pixel_plot": area < 0.0825}, lat=5.9)
    for pat in BANNED:
        assert not re.search(pat, s, re.I), (pat, s)
    assert chr(8212) not in s and s.endswith(CAVEAT)


def _tiny_read(tid, bbox):
    tc = np.full((1, 1), 90, dtype=np.uint8)
    loss = np.zeros((1, 1), dtype=np.uint8)
    return loss, tc, from_origin(bbox[0], bbox[3], hansen.PIXEL_DEG, hansen.PIXEL_DEG)


def test_check_response_for_tiny_plot_carries_the_sentence(monkeypatch):
    monkeypatch.setattr(hansen, "read_window", _tiny_read)
    tiny = {"type": "Polygon", "coordinates": [[[8.6000, 5.9000], [8.6002, 5.9000], [8.6002, 5.9002], [8.6000, 5.9002], [8.6000, 5.9000]]]}
    j = client.post("/v1/check", json={"geometry": tiny, "from_year": 2020, "to_year": 2025}).json()
    assert j.get("sub_pixel_plot") is True
    assert "smaller than one Hansen pixel" in j["summary"] and "not a measurement" in j["summary"]


def test_thin_sliver_over_one_pixel_gets_its_own_wording():
    # A 1 m x 780 m strip is about 1.1 pixels in area but holds no pixel centre.
    px = hansen.pixel_area_ha(5.9)
    area = 1.11 * px
    s = summarize_check({**result(area=area), "sub_pixel_plot": True}, lat=5.9)
    assert (
        "Part of this plot is thin enough that some of its figures come from the pixels it touches rather than from pixel centres "
        "(about 1.1 Hansen pixels in total); treat the loss figure as a flag to look at, not a measurement."
    ) in s
    assert "holds no pixel centre" not in s and "This plot is a thin shape" not in s  # no plot-wide claim from a possibly clipped-piece flag
    assert "smaller than one Hansen pixel" not in s and "of one pixel" not in s
    assert "flag to look at, not a measurement" in s and s.endswith(CAVEAT)
    for pat in BANNED:
        assert not re.search(pat, s, re.I), (pat, s)
    assert chr(8212) not in s


def test_plot_under_one_pixel_keeps_smaller_wording_without_the_flag():
    px = hansen.pixel_area_ha(5.9)
    s = summarize_check(result(area=0.5 * px), lat=5.9)
    assert "smaller than one Hansen pixel" in s and "50 percent of one pixel" in s
