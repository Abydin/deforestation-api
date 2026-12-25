import asyncio
import contextlib
import datetime
import hashlib
import json
import logging
import os
import threading
import time
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, FastAPI, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from shapely.geometry import shape
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.gzip import GZipMiddleware
from starlette.routing import Match, Mount

from . import __version__, apidocs, batch, cloudcover, config, discovery, forest_typology, hansen, imagery, jrc, limits, nasa, natural_forest, optiondocs, overlays, recent, report, seo, worldcover
from .errors import ERROR_CODES, INTERNAL_MESSAGE, TIMEOUT_MESSAGE, ApiError, error_block, register_error_codes
from .metering import default_meter, meter_for
from .publicmode import BodyLimit, DynamicCORS, ErrorGuard, PublicModeHeader, SecurityHeaders
from .summary import summarize_check

@contextlib.asynccontextmanager
async def _lifespan(_app):
    """Say at startup that the rate limit, the in-flight cap and the concurrency slots live in this process's memory."""
    log = logging.getLogger("uvicorn.error")
    log.info(
        "limits are per process (in memory): rate limit %s per minute per client, %s concurrent analyses, %s in flight per client; "
        "run exactly one worker, or the effective limits multiply by the worker count",
        config.rate_limit_per_min(), limits.MAX_CONCURRENT, limits.inflight_cap(),
    )
    workers = os.environ.get("WEB_CONCURRENCY", "").strip()
    if workers.isdigit() and int(workers) > 1:
        log.warning("WEB_CONCURRENCY=%s: every worker keeps its own rate limits and caps, so they are %sx looser than configured; use one worker", workers, workers)
    yield


router = APIRouter()  # every engine route; create_app() puts it on an app, then any extra routers, then the static files


async def _http_error(request: Request, exc: StarletteHTTPException):
    """Keep the old `detail` string and add the machine-readable `error` block."""
    return JSONResponse(
        {"detail": exc.detail, "error": error_block(exc), **getattr(exc, "extra", {})}, status_code=exc.status_code, headers=getattr(exc, "headers", None)
    )


async def _unexpected_error(request: Request, exc: Exception):
    """Last-resort net behind ErrorGuard (which normally answers first, with every header). Same body; the traceback goes to the log only."""
    logging.getLogger("uvicorn.error").error("unhandled %s on %s %s", type(exc).__name__, request.method, request.url.path, exc_info=exc)
    message = INTERNAL_MESSAGE
    error = {"code": "internal_error", "message": message, "hint": ERROR_CODES["internal_error"]}
    return JSONResponse({"detail": message, "error": error}, status_code=500)


