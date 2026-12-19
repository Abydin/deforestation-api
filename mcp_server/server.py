"""stdio MCP server. A thin shell: input schemas and descriptions here, all logic in deforestation_engine.agent_tools,
which calls the same pipeline as the HTTP API.

Run:  python -m mcp_server
"""
from typing import Annotated, Any, Dict, List, Literal, Optional, Union

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError as McpToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from deforestation_engine import agent_tools as tools
from deforestation_engine import hansen, recent

INSTRUCTIONS = (
    "Tree cover loss checks for plots worldwide (60S to 80N). Results are satellite-detected tree cover loss, not legal "
    "deforestation, and not enough alone for EUDR. Quote the `summary` field; do not say an area is deforestation-free or "
    "compliant. Call coverage_info if unsure what is covered."
)

mcp = FastMCP("deforestation-api", instructions=INSTRUCTIONS)
_READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)

Bbox = Annotated[
    Optional[List[float]],
    Field(description="[min_lon, min_lat, max_lon, max_lat] in degrees, longitude first. At most 1 degree wide and tall. Use this OR geometry.", min_length=4, max_length=4),
]
Geometry = Annotated[
    Optional[Union[Dict[str, Any], str]],
    Field(description="GeoJSON Polygon or MultiPolygon (lon/lat), or a Feature wrapping one, or a JSON string of it. Use this OR bbox."),
]


def _wrap(exc):
    return McpToolError(str(exc))


@mcp.tool(name="check_deforestation", description=tools.CHECK_TOOL_DESCRIPTION, annotations=_READ_ONLY)
async def check_deforestation(
    bbox: Bbox = None,
    geometry: Geometry = None,
    from_year: Annotated[int, Field(description="Baseline year; loss is counted AFTER it (2020 is the EUDR cut-off).", ge=2000, le=hansen.LATEST_YEAR)] = 2020,
    to_year: Annotated[Optional[int], Field(description=f"End year, default {hansen.LATEST_YEAR} (latest Hansen year).", ge=2001, le=hansen.LATEST_YEAR)] = None,
    min_canopy: Annotated[int, Field(description="Canopy percent in 2000 that counts as forest. Results swing with this.", ge=1, le=100)] = 30,
    include_recent: Annotated[bool, Field(description="Also fetch recent alerts and fires (slower, needs network). false skips them.")] = True,
    include_jrc: Annotated[bool, Field(description="Also compare with the EU JRC 2020 forest map (the EUDR reference map). false skips it.")] = True,
    include_natural_forest: Annotated[bool, Field(description="Also run the Natural Forests of the World 2020 check (natural forest versus plantation and tree crops, Google DeepMind and WRI). A model estimate; licence terms unresolved, see DATA-LICENCES.md. false skips it.")] = True,
    include_forest_typology: Annotated[bool, Field(description="Also run the Forest Typology (ForTy) v2 beta annual check (Google DeepMind and WRI): forest type in from_year and to_year (clamped into 2017 to 2025) and natural forest classed as plantation, tree crops or other land by to_year. A BETA with no published accuracy for the series; class changes are not validated change; licence unverified at source, see DATA-LICENCES.md. false skips it.")] = True,
    typology_years: Annotated[Optional[List[int]], Field(description="Opt in to a year-by-year table of forest type areas: years from 2017 to 2025, at most 9, slower (one more tile set per year). Default reads only from_year and to_year.", max_length=9)] = None,
) -> Dict[str, Any]:
    try:
        return await tools.check_deforestation(bbox, geometry, from_year, to_year, min_canopy, include_recent, include_jrc, include_natural_forest, include_forest_typology, typology_years)
    except tools.ToolError as e:
        raise _wrap(e)


@mcp.tool(name="check_many", description=tools.MANY_TOOL_DESCRIPTION, annotations=_READ_ONLY)
async def check_many(
    geojson: Annotated[Optional[Union[Dict[str, Any], str]], Field(description="GeoJSON FeatureCollection of Polygon, MultiPolygon or Point features (or a JSON string of it). Use this OR csv.")] = None,
    csv: Annotated[Optional[str], Field(description="CSV text: id,lat,lon[,radius_m], latitude first, header optional. Use this OR geojson.")] = None,
    from_year: Annotated[int, Field(description="Baseline year; loss is counted AFTER it (2020 is the EUDR cut-off).", ge=2000, le=hansen.LATEST_YEAR)] = 2020,
    to_year: Annotated[Optional[int], Field(description=f"End year, default {hansen.LATEST_YEAR}.", ge=2001, le=hansen.LATEST_YEAR)] = None,
    min_canopy: Annotated[int, Field(description="Canopy percent in 2000 that counts as forest.", ge=1, le=100)] = 30,
    include_recent: Annotated[bool, Field(description="Also fetch recent alerts and fires for every plot (much slower for a big batch).")] = False,
    shape: Annotated[Literal["circle", "square"], Field(description="Shape made around a point.")] = "circle",
    default_radius_m: Annotated[float, Field(description="Radius in metres for points that carry none.", ge=1, le=25000)] = 100.0,
    include_forest_typology: Annotated[bool, Field(description="Also run the Forest Typology v2 beta check for every plot (a beta, licence unverified at source). false skips it.")] = True,
) -> Dict[str, Any]:
    try:
        return await tools.check_many(geojson, csv, from_year, to_year, min_canopy, include_recent, shape, default_radius_m, include_forest_typology)
    except tools.ToolError as e:
        raise _wrap(e)


@mcp.tool(name="recent_alerts", description=tools.ALERTS_TOOL_DESCRIPTION, annotations=_READ_ONLY)
async def recent_alerts(
    bbox: Bbox = None,
    geometry: Geometry = None,
    alert_days: Annotated[int, Field(description="Look-back window for forest alerts, in days.", ge=1, le=365)] = recent.DEFAULT_ALERT_DAYS,
    fires_days: Annotated[int, Field(description="Look-back window for active fires, in days.", ge=1, le=10)] = recent.DEFAULT_FIRES_DAYS,
) -> Dict[str, Any]:
    try:
        return await tools.recent_alerts(bbox, geometry, alert_days, fires_days)
    except tools.ToolError as e:
        raise _wrap(e)


@mcp.tool(name="coverage_info", description=tools.COVERAGE_TOOL_DESCRIPTION, annotations=_READ_ONLY)
def coverage_info() -> Dict[str, Any]:
    return tools.coverage_info()


def main():
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
