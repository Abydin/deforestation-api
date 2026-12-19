"""MCP server wiring. Needs the optional SDK (Python 3.10+, requirements-mcp.txt); skipped without it."""
import asyncio
import json

import pytest

pytest.importorskip("mcp")

from mcp.server.fastmcp.exceptions import ToolError  # noqa: E402

from deforestation_engine import agent_tools as t  # noqa: E402
from deforestation_engine import hansen  # noqa: E402
from mcp_server.server import mcp  # noqa: E402
from test_api import fake_read  # noqa: E402


def run(coro):
    return asyncio.run(coro)


def tools():
    return {x.name: x for x in run(mcp.list_tools())}


def test_four_tools_with_honest_descriptions_and_schemas():
    ts = tools()
    assert set(ts) == {"check_deforestation", "check_many", "recent_alerts", "coverage_info"}
    assert "not legal deforestation" in ts["check_deforestation"].description.lower()
    assert "EUDR" in ts["check_deforestation"].description
    props = ts["check_deforestation"].inputSchema["properties"]
    assert {"bbox", "geometry", "from_year", "to_year", "min_canopy", "include_recent"} <= set(props)
    assert props["min_canopy"]["maximum"] == 100 and props["from_year"]["minimum"] == 2000
    assert all(x.annotations and x.annotations.readOnlyHint for x in ts.values())
    assert set(ts["recent_alerts"].inputSchema["properties"]) == {"bbox", "geometry", "alert_days", "fires_days"}


def test_schema_rejects_out_of_range_before_the_tool_runs():
    with pytest.raises(ToolError):
        run(mcp.call_tool("check_deforestation", {"bbox": [7, 6, 7.01, 6.01], "min_canopy": 500}))
    with pytest.raises(ToolError):
        run(mcp.call_tool("check_deforestation", {"bbox": [7, 6, 7.01]}))


def test_call_check_returns_structured_json(monkeypatch):
    monkeypatch.setattr(hansen, "read_window", fake_read)
    res = run(mcp.call_tool("check_deforestation", {"bbox": [7.0, 6.0, 7.01, 6.01]}))
    content = res[0] if isinstance(res, tuple) else res
    text = content[0].text if isinstance(content, list) else content.text
    out = json.loads(text)
    assert out["ok"] and "tree cover loss" in out["summary"] and out["loss_ha_between"] > 0


def test_tool_errors_carry_code_and_hint():
    with pytest.raises(ToolError) as e:
        run(mcp.call_tool("check_deforestation", {"bbox": [0, 0, 5, 5]}))
    msg = str(e.value)
    assert "area_too_large" in msg and "hint" in msg


def test_coverage_info_over_mcp():
    res = run(mcp.call_tool("coverage_info", {}))
    content = res[0] if isinstance(res, tuple) else res
    text = content[0].text
    assert json.loads(text)["does_not_prove"]


def test_check_many_over_mcp(monkeypatch):
    monkeypatch.setattr(hansen, "read_window", fake_read)
    props = tools()["check_many"].inputSchema["properties"]
    assert {"geojson", "csv", "from_year", "to_year", "min_canopy", "include_recent", "shape", "default_radius_m"} <= set(props)
    res = run(mcp.call_tool("check_many", {"csv": "a,6.0,7.0\nb,6.1,7.1", "include_recent": False}))
    content = res[0] if isinstance(res, tuple) else res
    out = json.loads(content[0].text)
    assert out["ok"] and out["summary"]["plots_checked"] == 2


def test_check_many_errors_carry_code_and_hint():
    with pytest.raises(ToolError) as e:
        run(mcp.call_tool("check_many", {"csv": "a,6,7", "default_radius_m": 0}))
    with pytest.raises(ToolError) as e2:
        run(mcp.call_tool("check_many", {}))
    assert "invalid_input" in str(e2.value) and "hint" in str(e2.value)


def test_forest_typology_option_is_exposed_defaults_on_and_reaches_the_pipeline(monkeypatch):
    import numpy as np

    from deforestation_engine import forest_typology as ft

    ts = tools()
    p = ts["check_deforestation"].inputSchema["properties"]
    assert p["include_forest_typology"]["default"] is True and "BETA" in p["include_forest_typology"]["description"]
    assert p["typology_years"]["anyOf"][0]["maxItems"] == 9
    assert ts["check_many"].inputSchema["properties"]["include_forest_typology"]["default"] is True
    assert "Forest Typology" in ts["check_deforestation"].description and "not validated change" in ts["check_deforestation"].description
    monkeypatch.setattr(hansen, "read_window", fake_read)
    seen = []

    def reads(year, x, y, r, c):
        seen.append(year)
        return np.zeros((r * 3, c * 3), dtype=np.uint8), False

    monkeypatch.setattr(ft, "read_labels", reads)
    args = {"bbox": [7.0, 6.0, 7.01, 6.01], "include_recent": False, "include_jrc": False, "include_natural_forest": False}
    def call(extra):
        out = run(mcp.call_tool("check_deforestation", {**args, **extra}))
        data = out[1] if isinstance(out, tuple) else out
        return data["result"] if "result" in data else data

    payload = call({})
    assert sorted(set(seen)) == [2020, 2025] and payload["forest_typology"]["beta"] is True
    seen.clear()
    off = call({"include_forest_typology": False})
    assert seen == [] and "forest_typology" not in off
