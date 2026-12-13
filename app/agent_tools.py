"""Tool logic for AI agents. No MCP import here, so it runs on the base install and is testable anywhere.

`mcp_server/` registers these three functions as MCP tools. They call the same pipeline as the HTTP API
(`main.run_check`, `main._recent`, `main.parse_geometry`); nothing is recomputed here. This module only
accepts friendlier input (bbox, Feature, JSON string), shapes a compact output, and caps its size.
"""
import json
import math

from pydantic import ValidationError

from . import batch, discovery, forest_typology, hansen, jrc, limits, main, nasa, natural_forest, recent, worldcover
from .errors import ERROR_CODES, ApiError, error_block
from .summary import CAVEAT

MAX_OUTPUT_CHARS = 8000  # measured on the indent=2 JSON an MCP client receives
MAX_FIRES = 10
MAX_LOSS_YEARS = 26

HONESTY = (
    "Measures satellite-detected TREE COVER LOSS (UMD/Hansen), not legal deforestation: plantation harvest, fire and "
    "natural disturbance count as loss. NOT enough on its own for EUDR or other due diligence (EUDR uses the FAO forest "
    "definition and the EU JRC 2020 forest map; the JRC map is shown here as a risk reference, not legal proof; the Natural Forests of the World 2020 map is a model estimate, not legal proof, with unresolved licence terms, see DATA-LICENCES.md; the Forest Typology v2 beta series is a BETA with no published accuracy for the series, its class changes between years are not validated change, and its licence is unverified at source). Alerts and fires are hints; absence of either is not proof of none. "
    "Never describe a result as deforestation-free or compliant."
)

AREA_DOC = (
    "Area to check, as EITHER `bbox` = [min_lon, min_lat, max_lon, max_lat] in degrees (longitude first), OR `geometry` = a "
    "GeoJSON Polygon or MultiPolygon (a Feature wrapping one, or a JSON string of it, also works). Give exactly one. "
    "The bounding box may be at most 1 degree wide and tall; latitudes -60 to 80."
)

CHECK_TOOL_DESCRIPTION = (
    "Check an area for tree cover loss between two years using UMD/Hansen satellite data (30 m), with an ESA WorldCover "
    "2020 baseline, the EU JRC 2020 forest map (EUDR reference) with Hansen loss after 2020 split by it, a Natural Forests of the World 2020 check (Google DeepMind and WRI) that separates natural forest from plantations and tree crops, a Forest Typology v2 beta check (forest type by year, 2017 to 2025, and natural forest classed as plantation, tree crops or other land by the end year; a beta, not validated change), a flag when datasets disagree, and recent forest alerts and fires. Returns compact JSON plus "
    "a `summary` sentence block that is safe to quote. " + AREA_DOC + " Loss is counted after from_year up to to_year "
    f"(default 2020 to {hansen.LATEST_YEAR}). " + HONESTY
)
ALERTS_TOOL_DESCRIPTION = (
    "Recent forest alerts (GFW integrated alerts, then RADD, then NASA DIST-ALERT as last resort) and NASA FIRMS active fires "
    "for an area. Near real time, tropics only for alerts. If no alert source has data the result says unavailable, which is NOT "
    "the same as no clearing. " + AREA_DOC + " " + HONESTY
)
MANY_TOOL_DESCRIPTION = (
    "Check many plots at once (up to {cap}) for tree cover loss between two years, with the same pipeline and the same honesty rules as "
    "check_deforestation. Give EITHER `geojson` (a FeatureCollection of Polygon, MultiPolygon or Point features, or a JSON string of it) OR "
    "`csv` (columns id,lat,lon and an optional radius_m, latitude BEFORE longitude, header optional). A point becomes a circle (or square) "
    "of radius_m metres, default {radius:g}. Returns a combined `summary` (plots checked, plots with loss, plots where Hansen and WorldCover "
    "disagree, total loss in hectares) and one short row per plot; a plot that fails has its own `error` and never fails the rest. Recent "
    "alerts are off by default here because they make a big batch slow; set include_recent true to add them. Large batches can take minutes. "
    "For one plot's detail, call check_deforestation on it. "
).format(cap=batch.MAX_PLOTS, radius=batch.DEFAULT_RADIUS_M) + HONESTY
COVERAGE_TOOL_DESCRIPTION = (
    "Describe what this service covers: datasets and their freshness, the regions where alerts were actually tested, limits "
    "(bbox size, years, rate), and what the results do and do not prove. Call this before relying on results for an unfamiliar region."
)


