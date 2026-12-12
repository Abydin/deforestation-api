from typing import Literal, Optional

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from shapely.geometry import shape

from . import hansen

app = FastAPI(title="Deforestation check API", version="0.1.0")

MAX_SIDE_DEG = 1.0  # refuse polygons whose bounding box is wider or taller than this

METHOD = {
    "dataset": "UMD/Hansen Global Forest Change v1.13 (2000 to 2025), 30 m",
    "measures": "tree cover loss, not legal deforestation. Plantation harvest and fire count as loss.",
    "forest_definition": "tree canopy of at least min_canopy percent in 2000; tree cover gain after 2000 is ignored",
    "not_for": "formal EUDR due diligence on its own. EUDR uses the FAO forest definition and the EU JRC 2020 forest map.",
}


WORLDCOVER_NOTE = {
    "dataset": "ESA WorldCover 2020 v100, 10 m, class 10 (tree cover). A 2020 snapshot, optional comparison only.",
    "forest_definition": "WorldCover forest = land cover class 10. A Hansen 30 m pixel counts as WorldCover forest when at least 5 of its 9 ten-metre pixels are class 10.",
    "loss_after_2020": "Hansen loss after 2020 (canopy >= min_canopy in 2000), split by whether the pixel is WorldCover forest. Hansen and WorldCover use different definitions and sensors, so they disagree; neither is ground truth.",
}


class CheckRequest(BaseModel):
    geometry: dict = Field(..., description="GeoJSON Polygon or MultiPolygon, EPSG:4326")
    from_year: int = Field(2020, description="Baseline year, e.g. 2020 for the EUDR cut-off")
    to_year: int = Field(hansen.LATEST_YEAR, description="End year")
    min_canopy: int = Field(30, ge=1, le=100)
    baseline: Optional[Literal["worldcover2020"]] = Field(
        None, description="Optional: add an ESA WorldCover 2020 forest baseline comparison (needs to_year > 2020)"
    )


@app.get("/health")
def health():
    return {"ok": True}


@app.post("/v1/check")
def check(req: CheckRequest):
    if not (2000 <= req.from_year < req.to_year <= hansen.LATEST_YEAR):
        raise HTTPException(422, f"need 2000 <= from_year < to_year <= {hansen.LATEST_YEAR}")
    if req.baseline and req.to_year <= 2020:
        raise HTTPException(422, "baseline worldcover2020 needs to_year > 2020")
    if req.geometry.get("type") not in ("Polygon", "MultiPolygon"):
        raise HTTPException(422, "geometry must be a GeoJSON Polygon or MultiPolygon")
    try:
        geom = shape(req.geometry)
    except Exception:
        raise HTTPException(422, "geometry is not valid GeoJSON")
    if geom.is_empty or not geom.is_valid:
        raise HTTPException(422, "geometry is empty or self-intersecting")
    minx, miny, maxx, maxy = geom.bounds
    if not (-180 <= minx and maxx <= 180 and -60 <= miny and maxy <= 80):
        raise HTTPException(422, "coordinates must be lon -180..180, lat -60..80 (Hansen coverage)")
    if (maxx - minx) > MAX_SIDE_DEG or (maxy - miny) > MAX_SIDE_DEG:
        raise HTTPException(422, f"polygon bounding box is larger than {MAX_SIDE_DEG} degrees; split it")
    res = hansen.analyse(geom, req.min_canopy, req.from_year, req.to_year, req.baseline)
    wc = res.pop("worldcover", None)
    out = {
        "from_year": req.from_year,
        "to_year": req.to_year,
        "min_canopy": req.min_canopy,
        **{k: (round(v, 3) if isinstance(v, float) else v) for k, v in res.items() if k != "loss_ha_by_year"},
        "loss_ha_by_year": {str(y): round(v, 3) for y, v in res["loss_ha_by_year"].items()},
        "method": METHOD,
    }
    if wc is not None:
        out["worldcover2020"] = {**{k: round(v, 3) for k, v in wc.items()}, "note": WORLDCOVER_NOTE}
    return out
