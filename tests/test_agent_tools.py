"""Agent tool logic (no MCP SDK needed). Network is blocked by conftest."""
import asyncio
import json

import pytest

from app import agent_tools as t
from app import hansen, main, recent
from test_api import fake_read

BBOX = [7.0, 6.0, 7.01, 6.01]


def run(coro):
    return asyncio.run(coro)


def test_descriptions_state_what_data_does_not_prove():
    for d in (t.CHECK_TOOL_DESCRIPTION, t.ALERTS_TOOL_DESCRIPTION):
        assert "not legal deforestation" in d.lower()
        assert "EUDR" in d
    assert "NOT enough on its own" in t.CHECK_TOOL_DESCRIPTION
    assert "NOT the same as no clearing" in t.ALERTS_TOOL_DESCRIPTION


@pytest.mark.parametrize(
    "kwargs,code",
    [
        ({}, "invalid_geometry"),
        ({"bbox": BBOX, "geometry": {"type": "Polygon", "coordinates": []}}, "invalid_geometry"),
        ({"bbox": [7, 6, 7.01]}, "invalid_geometry"),
        ({"bbox": [7, 6, float("nan"), 6.01]}, "invalid_geometry"),
        ({"bbox": [7, 6, True, 6.01]}, "invalid_geometry"),
        ({"bbox": [7.01, 6, 7.0, 6.01]}, "invalid_geometry"),
        ({"bbox": [0, 0, 5, 5]}, "area_too_large"),
        ({"bbox": [7, 95, 7.1, 95.1]}, "out_of_coverage"),
        ({"geometry": "not json"}, "invalid_geometry"),
        ({"geometry": {"type": "Point", "coordinates": [7, 6]}}, "invalid_geometry"),
    ],
)
def test_area_validation(kwargs, code):
    with pytest.raises(t.ToolError) as e:
        t.area_to_geometry(**kwargs)
    assert e.value.code == code and e.value.hint
    p = json.loads(str(e.value))
    assert p["ok"] is False and p["error"]["code"] == code


def test_area_accepts_bbox_feature_and_json_string():
    sq = {"type": "Polygon", "coordinates": [[[7, 6], [7.01, 6], [7.01, 6.01], [7, 6.01], [7, 6]]]}
    for kw in ({"bbox": BBOX}, {"geometry": sq}, {"geometry": {"type": "Feature", "properties": {}, "geometry": sq}}, {"geometry": json.dumps(sq)}):
        geom, _ = t.area_to_geometry(**kw)
        assert geom.bounds == (7.0, 6.0, 7.01, 6.01)


def test_check_returns_compact_structured_result_through_the_shared_pipeline(monkeypatch):
    monkeypatch.setattr(hansen, "read_window", fake_read)
    calls = []
    real = main.run_check

    async def spy(req):
        calls.append(req)
        return await real(req)

    monkeypatch.setattr(main, "run_check", spy)
    out = run(t.check_deforestation(bbox=BBOX))
    assert len(calls) == 1  # the HTTP pipeline, not a copy
    assert out["ok"] is True and out["loss_ha_between"] > 0
    assert "tree cover loss" in out["summary"] and "not a legal finding" in out["summary"]
    assert "not legal deforestation" in out["measures"] and "EUDR" in out["not_for"]
    assert "method" not in out and len(json.dumps(out, indent=2)) <= t.MAX_OUTPUT_CHARS
    assert out["recent_activity"]["available"] is False  # network blocked: reported as unavailable, not zero
    assert "unknown" in out["summary"]


def test_include_recent_false_is_honoured(monkeypatch):
    monkeypatch.setattr(hansen, "read_window", fake_read)
    out = run(t.check_deforestation(bbox=BBOX, include_recent=False))
    assert out["recent_activity"] == {"requested": False}