class ToolError(Exception):
    """A failure with a stable code and a hint, surfaced to the agent as a structured error."""

    def __init__(self, code, message, hint=None):
        super().__init__(message)
        self.code, self.message = code, message
        self.hint = hint or ERROR_CODES.get(code, ERROR_CODES["http_error"])

    def payload(self):
        return {"ok": False, "error": {"code": self.code, "message": self.message, "hint": self.hint}}

    def __str__(self):
        return json.dumps(self.payload(), separators=(",", ":"))


def _from_http(exc):
    b = error_block(exc)
    return ToolError(b["code"], b["message"], b["hint"])


def _num(v, name):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ToolError("invalid_geometry", f"{name} must be a finite number, got {v!r}")
    return float(v)


def area_to_geometry(bbox=None, geometry=None):
    """bbox or GeoJSON in, validated shapely geometry out. Same validation as the HTTP API (main.parse_geometry)."""
    if (bbox is None) == (geometry is None):
        raise ToolError("invalid_geometry", "give exactly one of bbox or geometry", "Pass bbox=[min_lon, min_lat, max_lon, max_lat] or a GeoJSON geometry, not both and not neither.")
    if bbox is not None:
        if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
            raise ToolError("invalid_geometry", "bbox must be [min_lon, min_lat, max_lon, max_lat]")
        x0, y0, x1, y1 = (_num(v, "bbox value") for v in bbox)
        if not (x0 < x1 and y0 < y1):
            raise ToolError("invalid_geometry", "bbox needs min_lon < max_lon and min_lat < max_lat", "Longitude comes first: [min_lon, min_lat, max_lon, max_lat].")
        geometry = {"type": "Polygon", "coordinates": [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]]}
    if isinstance(geometry, str):
        try:
            geometry = json.loads(geometry)
        except ValueError:
            raise ToolError("invalid_geometry", "geometry string is not valid JSON")
    if isinstance(geometry, dict) and geometry.get("type") == "Feature":
        geometry = geometry.get("geometry")
    try:
        return main.parse_geometry(geometry), geometry
    except ApiError as e:
        raise _from_http(e)


def _years(from_year, to_year):
    to_year = hansen.LATEST_YEAR if to_year is None else to_year
    for name, v in (("from_year", from_year), ("to_year", to_year)):
        if isinstance(v, bool) or not isinstance(v, int):
            raise ToolError("invalid_years", f"{name} must be an integer year")
    if not (2000 <= from_year < to_year <= hansen.LATEST_YEAR):
        raise ToolError("invalid_years", f"need 2000 <= from_year < to_year <= {hansen.LATEST_YEAR}")
    return from_year, to_year


async def _guard(awaitable):
    """Turn HTTP-layer failures and bad parameters into ToolError."""
    try:
        return await awaitable
    except ApiError as e:
        raise _from_http(e)
    except ValidationError as e:
        first = e.errors()[0]
        raise ToolError("invalid_input", f"{'.'.join(str(p) for p in first['loc'])}: {first['msg']}")


# ---- compact shaping ----

