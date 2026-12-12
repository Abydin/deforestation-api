import asyncio
import os
from typing import Literal, Optional

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from shapely.geometry import shape

from . import hansen, limits, nasa, recent, worldcover

app = FastAPI(title="Global deforestation check API", version="0.2.0")

# Public read-only API with no cookies or credentials, so any origin may call it.
# Set CORS_ORIGINS="https://a.example,https://b.example" to restrict.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in os.environ.get("CORS_ORIGINS", "*").split(",") if o.strip()],
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type"],
)

MAX_SIDE_DEG = 1.0  # refuse polygons whose bounding box is wider or taller than this

METHOD = {
    "dataset": "UMD/Hansen Global Forest Change v1.13 (2000 to 2025), 30 m",
    "measures": "tree cover loss, not legal deforestation. Plantation harvest and fire count as loss.",
    "forest_definition": "tree canopy of at least min_canopy percent in 2000; tree cover gain after 2000 is ignored",
    "not_for": "formal regulatory due diligence on its own (EUDR, for example, uses the FAO forest definition and the EU JRC 2020 forest map). Coverage is worldwide between 80N and 60S, but accuracy varies by biome.",
    "disagreement_rule": (
        f"datasets_disagree is true when Hansen forest at 2020 and WorldCover tree cover at 2020 differ by more than "
        f"{int(worldcover.DISAGREE_REL * 100)} percent of the larger figure and by more than {worldcover.DISAGREE_ABS_HA:g} ha. "
        "It is a warning to check the plot, not a verdict on which dataset is right."
    ),
    "freshness": {
        "hansen_loss": "annual, loss years 2001 to 2025; the newest loss year is a partial-evidence year, not near real time",
        "worldcover_baseline": "a single 2020 snapshot",
        "alerts": "GFW integrated alerts are daily and RADD about weekly, in the tropics only (integrated 30N to 30S, RADD humid tropics); the source used and its freshest date are recent_activity.alert_source and alert_freshest_date",
        "dist_alert": "last resort when no GFW source has data; days behind the present, needs an Earthdata login; freshest date in recent_activity.dist_alert",
        "fires": "hours behind the present; the freshest detection date is in recent_activity.fires",
    },
}


WORLDCOVER_NOTE = {
    "dataset": "ESA WorldCover 2020 v100, 10 m, class 10 (tree cover). A 2020 snapshot, optional comparison only.",
    "forest_definition": "WorldCover forest = land cover class 10. A Hansen 30 m pixel counts as WorldCover forest when at least 5 of its 9 ten-metre pixels are class 10.",
    "loss_after_2020": "Hansen loss after 2020 (canopy >= min_canopy in 2000), split by whether the pixel is WorldCover forest. Hansen and WorldCover use different definitions and sensors, so they disagree; neither is ground truth.",
}


FIRES_NOTE = {
    "dataset": "NASA FIRMS VIIRS active fire detections (375 m), near real time, source set by FIRMS_SOURCE",
    "measures": "thermal anomalies seen by satellite in the last N days. A fire is not proof of deforestation, and clearing without fire is not seen.",
}

DIST_NOTE = {
    "dataset": "NASA OPERA DIST-ALERT from HLS (Landsat and Sentinel-2), 30 m, updated within days",
    "measures": "vegetation cover loss alerts, not legal deforestation. Needs a server-side Earthdata login. Status code mapping unverified.",
}


class CheckRequest(BaseModel):
    geometry: dict = Field(..., description="GeoJSON Polygon or MultiPolygon, EPSG:4326")
    from_year: int = Field(2020, description="Baseline year, e.g. 2020 for the EUDR cut-off")
    to_year: int = Field(hansen.LATEST_YEAR, description="End year")
    min_canopy: int = Field(30, ge=1, le=100)
    baseline: Optional[Literal["worldcover2020", "none"]] = Field(
        "worldcover2020",
        description='ESA WorldCover 2020 tree-cover baseline, on by default. Send "none" or null to skip it. '
        "Asking for it explicitly needs to_year > 2020; left on by default with an earlier to_year it is skipped.",
    )
    recent_activity: bool = Field(True, description="Include forest alerts and FIRMS fires for the polygon. false skips them.")
    alert_days: int = Field(recent.DEFAULT_ALERT_DAYS, ge=1, le=365, description="Look-back window in days for GFW integrated and RADD alerts")
    alert_source: Literal[recent.ALERT_SOURCES] = Field(
        "auto", description="auto tries gfw_integrated_alerts, then wur_radd_alerts, then opera_dist_alert, and uses the first that returns data. Name one to use only that source."
    )
    dist_days: int = Field(recent.DEFAULT_DIST_DAYS, ge=1, le=90, description="DIST-ALERT look-back window in days (used only when it is the alert source)")
    fires_days: int = Field(
        recent.DEFAULT_FIRES_DAYS, ge=1, le=nasa.RECENT_FIRES_MAX_DAYS, description="FIRMS fires look-back window in days"
    )
    fires_source: Optional[Literal[nasa.FIRMS_SOURCES]] = Field(
        None, description=f"FIRMS source; default {nasa.FIRMS_SOURCE} (server FIRMS_SOURCE)"
    )