async def _validation_error(request: Request, exc: RequestValidationError):
    problems = exc.errors()
    # the route that matched, not the URL: under a sub-app mount (host.mount("/engine", app)) the URL carries the mount prefix
    route = request.scope.get("route")
    if (getattr(route, "path", None) or request.url.path).startswith(request.app.state.redact_422):
        # a rejected checkout/claim body holds an email, a claim token or a key: never echo it back
        problems = [{k: v for k, v in p.items() if k not in ("input", "ctx")} for p in problems]
    first = problems[0] if problems else {}
    where = ".".join(str(p) for p in first.get("loc", ()) if p != "body")
    message = f"{where}: {first.get('msg', 'invalid request')}" if where else first.get("msg", "invalid request")
    error = {"code": "invalid_input", "message": message, "hint": "Fix the named field; the full schema is at /openapi.json."}
    return JSONResponse({"detail": jsonable_encoder(problems), "error": error}, status_code=422)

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
    "jrc_disagreement_rule": (
        f"jrc_gfc2020.datasets_disagree uses the same rule against the EU JRC GFC2020 forest map: more than "
        f"{int(worldcover.DISAGREE_REL * 100)} percent of the larger figure and more than {worldcover.DISAGREE_ABS_HA:g} ha. "
        "It does not change datasets_disagree, which stays Hansen against WorldCover. It is a warning, not a verdict."
    ),
    "natural_forest": (
        "natural_forest_2020 uses the Natural Forests of the World 2020 v1.0 probability map (Google DeepMind and WRI, 10 m) to separate natural forest "
        f"from plantations and tree crops. Natural forest means a probability of at least {natural_forest.THRESHOLD}, the threshold the authors report as "
        "most accurate overall (92 percent in their global validation). It is a model estimate for 2020, accuracy varies by region, and it is not an "
        "EUDR forest definition or legal proof. Licence terms are unresolved, see DATA-LICENCES.md."
    ),
    "forest_typology": (
        "forest_typology uses the Forest Typology (ForTy) v2 beta annual series 2017 to 2025 (Nature Trace, Google DeepMind and WRI, 10 m) to show area by forest type "
        "in the baseline year and the end year, and natural forest (primary or naturally regenerating) that is classed as planted forest, plantation forest, tree crops "
        "or other land in the end year. It is a BETA: no accuracy statement is published for the annual series, planted forest was the weakest class in the 2020 validation, "
        "and a class change between two years is not validated change (change_validated is false). Not legal proof and not an EUDR forest definition. "
        "Licence UNVERIFIED at source, see DATA-LICENCES.md."
    ),
    "freshness": {
        "hansen_loss": "annual, loss years 2001 to 2025; the newest loss year is a partial-evidence year, not near real time",
        "worldcover_baseline": "a single 2020 snapshot",
        "jrc_baseline": "EU JRC GFC2020 v4, a single snapshot for the 31 December 2020 cut-off",
        "natural_forest_baseline": "Natural Forests of the World v1.0, a single model estimate for 2020",
        "forest_typology": "ForTy v2 beta, one model estimate per year, 2017 to 2025 (years outside that range are clamped and the block says so)",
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
    model_config = {"json_schema_extra": {"examples": [discovery.CHECK_EXAMPLE_REQUEST]}}

    geometry: dict = Field(..., description=optiondocs.text("geometry"), examples=[discovery.EXAMPLE_POLYGON])
    from_year: int = Field(2020, ge=2000, description=optiondocs.text("from_year"), examples=[2020])
    to_year: int = Field(hansen.LATEST_YEAR, le=hansen.LATEST_YEAR, description=optiondocs.text("to_year"), examples=[hansen.LATEST_YEAR])
    min_canopy: int = Field(30, ge=1, le=100, description=optiondocs.text("min_canopy"), examples=[30])
    baseline: Optional[Literal["worldcover2020", "none"]] = Field("worldcover2020", description=optiondocs.text("baseline"))
    jrc_baseline: bool = Field(True, description=optiondocs.text("jrc_baseline"))
    natural_forest_baseline: bool = Field(True, description=optiondocs.text("natural_forest_baseline"))
    forest_typology_baseline: bool = Field(True, description=optiondocs.text("forest_typology_baseline"))
    typology_years: Optional[List[int]] = Field(None, max_length=forest_typology.MAX_YEARS, description=optiondocs.text("typology_years"), examples=[[2017, 2020, 2025]])
    recent_activity: bool = Field(True, description=optiondocs.text("recent_activity"))
    alert_days: int = Field(recent.DEFAULT_ALERT_DAYS, ge=1, le=365, description=optiondocs.text("alert_days"))
    alert_source: Literal[recent.ALERT_SOURCES] = Field("auto", description=optiondocs.text("alert_source"))
    dist_days: int = Field(recent.DEFAULT_DIST_DAYS, ge=1, le=90, description=optiondocs.text("dist_days"))
    fires_days: int = Field(recent.DEFAULT_FIRES_DAYS, ge=1, le=nasa.RECENT_FIRES_MAX_DAYS, description=optiondocs.text("fires_days"))
    fires_source: Optional[Literal[nasa.FIRMS_SOURCES]] = Field(None, description=optiondocs.text("fires_source"))


class ImageryRequest(BaseModel):
    model_config = {"json_schema_extra": {"examples": [discovery.IMAGERY_EXAMPLE_REQUEST]}}

    geometry: dict = Field(..., description=discovery.IMAGERY_FIELD_DOCS["geometry"], examples=[discovery.EXAMPLE_POLYGON])
    from_year: int = Field(2020, ge=2000, description=discovery.IMAGERY_FIELD_DOCS["from_year"], examples=[2020])
    to_year: int = Field(hansen.LATEST_YEAR, le=hansen.LATEST_YEAR, description=discovery.IMAGERY_FIELD_DOCS["to_year"], examples=[hansen.LATEST_YEAR])


class ImageryDatesRequest(BaseModel):
    model_config = {"json_schema_extra": {"examples": [discovery.IMAGERY_DATES_EXAMPLE_REQUEST]}}

    geometry: dict = Field(..., description=discovery.IMAGERY_DATES_FIELD_DOCS["geometry"], examples=[discovery.EXAMPLE_POLYGON])
    date: datetime.date = Field(..., le=datetime.date(2100, 1, 1), description=discovery.IMAGERY_DATES_FIELD_DOCS["date"], examples=["2025-08-01"])
    window_days: int = Field(cloudcover.DEFAULT_WINDOW_DAYS, ge=1, le=cloudcover.MAX_WINDOW_DAYS, description=discovery.IMAGERY_DATES_FIELD_DOCS["window_days"])
    max_cloud: int = Field(cloudcover.DEFAULT_MAX_CLOUD, ge=0, le=100, description=discovery.IMAGERY_DATES_FIELD_DOCS["max_cloud"])
    limit: int = Field(cloudcover.DEFAULT_RESULTS, ge=1, le=cloudcover.MAX_RESULTS, description=discovery.IMAGERY_DATES_FIELD_DOCS["limit"])


def parse_geometry(geometry: dict):
    """Validate a GeoJSON Polygon/MultiPolygon and the bbox cap. Raises ApiError (HTTP 422)."""
    if not isinstance(geometry, dict) or geometry.get("type") not in ("Polygon", "MultiPolygon"):
        raise ApiError(422, "invalid_geometry", "geometry must be a GeoJSON Polygon or MultiPolygon")
    try:
        geom = shape(geometry)
    except Exception:
        raise ApiError(422, "invalid_geometry", "geometry is not valid GeoJSON")
    if geom.is_empty or not geom.is_valid:
        raise ApiError(422, "invalid_geometry", "geometry is empty or self-intersecting")
    minx, miny, maxx, maxy = geom.bounds
    if not (-180 <= minx and maxx <= 180 and -60 <= miny and maxy <= 80):
        raise ApiError(422, "out_of_coverage", "coordinates must be lon -180..180, lat -60..80 (Hansen coverage)")
    limit = config.max_side_deg()
    if (maxx - minx) > limit or (maxy - miny) > limit:
        raise ApiError(
            422, "area_too_large", f"polygon bounding box is larger than {limit:g} degrees; split it",
            hint=f"Split the area into pieces whose bounding box is at most {limit:g} degree wide and tall, and check each piece.",
        )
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
    except nasa.DisabledInPublicMode as e:
        raise ApiError(403, "disabled_in_public_mode", str(e))
    except nasa.CredentialsMissing as e:
        raise ApiError(503, "credentials_missing", str(e))
    except nasa.UpstreamError as e:
        raise ApiError(502, "upstream_unavailable", str(e))


@router.post(
    "/v1/fires", dependencies=[Depends(limits.rate_limit)], tags=["recent"],
    summary="NASA FIRMS active fire detections inside a polygon", description=discovery.FIRES_DESCRIPTION, responses=discovery.ERROR_RESPONSES,
)
async def fires(req: FiresRequest):
    geom = parse_geometry(req.geometry)
    res = await _upstream(nasa.active_fires, geom, req.days)
    return {**res, "method": FIRES_NOTE}


@router.post(
    "/v1/dist-alerts", dependencies=[Depends(limits.rate_limit)], tags=["recent"],
    summary="NASA OPERA DIST-ALERT vegetation disturbance alerts (UNVERIFIED)", description=discovery.DIST_DESCRIPTION, responses=discovery.ERROR_RESPONSES,
)
async def dist_alerts(req: DistRequest):
    geom = parse_geometry(req.geometry)
    res = await _upstream(nasa.dist_alerts, geom, req.days)
    return {**{k: (round(v, 3) if isinstance(v, float) else v) for k, v in res.items()}, "method": DIST_NOTE}


@router.post(
    "/v1/imagery", dependencies=[Depends(limits.imagery_rate_limit)], tags=["check"],
    summary="Before and after satellite imagery suggestions for a polygon (NASA GIBS), no tree cover reads",
    description=discovery.IMAGERY_DESCRIPTION, responses=discovery.IMAGERY_RESPONSES,
)
def imagery_for_plot(req: ImageryRequest):
    """Just the `imagery` block of /v1/check. It reads no raster, so it is fast and takes no worker slot; it still counts against the rate limit."""
    if not (2000 <= req.from_year < req.to_year <= hansen.LATEST_YEAR):
        raise ApiError(422, "invalid_years", f"need 2000 <= from_year < to_year <= {hansen.LATEST_YEAR}")
    geom = parse_geometry(req.geometry)
    return imagery.suggest(geom.centroid.y, req.from_year, req.to_year)


@router.post(
    "/v1/imagery-dates", dependencies=[Depends(limits.imagery_dates_rate_limit)], tags=["check"],
    summary="Nearest less cloudy days of NASA HLS imagery over a polygon (NASA CMR scene metadata)",
    description=discovery.IMAGERY_DATES_DESCRIPTION, responses=discovery.IMAGERY_DATES_RESPONSES,
)
async def imagery_dates(req: ImageryDatesRequest):
    """One public NASA CMR metadata search, no image read. Shares the /v1/imagery rate-limit bucket for anonymous calls (a lookup, not a check) and runs in its own two light slots, so it never queues behind a check or takes the layer list's slots."""
    if req.date < cloudcover.FIRST_DATE:
        raise ApiError(422, "invalid_input", f"date must be {cloudcover.FIRST_DATE.isoformat()} or later: NASA HLS imagery does not exist before then")
    geom = parse_geometry(req.geometry)
    try:
        return await limits.run_guarded(cloudcover.search, geom, req.date, req.window_days, req.max_cloud, req.limit, timeout=cloudcover.TIMEOUT_S + 5, sem=limits.imagery_dates_slots, max_inflight=1)  # one per client: the pool has two slots
    except nasa.UpstreamError as e:
        raise ApiError(502, "upstream_unavailable", str(e))


def _interactive_docs_off():
    """The Swagger and ReDoc pages load scripts from a public CDN, so they are not served in public mode (/openapi.json stays)."""
    if config.public_mode():
        raise ApiError(404, "not_found", "the interactive docs are off in public mode; the OpenAPI document is at /openapi.json")


_PAGE_CACHE = {}  # key -> (html, etag). Small: the key holds the base URL a caller can vary, so it is cleared when it grows.
PAGE_CACHE_CONTROL = "public, max-age=300"


def _live_config():
    """Every config value the rendered pages quote. A page is rebuilt only when one of them (or the base URL) changes."""
    return (
        config.public_mode(), tuple(config.cors_origins()), config.gfw_allowed(), config.shared_keys_allowed(),
        natural_forest.enabled(), forest_typology.enabled(), config.rate_limit_per_min(), config.max_side_deg(),
        config.max_batch_plots(), config.max_body_bytes(), limits.inflight_cap(), limits.MAX_CONCURRENT, limits.REQUEST_TIMEOUT_S, limits.slot_wait_s(),
        hansen.LATEST_YEAR, tuple(ERROR_CODES), json.dumps(discovery.CHECK_EXAMPLE_REQUEST, sort_keys=True, default=str),
    )


def _page(request, key, build, headers=None):
    """An HTML page rendered once per key, with an ETag, a short public cache and 304 on a matching If-None-Match."""
    entry = _PAGE_CACHE.get(key)
    if entry is None:
        if len(_PAGE_CACHE) >= 32:
            _PAGE_CACHE.clear()
        html = build()
        entry = _PAGE_CACHE[key] = (html, '"' + hashlib.sha256(html.encode("utf-8")).hexdigest()[:24] + '"')
    html, etag = entry
    out = {"ETag": etag, "Cache-Control": PAGE_CACHE_CONTROL, "Content-Type": "text/html; charset=utf-8", **(headers or {})}
    wanted = [t.strip() for t in request.headers.get("if-none-match", "").split(",")]
    if etag in wanted or "*" in wanted:
        return Response(status_code=304, headers=out)
    return HTMLResponse(html, headers=out)


@router.get("/docs", include_in_schema=False)
def swagger_docs(request: Request):
    _interactive_docs_off()
    return get_swagger_ui_html(openapi_url=request.app.openapi_url, title=f"{request.app.title} - Swagger UI")


@router.get("/redoc", include_in_schema=False)
def redoc_docs(request: Request):
    _interactive_docs_off()
    return get_redoc_html(openapi_url=request.app.openapi_url, title=f"{request.app.title} - ReDoc")


@router.get("/api-docs", include_in_schema=False)
def api_docs(request: Request):
    """The human-readable API documentation, built from the models and modules that own the numbers (so it works in public mode)."""
    base = config.base_url(request)
    return _page(request, ("api-docs", base, _live_config()), lambda: apidocs.render(
        base, {"check": CheckRequest, "batch": BatchRequest, "report": ReportRequest, "fires": FiresRequest, "dist": DistRequest, "imagery": ImageryRequest, "imagery_dates": ImageryDatesRequest}),
        {"Content-Security-Policy": config.DOCS_CSP})


@router.get("/health", tags=["meta"], summary="Liveness check")
def health():
    return {"ok": True}


@router.get("/v1/web-config", tags=["meta"], summary="Settings the drawing page needs: basemap, which layers are on, polygon size cap")
def web_config():
    """Used by the drawing page. Holds no credentials; FIRMS, Earthdata and GFW keys stay server side and are never returned."""
    return config.web_config()


async def _recent(req, geom):
    """Never raises: a busy server or a timeout just marks recent_activity unavailable."""
    try:
        return await limits.run_guarded(
            recent.build, geom, req.dist_days, req.fires_days, req.fires_source, req.alert_days, req.alert_source,
            timeout=limits.RECENT_TIMEOUT_S, sem=limits.recent_slots,
        )
    except ApiError as e:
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


def _jrc_block(req, res):
    """The jrc_gfc2020 block, or None when the caller opted out. Never raises: a failed read is available:false with a reason."""
    jrc_res, err = res.pop("jrc", None), res.pop("jrc_error", None)
    decimated = res.pop("jrc_decimated", False)
    if not req.jrc_baseline:
        return None
    note = jrc.block_note()
    if req.to_year <= 2020:
        return {"available": False, "reason": "baseline skipped: to_year is not after 2020", "attribution": jrc.ATTRIBUTION, "note": note}
    if jrc_res is None:
        return {"available": False, "reason": err or "EU JRC GFC2020 comparison was not computed", "attribution": jrc.ATTRIBUTION, "note": note}
    disagree, dnote = jrc.disagreement(jrc_res["hansen_forest_ha_2020"], jrc_res["jrc_forest_ha_2020"], req.min_canopy)
    return {
        "available": True, **{k: round(v, 3) for k, v in jrc_res.items()},
        "decimated_read": bool(decimated), "datasets_disagree": disagree, "disagreement_note": dnote,
        "attribution": jrc.ATTRIBUTION, "note": note,
    }


def _natural_forest_block(req, res):
    """The natural_forest_2020 block, or None when the caller opted out. Never raises: a failed read is available:false with a reason."""
    nf_res, err = res.pop("natural_forest", None), res.pop("natural_forest_error", None)
    decimated = res.pop("natural_forest_decimated", False)
    if not req.natural_forest_baseline:
        return None
    base = {"threshold": natural_forest.THRESHOLD, "licence_status": natural_forest.LICENCE_STATUS, "attribution": natural_forest.ATTRIBUTION, "note": natural_forest.block_note()}
    if not config.natural_forest_allowed():
        return {"available": False, "reason": natural_forest.disabled_reason(), **base}
    if req.to_year <= 2020:
        return {"available": False, "reason": "baseline skipped: to_year is not after 2020", **base}
    if not natural_forest.enabled():
        return {"available": False, "reason": natural_forest.disabled_reason(), **base}
    if nf_res is None:
        return {"available": False, "reason": err or "Natural Forests of the World comparison was not computed", **base}
    hansen_ha = nf_res["hansen_forest_ha_2020"]
    share = round(100.0 * nf_res["hansen_forest_not_natural_ha_2020"] / hansen_ha, 1) if hansen_ha > 0 else None
    return {
        "available": True, **{k: round(v, 3) for k, v in nf_res.items()},
        "hansen_forest_not_natural_pct": share, "decimated_read": bool(decimated), **base,
    }


def _forest_typology_block(req, res, plan):
    """The forest_typology block, or None when the caller opted out. Never raises: a failed read is available:false with a reason."""
    ft_res, err = res.pop("forest_typology", None), res.pop("forest_typology_error", None)
    decimated = res.pop("forest_typology_decimated", False)
    if not req.forest_typology_baseline:
        return None
    base = {
        "beta": True, "change_validated": False, "licence_status": forest_typology.LICENCE_STATUS,
        "attribution": forest_typology.attribution(plan["years"]), "note": forest_typology.block_note(),
        "years": {k: plan[k] for k in ("from_year_requested", "from_year_used", "from_year_clamped", "to_year_requested", "to_year_used", "to_year_clamped", "years")},
    }
    if not forest_typology.enabled():
        return {"available": False, "reason": forest_typology.disabled_reason(), **base}
    if ft_res is None:
        return {"available": False, "reason": err or "Forest Typology comparison was not computed", **base}
    out = {"available": True, **forest_typology.round_result(ft_res), "decimated_read": bool(decimated), **base}
    if not plan["transition"]:
        out["transition"] = None
        out["transition_note"] = "no transition: from_year and to_year fall on the same typology year after clamping into 2017 to 2025"
    if plan["from_year_clamped"] or plan["to_year_clamped"]:
        out["years_note"] = f"from_year and to_year were clamped into the series range {forest_typology.YEAR_MIN} to {forest_typology.YEAR_MAX}; the years actually read are in years"
    return out


def _typology_plan(req):
    """The typology years this request reads, or None when the block is off. Raises ApiError for a bad typology_years list."""
    if not req.forest_typology_baseline:
        return None
    try:
        return forest_typology.make_plan(req.from_year, req.to_year, req.typology_years)
    except ValueError as e:
        raise ApiError(422, "invalid_years", str(e))


def _check_options(req):
    """Years and baseline sanity, shared by one check and a batch (a batch fails whole on these, not per plot)."""
    if not (2000 <= req.from_year < req.to_year <= hansen.LATEST_YEAR):
        raise ApiError(422, "invalid_years", f"need 2000 <= from_year < to_year <= {hansen.LATEST_YEAR}")
    explicit = "baseline" in req.model_fields_set
    if explicit and req.baseline == "worldcover2020" and req.to_year <= 2020:
        raise ApiError(422, "invalid_baseline", "baseline worldcover2020 needs to_year > 2020")
    _typology_plan(req)


def _round_ha(v):
    """3 decimals, but 3 significant figures below 0.01 ha so a plot smaller than one pixel is not rounded to 0.0."""
    return round(v, 3) if abs(v) >= 0.01 or v == 0 else float(f"{v:.3g}")  # 3 significant figures keeps a tiny plot above zero


async def run_check(req: CheckRequest):
    """The whole /v1/check pipeline. The HTTP route and the MCP tools both call this one function.

    The `imagery` block is added here; the batch and the report drop it to keep their payloads small."""
    _check_options(req)
    geom = parse_geometry(req.geometry)
    use_baseline = req.baseline == "worldcover2020" and req.to_year > 2020
    use_jrc = req.jrc_baseline and req.to_year > 2020
    use_nf = req.natural_forest_baseline and req.to_year > 2020 and natural_forest.enabled()
    plan = _typology_plan(req)
    use_ft = plan if plan and forest_typology.enabled() else None
    if not req.recent_activity:
        recent_job = asyncio.sleep(0, recent.unavailable("not requested"))
    elif not config.recent_allowed():  # public mode with every source off: do not even take a worker slot
        recent_job = asyncio.sleep(0, recent.unavailable(config.RECENT_DISABLED_REASON))
    else:
        recent_job = _recent(req, geom)
    try:
        res, recent_block = await asyncio.gather(
            limits.run_guarded(hansen.analyse, geom, req.min_canopy, req.from_year, req.to_year, "worldcover2020" if use_baseline else None, use_jrc, use_nf, use_ft),
            recent_job,
        )
    except hansen.HansenUnavailable as e:  # the core read failed twice: no partial result exists, so say why and when to retry
        if e.timed_out:
            raise ApiError(504, "timeout", TIMEOUT_MESSAGE, headers={"Retry-After": "10"})
        raise ApiError(502, "upstream_unavailable", "The satellite tree cover data could not be read just now.", headers={"Retry-After": "10"})
    wc_block, disagree, note = _baseline_block(req, res)
    jrc_block = _jrc_block(req, res)
    nf_block = _natural_forest_block(req, res)
    ft_block = _forest_typology_block(req, res, plan) if plan else None
    out = {
        "from_year": req.from_year,
        "to_year": req.to_year,
        "min_canopy": req.min_canopy,
        **{k: (_round_ha(v) if isinstance(v, float) else v) for k, v in res.items() if k != "loss_ha_by_year"},
        "loss_ha_by_year": {str(y): _round_ha(v) for y, v in res["loss_ha_by_year"].items()},
        "datasets_disagree": disagree,
        "disagreement_note": note,
        "recent_activity": recent_block,
        "method": METHOD,
    }
    if wc_block is not None:
        out["worldcover2020"] = wc_block
    if jrc_block is not None:
        out["jrc_gfc2020"] = jrc_block
    if nf_block is not None:
        out["natural_forest_2020"] = nf_block
    if ft_block is not None:
        out["forest_typology"] = ft_block
    out["imagery"] = imagery.suggest(geom.centroid.y, req.from_year, req.to_year)
    return {"summary": summarize_check(out, lat=geom.centroid.y), **out}


@router.post(
    "/v1/check",
    dependencies=[Depends(limits.rate_limit)],
    tags=["check"],
    summary="Tree cover loss, WorldCover baseline, dataset disagreement and recent alerts for a polygon",
    description=discovery.CHECK_DESCRIPTION,
    responses=discovery.CHECK_RESPONSES,
)
async def check(req: CheckRequest, request: Request, response: Response):
    rec = meter_for(request).current(request)
    spent = limits.spend_daily_plots(request, 1)  # an anonymous caller's daily allowance; a metered one is skipped inside
    if rec is None:
        try:
            return await run_check(req)  # anonymous: exactly as before
        except ApiError as e:
            limits.refund_daily_plots(spent, error=e)  # only work that never started (bad input, no free slot) gives the plot back
            raise
    await meter_for(request).charge(rec, 1, request)
    try:
        out = await run_check(req)
    except Exception:
        await meter_for(request).refund(rec, 1, request)  # nothing was checked: a fault or a refused plot is not paid for
        raise
    await meter_for(request).record_usage(rec, "/v1/check", request)
    await _set_credits_header(request, response.headers, rec)
    return out


class BatchRequest(BaseModel):
    model_config = {"json_schema_extra": {"examples": [discovery.BATCH_EXAMPLE_REQUEST]}}

    geojson: Optional[dict] = Field(None, description=optiondocs.text("geojson"))
    csv: Optional[str] = Field(None, description=optiondocs.text("csv"), examples=["id,lat,lon,radius_m\nfarm-a,-10.195,-62.795,150"])
    shape: Literal[batch.SHAPES] = Field("circle", description=optiondocs.text("shape"))
    default_radius_m: float = Field(batch.DEFAULT_RADIUS_M, ge=batch.MIN_RADIUS_M, le=batch.MAX_RADIUS_M, description=optiondocs.text("default_radius_m"))
    from_year: int = Field(2020, ge=2000, description=optiondocs.text("from_year"))
    to_year: int = Field(hansen.LATEST_YEAR, le=hansen.LATEST_YEAR, description=optiondocs.text("to_year"))
    min_canopy: int = Field(30, ge=1, le=100, description=optiondocs.text("min_canopy"))
    baseline: Optional[Literal["worldcover2020", "none"]] = Field("worldcover2020", description=optiondocs.text("baseline"))
    jrc_baseline: bool = Field(True, description=optiondocs.text("jrc_baseline"))
    natural_forest_baseline: bool = Field(True, description=optiondocs.text("natural_forest_baseline"))
    forest_typology_baseline: bool = Field(True, description=optiondocs.text("forest_typology_baseline"))
    typology_years: Optional[List[int]] = Field(None, max_length=forest_typology.MAX_YEARS, description=optiondocs.text("typology_years"))
    recent_activity: bool = Field(True, description=optiondocs.text("recent_activity"))
    alert_days: int = Field(recent.DEFAULT_ALERT_DAYS, ge=1, le=365, description=optiondocs.text("alert_days"))
    alert_source: Literal[recent.ALERT_SOURCES] = Field("auto", description=optiondocs.text("alert_source"))
    dist_days: int = Field(recent.DEFAULT_DIST_DAYS, ge=1, le=90, description=optiondocs.text("dist_days"))
    fires_days: int = Field(recent.DEFAULT_FIRES_DAYS, ge=1, le=nasa.RECENT_FIRES_MAX_DAYS, description=optiondocs.text("fires_days"))
    fires_source: Optional[Literal[nasa.FIRMS_SOURCES]] = Field(None, description=optiondocs.text("fires_source"))


CREDITS_HEADER = "X-Credits-Remaining"


async def _set_credits_header(request, headers, rec):
    """Add the balance header. The customer has already been charged and the answer computed, so a store fault while reading the balance
    only drops the header; it never turns the paid answer into an error."""
    left = await meter_for(request).balance_header(rec)
    if left is not None:
        headers[CREDITS_HEADER] = left


async def _bill_batch(rec, plots, request):
    """Take the credits for the plots of a batch that will really be checked (not the ones that failed to parse), all or nothing.
    Returns how many were taken."""
    n = sum(1 for p in plots if not p.get("parse_error"))
    await meter_for(request).charge(rec, n, request)
    return n


async def _refund_failed(rec, plots, items, request):
    """Give back one credit for every charged plot that did not come back ok: the price is per plot checked."""
    await meter_for(request).refund(rec, sum(1 for p, it in zip(plots, items) if not it.get("ok") and not p.get("parse_error")), request)


BATCH_CONCURRENCY = max(1, min(limits.MAX_CONCURRENT, int(os.environ.get("BATCH_CONCURRENCY", "2"))))
BATCH_TIMEOUT_S = float(os.environ.get("BATCH_TIMEOUT_S", "600"))


def batch_timeout_s(plot_count):
    """Seconds a batch may keep starting plots. Local mode: BATCH_TIMEOUT_S (default 600), as before. Public mode: never more than
    config.PUBLIC_BATCH_BASE_S + PUBLIC_BATCH_PER_PLOT_S per plot, so one public batch cannot hold the server for ten minutes;
    BATCH_TIMEOUT_S can lower that but not raise it."""
    if not config.public_mode():
        return BATCH_TIMEOUT_S
    return min(BATCH_TIMEOUT_S, config.PUBLIC_BATCH_BASE_S + config.PUBLIC_BATCH_PER_PLOT_S * plot_count)


BATCH_RETRY_S = 1.5  # pause before the first retry of a plot the server was too busy to take (doubles on the next)
# A batch of n plots costs n requests against the per-IP rate limit (capped at the whole limit), see limits.batch_cost.
_OPTION_FIELDS = ("from_year", "to_year", "min_canopy", "jrc_baseline", "natural_forest_baseline", "forest_typology_baseline", "typology_years", "recent_activity", "alert_days", "alert_source", "dist_days", "fires_days", "fires_source")


def parse_batch(req: BatchRequest, cap=None):
    """The plots in a batch request (each a dict with id, geometry or parse_error). Raises ApiError for an unusable request.
    `cap` replaces the plot limit (admit_batch passes the higher one of a request with an API key)."""
    if (req.geojson is None) == (req.csv is None):
        raise ApiError(422, "invalid_input", "send exactly one of geojson (a FeatureCollection) or csv")
    plots = (
        batch.parse_feature_collection(req.geojson, req.default_radius_m, req.shape, cap)
        if req.geojson is not None
        else batch.parse_csv(req.csv, req.default_radius_m, req.shape, cap)
    )
    return batch.disambiguate_ids(plots)


def _plot_request(req: BatchRequest, geometry):
    kw = {f: getattr(req, f) for f in _OPTION_FIELDS}
    if "baseline" in req.model_fields_set:
        kw["baseline"] = req.baseline
    return CheckRequest(geometry=geometry, **kw)


def _failed(plot, code, message, hint=None):
    from .errors import ERROR_CODES

    return {
        "index": plot["index"], "id": plot["id"], "ok": False, "geometry": plot.get("geometry"), "input": plot.get("input"),
        "error": {"code": code, "message": message, "hint": hint or ERROR_CODES.get(code, ERROR_CODES["http_error"])},
    }


def admit_batch(req: BatchRequest, request: Request):
    """Cost and refuse a batch from a cheap row count BEFORE the expensive parse, then parse it. Returns the plots.

    1. estimate the plot count without parsing; over the plot limit is refused with 422 straight away (the base hit stays taken);
    2. take the batch cost, all or nothing (429 keeps the base hit, nothing is parsed);
    3. parse; if the real count is higher than the estimate, take the difference too (so the estimate can never undercharge).
    """
    estimate = batch.estimate_plots(req.csv, req.geojson)
    cap = meter_for(request).max_batch_plots(request)
    if cap is None:
        cap = config.max_batch_plots()
    if estimate > cap:
        raise ApiError(422, "too_many_plots", f"{estimate} plots sent; the limit is {cap} per request")
    paid = limits.charge_batch(request, estimate) if estimate else 1
    plots = parse_batch(req, cap)
    limits.charge_batch(request, len(plots), paid=paid)
    request.state.daily_spent = limits.spend_daily_plots(request, sum(1 for p in plots if not p.get("parse_error")))  # after the per-minute cost
    return plots


async def run_admitted_batch(req: BatchRequest, plots, request: Request):
    """run_batch for plots admit_batch let in. The daily allowance gives back only plots whose analysis never started: all of them when
    the batch is refused as a whole for bad input or a busy server, and the rows that were refused before they began (bad geometry,
    no free slot, the batch deadline passing before the row started). A row whose analysis started and then failed stays spent."""
    spent = getattr(request.state, "daily_spent", None)
    unstarted = set()
    try:
        out = await run_batch(req, plots, not_started=unstarted)
    except ApiError as e:
        limits.refund_daily_plots(spent, error=e)
        raise
    limits.refund_daily_plots(spent, sum(1 for p in plots if not p.get("parse_error") and p["index"] in unstarted))
    return out


async def run_batch(req: BatchRequest, plots=None, not_started=None):
    """Check every plot with the single-check pipeline. A plot that fails is reported on its own row and never sinks the rest.

    Plots run BATCH_CONCURRENCY at a time. The server-wide slots in limits.run_guarded still apply, so a busy server answers a plot
    with server_busy; that is retried a couple of times before it is reported. Plots not started before batch_timeout_s are
    reported as timeout, not silently dropped. `not_started`, when given, is a set that receives the index of every row refused before its
    analysis began (the public JSON carries no such marker).
    """
    _check_options(req)
    plots = parse_batch(req) if plots is None else plots
    gate, deadline = asyncio.Semaphore(BATCH_CONCURRENCY), time.monotonic() + batch_timeout_s(len(plots))

    def _mark(plot):
        if not_started is not None:
            not_started.add(plot["index"])

    async def one(plot):
        if plot.get("parse_error"):
            return _failed(plot, "invalid_geometry", plot["parse_error"])
        async with gate:
            limits.bound_slot_wait(deadline)  # a wait for a free slot (SLOT_WAIT_S) must not carry this plot past the batch time limit
            if time.monotonic() > deadline:
                _mark(plot)
                return _failed(plot, "timeout", "not started before the batch time limit; send fewer plots or set recent_activity to false")
            for attempt in range(3):
                try:
                    res = await run_check(_plot_request(req, plot["geometry"]))
                    res.pop("imagery", None)  # one plot's suggested dates are for the web map, not for a batch table
                    res.pop("method", None)  # identical for every plot, sent once at the top
                    return {"index": plot["index"], "id": plot["id"], "ok": True, "geometry": plot["geometry"], "input": plot["input"], "result": res}
                except ApiError as e:
                    if e.code in ("server_busy", "too_many_concurrent") and attempt < 2:
                        await asyncio.sleep(BATCH_RETRY_S * (attempt + 1))
                        continue
                    if e.code in limits.DAILY_REFUNDABLE_CODES:
                        _mark(plot)
                    b = error_block(e)
                    return _failed(plot, b["code"], b["message"], b["hint"])
                except Exception as e:  # noqa: BLE001 - one plot must not take the batch down
                    return _failed(plot, "http_error", f"unexpected error ({type(e).__name__})")

    items = list(await asyncio.gather(*(one(p) for p in plots)))
    totals = batch.summarize(items)
    return {
        "summary": totals,
        "summary_text": batch.summary_text(totals, req.from_year, req.to_year),
        "options": {**{f: getattr(req, f) for f in ("from_year", "to_year", "min_canopy", "shape", "default_radius_m", "recent_activity")}, "baseline": req.baseline, "jrc_baseline": req.jrc_baseline, "natural_forest_baseline": req.natural_forest_baseline, "forest_typology_baseline": req.forest_typology_baseline, "typology_years": req.typology_years},
        "plots": items,
        "method": METHOD,
    }


@router.post(
    "/v1/check-batch",
    dependencies=[Depends(limits.rate_limit)],
    tags=["check"],
    summary=f"Check up to {batch.MAX_PLOTS} plots at once (GeoJSON FeatureCollection or CSV of points)",
    description=discovery.BATCH_DESCRIPTION,
    responses=discovery.ERROR_RESPONSES,
)
async def check_batch(req: BatchRequest, request: Request, response: Response):
    plots = admit_batch(req, request)
    rec = meter_for(request).current(request)
    if rec is None:
        return await run_admitted_batch(req, plots, request)  # anonymous: exactly as before
    taken = await _bill_batch(rec, plots, request)
    try:
        out = await run_admitted_batch(req, plots, request)
    except Exception:
        await meter_for(request).refund(rec, taken, request)
        raise
    await _refund_failed(rec, plots, out["plots"], request)
    await meter_for(request).record_usage(rec, "/v1/check-batch", request)
    await _set_credits_header(request, response.headers, rec)
    return out


class ReportRequest(BatchRequest):
    model_config = {"json_schema_extra": {"examples": [discovery.REPORT_EXAMPLE_REQUEST]}}

    geometry: Optional[dict] = Field(
        None, description="GeoJSON Polygon or MultiPolygon for a report on ONE plot (same as /v1/check). Use this OR geojson OR csv.",
        examples=[discovery.EXAMPLE_POLYGON],
    )
    format: Literal["json", "html"] = Field("json", description="json: the full versioned report. html: a printable page (use the browser's Print, Save as PDF).")


def _echo(req, batch_options=False):
    out = {
        "from_year": req.from_year, "to_year": req.to_year, "min_canopy": req.min_canopy, "baseline": req.baseline,
        "jrc_baseline": req.jrc_baseline, "natural_forest_baseline": req.natural_forest_baseline, "forest_typology_baseline": req.forest_typology_baseline, "typology_years": req.typology_years, "recent_activity": req.recent_activity, "alert_days": req.alert_days, "alert_source": req.alert_source,
        "dist_days": req.dist_days, "fires_days": req.fires_days, "fires_source": req.fires_source,
    }
    if batch_options:
        out.update({"shape": req.shape, "default_radius_m": req.default_radius_m})
    return out


def report_cache_key(req: ReportRequest):
    """What a cached report may be reused for: the whole request (plots and every option the caller set, so another caller's plots or
    options never match) plus the server switches that change which blocks exist. Only the output `format` is left out."""
    switches = [config.public_mode(), natural_forest.enabled(), forest_typology.enabled(), config.gfw_allowed(), config.shared_keys_allowed()]
    return report.cache_key({"request": req.model_dump(exclude={"format"}, exclude_unset=True), "server": switches})


async def _report_document(req: ReportRequest, request: Request):
    """Run the check (or batch) for a report, or reuse the same request's result from the last few minutes. The numbers always
    come from this server's own pipeline, never from the caller."""
    if sum(x is not None for x in (req.geometry, req.geojson, req.csv)) != 1:
        raise ApiError(422, "invalid_input", "send exactly one of geometry (one plot), geojson (a FeatureCollection) or csv")
    key = report_cache_key(req)
    doc = report.cache_get(key)
    rec = meter_for(request).current(request)
    if doc is not None and rec is not None:
        await meter_for(request).charge(rec, sum(1 for p in doc["plots"] if p.get("ok")), request)  # a cached report is still a report of those plots: the price is per plot that came back ok
    if doc is None:
        computed_at = report._now()
        if req.geometry is not None:
            _check_options(req)
            spent = limits.spend_daily_plots(request, 1)
            if rec is not None:
                await meter_for(request).charge(rec, 1, request)
            try:
                res = await run_check(_plot_request(req, req.geometry))
            except Exception as e:
                limits.refund_daily_plots(spent, error=e)
                if rec is not None:
                    await meter_for(request).refund(rec, 1, request)
                raise
            res.pop("imagery", None)  # the report is a record of the numbers; the suggested image dates are for the web map
            method = res.pop("method")
            plots = [{"id": "plot", "ok": True, "geometry": req.geometry, "input": None, "result": res}]
            doc = {"kind": "check", "request": _echo(req), "plots": plots, "summary": None, "summary_text": None, "method": method}
        else:
            plots = admit_batch(req, request)
            taken = await _bill_batch(rec, plots, request) if rec is not None else 0
            try:
                out = await run_admitted_batch(req, plots, request)
            except Exception:
                if rec is not None:
                    await meter_for(request).refund(rec, taken, request)
                raise
            if rec is not None:
                await _refund_failed(rec, plots, out["plots"], request)
            doc = {"kind": "batch", "request": _echo(req, True), "plots": out["plots"], "summary": out["summary"],
                   "summary_text": out["summary_text"], "method": out["method"]}
        doc["computed_at"] = computed_at
        if not report.has_transient_failure(doc["plots"]):  # a busy or timed-out moment must not be served to the next caller
            report.cache_put(key, doc)
    return report.build(doc["kind"], doc["request"], doc["plots"], doc["method"], doc["summary"], doc["summary_text"], doc["computed_at"])


@router.post(
    "/v1/report",
    dependencies=[Depends(limits.rate_limit)],
    tags=["report"],
    summary="Downloadable report for a check or a batch: versioned JSON or a printable HTML page",
    description=discovery.REPORT_DESCRIPTION,
    responses={**discovery.ERROR_RESPONSES, 200: {"description": "format json: the report document. format html: a self-contained printable page.",
                                                 "content": {"application/json": {}, "text/html": {}}}},
)
async def make_report(req: ReportRequest, request: Request):
    rep = await _report_document(req, request)
    headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
    rec = meter_for(request).current(request)
    if rec is not None:
        await meter_for(request).record_usage(rec, "/v1/report", request)
        await _set_credits_header(request, headers, rec)
    if req.format == "html":
        return HTMLResponse(report.render_html(rep), headers={**headers, "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:"})
    return JSONResponse(rep, headers={**headers, "Content-Disposition": 'attachment; filename="tree-cover-loss-report.json"'})


@router.get(
    "/v1/overlays", dependencies=[Depends(limits.rate_limit)], tags=["meta"],
    summary="Tile URLs, versions and credit text for the web map layers (satellite imagery, tree cover loss, alerts)",
)
async def map_layers():
    """Used by the drawing page. Tile URLs point at NASA GIBS and Global Forest Watch; nothing is proxied."""
    return await limits.run_guarded(overlays.build, timeout=20, sem=limits.overlay_slots)


@router.get("/llms.txt", response_class=PlainTextResponse, tags=["meta"], summary="Plain-text description of this API for LLMs and agents")
@router.get("/.well-known/llms.txt", response_class=PlainTextResponse, include_in_schema=False)
def llms_txt(request: Request):
    return PlainTextResponse(discovery.render_llms_txt(config.base_url(request), docs=not config.public_mode()), media_type="text/plain; charset=utf-8")


@router.get("/.well-known/api-catalog", include_in_schema=False)
def api_catalog(request: Request):
    """RFC 9727 API catalog: points machines at the OpenAPI document and llms.txt."""
    return JSONResponse(discovery.api_catalog(config.base_url(request), docs=not config.public_mode()), media_type="application/linkset+json")


@router.get("/robots.txt", response_class=PlainTextResponse, include_in_schema=False)
def robots_txt(request: Request):
    return PlainTextResponse(seo.robots_txt(config.base_url(request)), media_type="text/plain; charset=utf-8")


@router.get("/sitemap.xml", include_in_schema=False)
def sitemap_xml(request: Request):
    return Response(seo.sitemap_xml(config.base_url(request)), media_type="application/xml")


@router.get("/.well-known/security.txt", response_class=PlainTextResponse, include_in_schema=False)
def security_txt():
    return PlainTextResponse(seo.security_txt(), media_type="text/plain; charset=utf-8")


# The drawing page. Mounted last so the API routes above win.
def default_web_dir():
    """Where the drawing page lives when create_app() is not told: $WEB_DIR if set (the Dockerfile sets it), else web/ in a repo checkout
    (pyproject.toml next to the package, the same test hansen._default_cache uses), else None. Installed as a package, the folder above
    the package is site-packages, whose own web/ folder may belong to another project and must never be served, so no page is mounted
    and the caller passes web_dir explicitly."""
    explicit = os.environ.get("WEB_DIR", "").strip()
    if explicit:
        return explicit
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(root, "web") if os.path.isfile(os.path.join(root, "pyproject.toml")) else None


_DEFAULT = object()


def _home_page_for(web_dir):
    """The handler for / and /index.html: web/index.html with the head tags that need an absolute URL (canonical, Open Graph, JSON-LD)
    put in at the <!--seo--> marker."""
    path = os.path.join(web_dir, "index.html")

    def home_page(request: Request):
        base = config.base_url(request)

        def build():
            with open(path, encoding="utf-8") as f:
                html = f.read()
            tags = seo.head(base, "/", seo.HOME_TITLE, seo.HOME_DESC, seo.site_graph(base), basic=False)
            return optiondocs.web_markers(html.replace("<!--seo-->", tags, 1))

        return _page(request, ("home", base, os.stat(path).st_mtime_ns), build)

    return home_page


_PROBE_METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")


def _allowed_methods(routes, path):
    """Methods of the API routes that match `path`, for an Allow header. The static mount at / would otherwise answer 404 for the
    wrong method, because Starlette lets a later mount win over a route that matched the path but not the method.
    Asks each route through the public matches(scope) interface (FULL means that method is served) instead of reading router
    internals, which FastAPI reshapes between releases (flattened routes, then _IncludedRouter wrappers, then lazy candidates)."""
    found = set()
    for route in routes:
        if isinstance(route, Mount):  # the static mount at / matches every path and every method
            continue
        for method in _PROBE_METHODS:
            scope = {"type": "http", "path": path, "root_path": "", "method": method, "path_params": {}}
            try:
                if route.matches(scope)[0] == Match.FULL:
                    found.add(method)
            except Exception:  # an unreadable route contributes nothing
                continue
    return sorted(found)


class _WebFiles(StaticFiles):
    """StaticFiles that says 405 + Allow when the path is an API route used with the wrong method (GET on a POST endpoint)."""

    async def get_response(self, path, scope):
        full = scope.get("path", "")
        methods = _allowed_methods(scope["app"].routes, full)
        if scope["method"] not in ("GET", "HEAD") or (methods and scope["method"] not in methods):
            if methods:
                raise StarletteHTTPException(405, "Method Not Allowed", headers={"Allow": ", ".join(methods)})
        response = await super().get_response(path, scope)
        return _with_page_csp(response, self.directory)


def _with_page_csp(response, web_dir):
    """Give every static HTML page a Content-Security-Policy, decided from the file that was RESOLVED (not the request string, which
    can spell the same file many ways). The drawing page gets its own policy; any other HTML file (a page a service adds,
    and anything added later) gets the strict docs policy. A response that sets its own CSP keeps it."""
    path = getattr(response, "path", None)
    if path is None or "content-security-policy" in response.headers:
        return response
    if not str(response.media_type or response.headers.get("content-type", "")).lower().startswith("text/html"):
        return response
    drawing_page = os.path.basename(str(path)) == "index.html" and os.path.dirname(os.path.abspath(str(path))) == os.path.abspath(str(web_dir))
    response.headers["Content-Security-Policy"] = config.page_csp() if drawing_page else config.DOCS_CSP
    return response


def create_app(meter=None, routers=(), web_dir=_DEFAULT):
    """Build the app: handlers and middleware, the engine routes, the routes of `routers`, and the static files LAST so that nothing
    registered before them can be shadowed by the mount at /. Routes added to the returned app afterwards are unreachable (the mount at /
    answers first), so extra routes go in `routers=`, the supported way. `meter` is who identifies, charges and records callers (see metering.py;
    the plain anonymous NullMeter when None) and belongs to this app alone (app.state.meter). `web_dir` is the folder served at / (default_web_dir() when not passed; None, a folder that does not exist, or one with no index.html, mounts no page)."""
    web_dir = default_web_dir() if web_dir is _DEFAULT else web_dir
    meter = default_meter() if meter is None else meter
    register_error_codes(meter.error_codes())
    app = FastAPI(
        lifespan=_lifespan,
        title="Global deforestation check API",
        version=__version__,
        description=discovery.OPENAPI_DESCRIPTION,
        license_info={"name": "AGPL-3.0-only", "identifier": "AGPL-3.0-only", "url": "https://github.com/Abydin/deforestation-api"},
        openapi_tags=discovery.OPENAPI_TAGS,
        docs_url=None,  # /docs and /redoc are routes of our own: FastAPI's load their scripts from jsdelivr
        redoc_url=None,
    )

    # Read-only API with no cookies or credentials. Locally any origin may call it; with PUBLIC_MODE on, no origin may unless
    # CORS_ORIGINS="https://a.example,https://b.example" names it. Last added is outermost, so the header covers every response.
    app.add_middleware(ErrorGuard)  # innermost: an unhandled error becomes a JSON 500 that every middleware below still wraps
    app.add_middleware(BodyLimit)
    app.add_middleware(DynamicCORS)
    app.add_middleware(PublicModeHeader)
    app.add_middleware(SecurityHeaders)
    app.add_middleware(GZipMiddleware, minimum_size=1024)  # outermost: compresses the finished response, headers already set

    app.add_exception_handler(StarletteHTTPException, _http_error)
    app.add_exception_handler(Exception, _unexpected_error)
    app.add_exception_handler(RequestValidationError, _validation_error)

    app.include_router(router)
    for extra in (*meter.routers(), *routers):  # the meter's own routes first, then the caller's
        app.include_router(extra)
    app.state.meter = meter
    app.state.redact_422 = tuple(meter.redact_422_prefixes())  # bodies of these paths hold emails, keys or tokens and are never echoed in a 422

    if web_dir and os.path.isfile(os.path.join(web_dir, "index.html")):  # a folder without the page mounts nothing: / answers 404, never a 500
        home_page = _home_page_for(web_dir)
        app.get("/", include_in_schema=False)(home_page)
        app.get("/index.html", include_in_schema=False)(home_page)
        app.mount("/", _WebFiles(directory=web_dir, html=True), name="web")
    return app


_default_app = None
_default_app_lock = threading.Lock()


def __getattr__(name):
    """`app` is built on first access, so importing this module has no side effect: `uvicorn deforestation_engine.main:app` and
    `from deforestation_engine.main import app` get the default app (the anonymous NullMeter), built once."""
    global _default_app
    if name != "app":
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    with _default_app_lock:
        if _default_app is None:
            _default_app = create_app()
    return _default_app