def compact_recent(ra):
    ra = ra or {}
    alerts = ra.get("alerts") or {}
    fires = ra.get("fires") or {}
    out = {
        "available": bool(ra.get("available")),
        "as_of": ra.get("as_of"),
        "alert_source": ra.get("alert_source"),
        "alert_freshest_date": ra.get("alert_freshest_date"),
        "alerts": {k: alerts[k] for k in (
            "available", "source", "days", "window_start", "window_end", "alert_ha_in_window",
            "alert_ha_high_confidence_in_window", "freshest_alert_date", "reason", "tried",
        ) if k in alerts},
        "fires": {k: fires[k] for k in ("available", "source", "days", "count", "latest_detection_date", "reason") if k in fires},
        "note": ra.get("note"),
    }
    if fires.get("available"):
        out["fires"]["detections"] = (fires.get("fires") or [])[:MAX_FIRES]
        out["fires"]["detections_truncated"] = fires.get("count", 0) > MAX_FIRES
    if ra.get("reason"):
        out["reason"] = ra["reason"]
    return out


def compact_check(res):
    wc = res.get("worldcover2020")
    if wc and wc.get("available"):
        wc = {k: v for k, v in wc.items() if k != "note"}
    elif wc:
        wc = {"available": False, "reason": wc.get("reason")}
    jrc_block = res.get("jrc_gfc2020")
    if jrc_block and jrc_block.get("available"):
        n = jrc_block["note"]
        jrc_block = {**{k: v for k, v in jrc_block.items() if k not in ("note", "attribution")}, "known_issues": n["known_issues"], "not_legal_proof": n["not_legal_proof"]}
    elif jrc_block:
        jrc_block = {"available": False, "reason": jrc_block.get("reason")}
    nf_block = res.get("natural_forest_2020")
    if nf_block and nf_block.get("available"):
        n = nf_block["note"]
        nf_block = {**{k: v for k, v in nf_block.items() if k not in ("note", "attribution")}, "known_issues": n["known_issues"], "not_legal_proof": n["not_legal_proof"]}
    elif nf_block:
        nf_block = {"available": False, "reason": nf_block.get("reason"), "licence_status": nf_block.get("licence_status")}
    ft_block = res.get("forest_typology")
    if ft_block and ft_block.get("available"):
        n = ft_block["note"]
        ft_block = {**{k: v for k, v in ft_block.items() if k not in ("note", "attribution")}, "known_issues": n["known_issues"], "not_legal_proof": n["not_legal_proof"]}
    elif ft_block:
        ft_block = {k: ft_block.get(k) for k in ("available", "reason", "beta", "change_validated", "licence_status")}
    out = {
        "ok": True,
        "summary": res["summary"],
        "area_ha": res["area_ha"],
        "from_year": res["from_year"],
        "to_year": res["to_year"],
        "min_canopy": res["min_canopy"],
        "forest_ha_at_from_year": res["forest_ha_at_from_year"],
        "loss_ha_between": res["loss_ha_between"],
        "loss_ha_by_year": res["loss_ha_by_year"],
        "worldcover2020": wc,
        "jrc_gfc2020": jrc_block,
        "natural_forest_2020": nf_block,
        "forest_typology": ft_block,
        "datasets_disagree": res["datasets_disagree"],
        "disagreement_note": res["disagreement_note"],
        "recent_activity": compact_recent(res.get("recent_activity")) if res.get("recent_activity", {}).get("requested") else {"requested": False},
        "measures": res["method"]["measures"],
        "not_for": res["method"]["not_for"],
        "attribution": "Hansen/UMD/Google/USGS/NASA (CC BY 4.0); ESA WorldCover 2020 (CC BY 4.0); " + jrc.ATTRIBUTION + ("; " + natural_forest.ATTRIBUTION if nf_block and nf_block.get("available") else "") + ("; " + res["forest_typology"]["attribution"] if ft_block and ft_block.get("available") else "") + "; GFW/WUR alerts (CC BY 4.0); NASA FIRMS.",
    }
    if jrc_block is None:
        del out["jrc_gfc2020"]
    if nf_block is None:
        del out["natural_forest_2020"]
    if ft_block is None:
        del out["forest_typology"]
    return out