def parse_geometry(geometry: dict):
    """Validate a GeoJSON Polygon/MultiPolygon and the bbox cap. Raises HTTPException 422."""
    if geometry.get("type") not in ("Polygon", "MultiPolygon"):
        raise HTTPException(422, "geometry must be a GeoJSON Polygon or MultiPolygon")
    try:
        geom = shape(geometry)
    except Exception:
        raise HTTPException(422, "geometry is not valid GeoJSON")
    if geom.is_empty or not geom.is_valid:
        raise HTTPException(422, "geometry is empty or self-intersecting")
    minx, miny, maxx, maxy = geom.bounds
    if not (-180 <= minx and maxx <= 180 and -60 <= miny and maxy <= 80):
        raise HTTPException(422, "coordinates must be lon -180..180, lat -60..80 (Hansen coverage)")
    if (maxx - minx) > MAX_SIDE_DEG or (maxy - miny) > MAX_SIDE_DEG:
        raise HTTPException(422, f"polygon bounding box is larger than {MAX_SIDE_DEG} degrees; split it")
    return geom


class FiresRequest(BaseModel):
    geometry: dict = Field(..., description="GeoJSON Polygon or MultiPolygon, EPSG:4326")
    days: int = Field(5, ge=1, le=nasa.FIRMS_MAX_DAYS, description="Look-back window in days (FIRMS allows 1 to 5)")


class DistRequest(BaseModel):
    geometry: dict = Field(..., description="GeoJSON Polygon or MultiPolygon, EPSG:4326")
    days: int = Field(30, ge=1, le=90)


async def _upstream(fn, *args):
    try:
        return await limits.run_guarded(fn, *args)
    except nasa.CredentialsMissing as e:
        raise HTTPException(503, str(e))
    except nasa.UpstreamError as e:
        raise HTTPException(502, str(e))


@app.post("/v1/fires", dependencies=[Depends(limits.rate_limit)])
async def fires(req: FiresRequest):
    geom = parse_geometry(req.geometry)
    res = await _upstream(nasa.active_fires, geom, req.days)
    return {**res, "method": FIRES_NOTE}


@app.post("/v1/dist-alerts", dependencies=[Depends(limits.rate_limit)])
async def dist_alerts(req: DistRequest):
    geom = parse_geometry(req.geometry)
    res = await _upstream(nasa.dist_alerts, geom, req.days)
    return {**{k: (round(v, 3) if isinstance(v, float) else v) for k, v in res.items()}, "method": DIST_NOTE}


@app.get("/health")
def health():
    return {"ok": True}


async def _recent(req, geom):
    """Never raises: a busy server or a timeout just marks recent_activity unavailable."""
    try:
        return await limits.run_guarded(
            recent.build, geom, req.dist_days, req.fires_days, req.fires_source, req.alert_days, req.alert_source,
            timeout=limits.RECENT_TIMEOUT_S, sem=limits.recent_slots,
        )
    except HTTPException as e:
        return recent.unavailable(str(e.detail))
    except Exception as e:  # noqa: BLE001
        return recent.unavailable(f"unexpected error ({type(e).__name__})")


def _baseline_block(req, res):
    """Returns (worldcover2020 block or None, datasets_disagree, disagreement_note)."""
    explicit = "baseline" in req.model_fields_set
    if req.baseline in (None, "none"):
        return None, None, None
    if req.to_year <= 2020 and not explicit:
        return {"available": False, "reason": "baseline skipped: to_year is not after 2020", "note": WORLDCOVER_NOTE}, None, None
    wc, err = res.pop("worldcover", None), res.pop("worldcover_error", None)
    if wc is None:
        reason = err or "WorldCover comparison was not computed"
        return {"available": False, "reason": reason, "note": WORLDCOVER_NOTE}, None, None
    disagree, note = worldcover.disagreement(
        wc["hansen_forest_ha_2020"], wc["worldcover_forest_ha_2020"], req.min_canopy
    )
    block = {"available": True, **{k: round(v, 3) for k, v in wc.items()}, "note": WORLDCOVER_NOTE}
    return block, disagree, note


@app.post("/v1/check", dependencies=[Depends(limits.rate_limit)])
async def check(req: CheckRequest):
    if not (2000 <= req.from_year < req.to_year <= hansen.LATEST_YEAR):
        raise HTTPException(422, f"need 2000 <= from_year < to_year <= {hansen.LATEST_YEAR}")
    explicit = "baseline" in req.model_fields_set
    if explicit and req.baseline == "worldcover2020" and req.to_year <= 2020:
        raise HTTPException(422, "baseline worldcover2020 needs to_year > 2020")
    geom = parse_geometry(req.geometry)
    use_baseline = req.baseline == "worldcover2020" and req.to_year > 2020
    recent_job = _recent(req, geom) if req.recent_activity else asyncio.sleep(0, recent.unavailable("not requested"))
    res, recent_block = await asyncio.gather(
        limits.run_guarded(hansen.analyse, geom, req.min_canopy, req.from_year, req.to_year, "worldcover2020" if use_baseline else None),
        recent_job,
    )
    wc_block, disagree, note = _baseline_block(req, res)
    out = {
        "from_year": req.from_year,
        "to_year": req.to_year,
        "min_canopy": req.min_canopy,
        **{k: (round(v, 3) if isinstance(v, float) else v) for k, v in res.items() if k != "loss_ha_by_year"},
        "loss_ha_by_year": {str(y): round(v, 3) for y, v in res["loss_ha_by_year"].items()},
        "datasets_disagree": disagree,
        "disagreement_note": note,
        "recent_activity": recent_block,
        "method": METHOD,
    }
    if wc_block is not None:
        out["worldcover2020"] = wc_block
    return out


# The drawing page. Mounted last so the API routes above win.
WEB_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
if os.path.isdir(WEB_DIR):
    app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
