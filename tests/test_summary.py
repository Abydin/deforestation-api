"""The summary string must claim no more than the data supports."""
import itertools
import re

import pytest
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