def cap_output(obj, limit=MAX_OUTPUT_CHARS):
    """Shrink obj until its indent=2 JSON fits `limit` characters; flag it with `truncated` and say what was dropped.

    The summary and the honesty fields are never dropped. Drop order: fire detections, alert detail,
    WorldCover detail, JRC detail, natural forest detail, forest typology detail, loss-by-year detail.
    """

    def size():
        return len(json.dumps(obj, indent=2, default=str))

    if size() <= limit:
        return obj
    dropped = []

    def drop(label, fn):
        if size() > limit:
            try:
                fn()
                dropped.append(label)
            except (KeyError, TypeError):
                pass

    ra = obj.get("recent_activity") if isinstance(obj.get("recent_activity"), dict) else {}
    drop("fire detections", lambda: (ra["fires"].pop("detections"), ra["fires"].pop("detections_truncated", None)))
    drop("alert detail", lambda: ra.__setitem__("alerts", {k: v for k, v in ra["alerts"].items() if k in ("available", "source", "alert_ha_in_window", "freshest_alert_date")}))
    drop("worldcover detail", lambda: obj.__setitem__("worldcover2020", {k: v for k, v in obj["worldcover2020"].items() if k in ("available", "reason")}))
    drop("jrc detail", lambda: obj.__setitem__("jrc_gfc2020", {k: v for k, v in obj["jrc_gfc2020"].items() if k in (
        "available", "reason", "jrc_forest_ha_2020", "hansen_forest_ha_2020", "loss_ha_after_2020_on_jrc_forest", "loss_ha_after_2020_outside_jrc_forest",
        "datasets_disagree", "known_issues", "not_legal_proof")}))
    drop("natural forest detail", lambda: obj.__setitem__("natural_forest_2020", {k: v for k, v in obj["natural_forest_2020"].items() if k in (
        "available", "reason", "threshold", "licence_status", "natural_forest_ha_2020", "hansen_forest_ha_2020", "hansen_forest_not_natural_ha_2020",
        "loss_ha_after_2020_on_natural_forest", "loss_ha_after_2020_outside_natural_forest", "known_issues", "not_legal_proof")}))
    drop("forest typology detail", lambda: obj.__setitem__("forest_typology", {k: v for k, v in obj["forest_typology"].items() if k in (
        "available", "reason", "beta", "change_validated", "licence_status", "years", "transition", "known_issues", "not_legal_proof")}))
    drop("loss by year", lambda: obj.__setitem__("loss_ha_by_year", dict(sorted(obj["loss_ha_by_year"].items(), key=lambda kv: -kv[1])[:5])))
    obj["truncated"] = True
    obj["truncated_note"] = "Output was cut to fit the size cap; dropped: " + (", ".join(dropped) or "nothing recoverable") + ". Call recent_alerts for alert and fire detail."
    return obj


# ---- the three tools ----

async def check_deforestation(bbox=None, geometry=None, from_year=2020, to_year=None, min_canopy=30, include_recent=True, include_jrc=True, include_natural_forest=True, include_forest_typology=True, typology_years=None):
    geom, gj = area_to_geometry(bbox, geometry)
    from_year, to_year = _years(from_year, to_year)
    async def go():
        req = main.CheckRequest(geometry=gj, from_year=from_year, to_year=to_year, min_canopy=min_canopy, recent_activity=bool(include_recent), jrc_baseline=bool(include_jrc), natural_forest_baseline=bool(include_natural_forest), forest_typology_baseline=bool(include_forest_typology), typology_years=typology_years)
        return await main.run_check(req)
    return cap_output(compact_check(await _guard(go())))