@pytest.mark.parametrize(
    "kwargs,code",
    [
        ({"from_year": 2025, "to_year": 2021}, "invalid_years"),
        ({"from_year": 1999}, "invalid_years"),
        ({"to_year": 2099}, "invalid_years"),
        ({"from_year": "2020"}, "invalid_years"),
        ({"min_canopy": 0}, "invalid_input"),
        ({"min_canopy": 101}, "invalid_input"),
    ],
)
def test_check_validates_parameters(kwargs, code):
    with pytest.raises(t.ToolError) as e:
        run(t.check_deforestation(bbox=BBOX, **kwargs))
    assert e.value.code == code


def _fires_block(n):
    return {
        "requested": True, "available": True, "as_of": "2026-12-12", "alert_source": "gfw_integrated_alerts", "alert_freshest_date": "2026-12-02",
        "alerts": {"available": True, "source": "gfw_integrated_alerts", "days": 30, "alert_ha_in_window": 2.5, "freshest_alert_date": "2026-12-02", "note": "x" * 3000},
        "dist_alert": {"available": False},
        "fires": {"available": True, "source": "VIIRS_NOAA21_NRT", "days": 7, "count": n, "latest_detection_date": "2026-12-11",
                  "fires": [{"latitude": 6.0 + i / 1e4, "longitude": 7.0, "acq_date": "2026-12-11", "confidence": "n", "frp": 1.2, "note": "y" * 40} for i in range(n)]},
        "note": "n",
    }


def test_recent_alerts_caps_fire_detections(monkeypatch):
    monkeypatch.setattr(recent, "build", lambda *a, **k: _fires_block(500))
    out = run(t.recent_alerts(bbox=BBOX))
    f = out["recent_activity"]["fires"]
    assert f["count"] == 500 and len(f["detections"]) == t.MAX_FIRES and f["detections_truncated"] is True
    assert "alerts are hints" in out["summary"].lower() or "hints" in out["summary"]
    assert len(json.dumps(out, indent=2)) <= t.MAX_OUTPUT_CHARS


def test_cap_output_truncates_and_keeps_summary_and_says_so():
    big = {
        "summary": "keep me", "not_for": "keep me too", "loss_ha_by_year": {str(2001 + i): float(i) for i in range(25)},
        "worldcover2020": {"available": True, "pad": "z" * 5000},
        "recent_activity": {"alerts": {"available": True, "source": "s", "alert_ha_in_window": 1, "freshest_alert_date": "d", "pad": "a" * 5000},
                            "fires": {"count": 9, "detections": [{"x": "q" * 500}] * 40, "detections_truncated": False}},
    }
    out = t.cap_output(big, limit=2500)
    assert len(json.dumps(out, indent=2)) <= 2500
    assert out["truncated"] is True and "dropped" in out["truncated_note"] and "fire detections" in out["truncated_note"]
    assert out["summary"] == "keep me" and out["not_for"] == "keep me too"
    small = {"summary": "s"}
    assert "truncated" not in t.cap_output(small)


def test_upstream_busy_becomes_structured_error(monkeypatch):
    monkeypatch.setattr(hansen, "read_window", fake_read)
    from app import limits

    def busy(*a, **k):
        raise limits.ApiError(503, "server_busy", "server is busy, retry shortly")

    monkeypatch.setattr(main, "run_check", busy)
    with pytest.raises(t.ToolError) as e:
        run(t.check_deforestation(bbox=BBOX))
    assert e.value.code == "server_busy"


def test_coverage_info_is_honest_and_bounded():
    c = t.coverage_info()
    assert c["ok"] and c["tested_alert_regions"]["tested_on"] == "2026-12-12"
    assert any("EUDR" in x for x in c["does_not_prove"]) and any("deforestation" in x for x in c["does_not_prove"])
    assert c["limits"]["max_bbox_side_degrees"] == hansen.MAX_SIDE_DEG
    assert "Germany" in c["tested_alert_regions"]["no_alert_data_in_any_gfw_source"]
    assert len(json.dumps(c, indent=2)) <= t.MAX_OUTPUT_CHARS