def _many_row(item):
    if not item["ok"]:
        return {"id": item["id"], "ok": False, "error": item["error"]}
    r = item["result"]
    forest = r["forest_ha_at_from_year"]
    ra = r.get("recent_activity") or {}
    row = {
        "id": item["id"], "ok": True, "area_ha": r["area_ha"], "forest_ha_at_from_year": forest, "loss_ha_between": r["loss_ha_between"],
        "loss_pct_of_forest": round(100.0 * r["loss_ha_between"] / forest, 1) if forest > 0 else None,
        "datasets_disagree": r["datasets_disagree"],
    }
    jb = r.get("jrc_gfc2020")
    if jb and jb.get("available"):
        row["jrc_loss_ha_after_2020_on_forest"] = jb["loss_ha_after_2020_on_jrc_forest"]
        row["jrc_datasets_disagree"] = jb["datasets_disagree"]
    nb = r.get("natural_forest_2020")
    if nb and nb.get("available"):
        row["natural_forest_loss_ha_after_2020_on_forest"] = nb["loss_ha_after_2020_on_natural_forest"]
        row["hansen_forest_not_natural_ha_2020"] = nb["hansen_forest_not_natural_ha_2020"]
    fb = r.get("forest_typology")
    if fb and fb.get("available") and fb.get("transition"):
        row["forest_typology_natural_to_planted_plantation_or_tree_crops_ha"] = fb["transition"]["natural_forest_to_planted_plantation_or_tree_crops_ha"]
    if ra.get("requested"):
        row["alert_source"], row["alert_freshest_date"] = ra.get("alert_source"), ra.get("alert_freshest_date")
    return row


async def check_many(geojson=None, csv=None, from_year=2020, to_year=None, min_canopy=30, include_recent=False, shape="circle", default_radius_m=batch.DEFAULT_RADIUS_M, include_forest_typology=True):
    if isinstance(geojson, str):
        try:
            geojson = json.loads(geojson)
        except ValueError:
            raise ToolError("invalid_input", "geojson string is not valid JSON")
    from_year, to_year = _years(from_year, to_year)

    async def go():
        req = main.BatchRequest(
            geojson=geojson, csv=csv, shape=shape, default_radius_m=default_radius_m,
            from_year=from_year, to_year=to_year, min_canopy=min_canopy, recent_activity=bool(include_recent),
            forest_typology_baseline=bool(include_forest_typology),
        )
        return await main.run_batch(req)

    res = await _guard(go())
    out = {
        "ok": True, "summary": res["summary"], "summary_text": res["summary_text"],
        "plots": [_many_row(i) for i in res["plots"]],
        "not_for": "Tree cover loss, not legal deforestation, and not enough alone for EUDR. Alerts and fires are hints. " + CAVEAT,
    }
    return cap_many(out)


def cap_many(obj, limit=MAX_OUTPUT_CHARS):
    """Keep the summary and honesty text; if the rows do not fit, keep the first rows that do and say how many were left out."""
    def size():
        return len(json.dumps(obj, indent=2, default=str))

    if size() <= limit:
        return obj
    rows, total = obj["plots"], len(obj["plots"])
    note = "{n} plot rows were left out to fit the size cap. The summary still counts every plot. Check the omitted plots one by one with check_deforestation."
    obj["truncated"] = True  # the note is part of the output, so it is in place before rows are dropped to make room
    while rows:
        obj["truncated_note"] = note.format(n=total - len(rows))
        if size() <= limit:
            break
        rows.pop()
    else:
        obj["truncated_note"] = note.format(n=total)
    return obj


async def recent_alerts(bbox=None, geometry=None, alert_days=recent.DEFAULT_ALERT_DAYS, fires_days=recent.DEFAULT_FIRES_DAYS):
    geom, gj = area_to_geometry(bbox, geometry)
    async def go():
        req = main.CheckRequest(geometry=gj, alert_days=alert_days, fires_days=fires_days)
        return await main._recent(req, geom)
    block = await _guard(go())
    out = {"ok": True, "recent_activity": compact_recent(block)}
    out["summary"] = _recent_summary(block)
    out["not_for"] = "Alerts and fires are hints, not proof of deforestation, and absence of either is not proof of none. " + CAVEAT
    return cap_output(out)


def _recent_summary(block):
    from .summary import _recent_sentences  # same wording as /v1/check, one source of truth

    if not block.get("available"):
        return "No alert source and no fire feed returned data for this area, so near real time status is unknown. That is different from no clearing."
    return " ".join(_recent_sentences({"recent_activity": {**block, "requested": True}}))


def coverage_info():
    return {
        "ok": True,
        "datasets": {
            "tree_cover_loss": f"UMD/Hansen Global Forest Change v1.13, 30 m, loss years 2001 to {hansen.LATEST_YEAR} (newest year is partial evidence), latitudes -60 to 80",
            "baseline": "ESA WorldCover 2020 v100, 10 m, a single 2020 snapshot",
            "jrc_baseline": "EU JRC Global Forest Cover 2020 v4 (GFC2020), about 9.3 m, the EUDR reference map; " + jrc.KNOWN_ISSUES + " " + jrc.NOT_LEGAL_PROOF,
            "natural_forest_baseline": "Natural Forests of the World 2020 v1.0 (Google DeepMind and WRI), 10 m model-based probability map for 2020, natural forest at probability 0.52 or more; separates natural forest from plantations and tree crops. " + natural_forest.NOT_LEGAL_PROOF + " " + natural_forest.LICENCE_NOTE,
            "forest_typology_baseline": "Forest Typology (ForTy) v2 beta annual series 2017 to 2025 (Nature Trace, Google DeepMind and WRI), 10 m: forest type by year and natural forest classed as plantation, tree crops or other land by the end year. " + forest_typology.KNOWN_ISSUES + " " + forest_typology.NOT_LEGAL_PROOF + " " + forest_typology.LICENCE_NOTE,
            "alerts": "GFW integrated alerts (daily, 30N to 30S), then RADD (about weekly, humid tropics), then NASA DIST-ALERT (last resort, unverified, needs server login)",
            "fires": f"NASA FIRMS VIIRS 375 m, hours behind present, default source {nasa.FIRMS_SOURCE}",
        },
        "tested_alert_regions": discovery.TESTED_ALERT_REGIONS,
        "limits": {
            "max_bbox_side_degrees": hansen.MAX_SIDE_DEG,
            "latitude_range": [-60, 80],
            "years": [2000, hansen.LATEST_YEAR],
            "http_rate_limit_per_min_per_ip": limits.RATE_LIMIT_PER_MIN,
            "max_concurrent_analyses": limits.MAX_CONCURRENT,
            "request_timeout_s": int(limits.REQUEST_TIMEOUT_S),
            "max_output_chars": MAX_OUTPUT_CHARS,
            "disagreement_rule": f"differ by more than {int(worldcover.DISAGREE_REL * 100)} percent of the larger figure and by more than {worldcover.DISAGREE_ABS_HA:g} ha",
        },
        "proves": "That satellite data shows tree cover disappearing in the polygon between the years (check_deforestation), or that an alert or fire was seen recently (recent_alerts).",
        "does_not_prove": [
            "that the loss was illegal or was deforestation (harvest, fire and natural disturbance count as loss)",
            "EUDR compliance or non-compliance (needs FAO forest definition, EU JRC 2020 forest map, and supply-chain evidence)",
            "that an area is clean when nothing is reported (alerts are tropical only; unavailable is not zero)",
            "which of Hansen, WorldCover, the EU JRC map and the Natural Forests map is right when they disagree",
            "that a class change in the Forest Typology v2 beta series is real change (it is a beta and change is not validated), or that natural forest classed as plantation or tree crops was cleared or replaced",
            "that Hansen forest the Natural Forests map does not call natural forest is a plantation or tree crop (it is a model estimate with regional error)",
        ],
        "error_codes": sorted(ERROR_CODES),
        "summary": "Global tree cover loss check, 2000 to {y}. Alerts are tropical only and were tested in the listed regions only. Loss is not the same as deforestation, and this is not enough alone for EUDR.".format(y=hansen.LATEST_YEAR),
    }
