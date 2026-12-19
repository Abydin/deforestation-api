"""Many plots in one call: parsing (GeoJSON FeatureCollection or CSV), point-to-plot geometry and the combined summary.

Parsing never raises for one bad plot: it returns the plots it understood and a per-plot error for the rest, so one bad
row cannot sink a whole file. Only an unusable request as a whole (no plots, too many, unreadable file) raises ApiError.
The checks themselves run in main.run_batch, which calls the same pipeline as /v1/check for every plot.
"""
import csv
import io
import math

from . import config
from .errors import ApiError
from .summary import CAVEAT

MAX_PLOTS = config.max_batch_plots()  # for docs text; the check below reads config again so it follows the live environment
DEFAULT_RADIUS_M = 100.0
MIN_RADIUS_M = 1.0
MAX_RADIUS_M = 25000.0  # a 50 km circle still fits the 1 degree bounding box cap
M_PER_DEG = 111320.0
CIRCLE_POINTS = 48
SHAPES = ("circle", "square")
HEADER_FIRST_CELLS = ("id", "plot", "plot_id", "name")  # a first cell like this marks a header row, see parse_csv


def estimate_plots(csv_text, geojson):
    """How many plots a request holds, counted cheaply (no geometry or number parsing) so the rate-limit cost can be taken and an
    oversized request refused BEFORE the real parse. 0 when it cannot tell (neither or both inputs, wrong types): the parse then
    produces the proper 422. A CSV header row is not a plot."""
    if (csv_text is None) == (geojson is None):
        return 0
    if geojson is not None:
        feats = geojson.get("features") if isinstance(geojson, dict) else None
        return len(feats) if isinstance(feats, list) else 0
    if not isinstance(csv_text, str):
        return 0
    lines = [ln for ln in csv_text.lstrip("\ufeff").split("\n") if ln.strip()]
    if lines and lines[0].split(",", 1)[0].strip().strip('"').lower() in HEADER_FIRST_CELLS:
        lines = lines[1:]
    return len(lines)


def point_to_polygon(lat, lon, radius_m, shape="circle"):
    """A circle (48-gon) or axis-aligned square of half-side radius_m around a point, as a GeoJSON Polygon in lon/lat.

    Local equirectangular maths: exact enough at plot scale, and the same ellipse a metre-true circle makes in lon/lat.
    """
    if shape not in SHAPES:
        raise ApiError(422, "invalid_input", f"shape must be one of {', '.join(SHAPES)}")
    dlat = radius_m / M_PER_DEG
    dlon = radius_m / (M_PER_DEG * max(math.cos(math.radians(lat)), 0.01))
    if shape == "square":
        ring = [[lon - dlon, lat - dlat], [lon + dlon, lat - dlat], [lon + dlon, lat + dlat], [lon - dlon, lat + dlat]]
    else:
        ring = [
            [lon + dlon * math.cos(2 * math.pi * k / CIRCLE_POINTS), lat + dlat * math.sin(2 * math.pi * k / CIRCLE_POINTS)]
            for k in range(CIRCLE_POINTS)
        ]
    ring = [[round(x, 7), round(y, 7)] for x, y in ring]
    return {"type": "Polygon", "coordinates": [ring + [ring[0]]]}


def _number(v, name):
    if isinstance(v, bool):
        raise ValueError(f"{name} is not a number: {v!r}")
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{name} is not a number: {v!r}") from None
    if not math.isfinite(f):
        raise ValueError(f"{name} is not a finite number: {v!r}")
    return f


def _point_geometry(lat, lon, radius_m, shape):
    lat, lon = _number(lat, "lat"), _number(lon, "lon")
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("lat must be -90..90 and lon -180..180 (latitude first in a CSV: id,lat,lon)")
    radius = DEFAULT_RADIUS_M if radius_m in (None, "") else _number(radius_m, "radius_m")
    if not (MIN_RADIUS_M <= radius <= MAX_RADIUS_M):
        raise ValueError(f"radius_m must be {MIN_RADIUS_M:g} to {MAX_RADIUS_M:g}")
    return point_to_polygon(lat, lon, radius, shape), radius


def _plot(index, plot_id, geometry, source, **extra):
    return {"index": index, "id": str(plot_id), "geometry": geometry, "input": source, **extra}


def _bad(index, plot_id, message):
    return {"index": index, "id": str(plot_id), "geometry": None, "input": None, "parse_error": message}


def parse_csv(text, default_radius_m=DEFAULT_RADIUS_M, shape="circle", cap=None):
    """CSV with columns id,lat,lon and an optional radius_m. A header row is optional. Returns a list of plot dicts."""
    if not isinstance(text, str) or not text.strip():
        raise ApiError(422, "invalid_input", "csv is empty")
    rows = [r for r in csv.reader(io.StringIO(text.strip().lstrip("﻿"))) if r and any(c.strip() for c in r)]
    if rows and rows[0][0].strip().lower() in HEADER_FIRST_CELLS:
        header = [c.strip().lower() for c in rows[0]]
        rows = rows[1:]
        try:
            col = {n: header.index(n) for n in ("lat", "lon")}
        except ValueError:
            raise ApiError(422, "invalid_input", "the CSV header must contain lat and lon columns (id,lat,lon[,radius_m])") from None
        col["id"], col["radius_m"] = 0, (header.index("radius_m") if "radius_m" in header else None)
    else:
        col = {"id": 0, "lat": 1, "lon": 2, "radius_m": 3}
    if not rows:
        raise ApiError(422, "invalid_input", "csv has no data rows")
    cap = config.max_batch_plots() if cap is None else cap  # a caller with an API key passes its own, higher cap
    if len(rows) > cap:
        raise ApiError(422, "too_many_plots", f"{len(rows)} plots sent; the limit is {cap} per request")
    plots = []
    for n, r in enumerate(rows):
        pid = r[col["id"]].strip() if len(r) > col["id"] and r[col["id"]].strip() else f"plot-{n + 1}"
        try:
            if len(r) <= max(col["lat"], col["lon"]):
                raise ValueError("expected id,lat,lon[,radius_m]")
            rad = r[col["radius_m"]].strip() if col["radius_m"] is not None and len(r) > col["radius_m"] else None
            geometry, radius = _point_geometry(r[col["lat"]].strip(), r[col["lon"]].strip(), rad or default_radius_m, shape)
            plots.append(_plot(n, pid, geometry, {"lat": float(r[col["lat"]]), "lon": float(r[col["lon"]]), "radius_m": radius, "shape": shape}))
        except ValueError as e:
            plots.append(_bad(n, pid, str(e)))
    return plots


def parse_feature_collection(fc, default_radius_m=DEFAULT_RADIUS_M, shape="circle", cap=None):
    """GeoJSON FeatureCollection of Polygon/MultiPolygon features, or Point features (properties.radius_m optional)."""
    if not isinstance(fc, dict) or fc.get("type") != "FeatureCollection" or not isinstance(fc.get("features"), list):
        raise ApiError(422, "invalid_input", "geojson must be a GeoJSON FeatureCollection")
    feats = fc["features"]
    if not feats:
        raise ApiError(422, "invalid_input", "the FeatureCollection has no features")
    cap = config.max_batch_plots() if cap is None else cap
    if len(feats) > cap:
        raise ApiError(422, "too_many_plots", f"{len(feats)} plots sent; the limit is {cap} per request")
    plots = []
    for n, f in enumerate(feats):
        props = f.get("properties") if isinstance(f, dict) and isinstance(f.get("properties"), dict) else {}
        raw_id = (f.get("id") if isinstance(f, dict) else None) or props.get("id") or props.get("name") or props.get("plot_id")
        pid = raw_id if raw_id not in (None, "") else f"plot-{n + 1}"
        geom = f.get("geometry") if isinstance(f, dict) and f.get("type") == "Feature" else None
        if not isinstance(geom, dict):
            plots.append(_bad(n, pid, "not a Feature with a geometry"))
        elif geom.get("type") == "Point":
            try:
                coords = geom.get("coordinates") or []
                if len(coords) < 2:
                    raise ValueError("Point needs [lon, lat]")
                polygon, radius = _point_geometry(coords[1], coords[0], props.get("radius_m", default_radius_m), shape)
                plots.append(_plot(n, pid, polygon, {"lat": float(coords[1]), "lon": float(coords[0]), "radius_m": radius, "shape": shape}))
            except (ValueError, TypeError) as e:
                plots.append(_bad(n, pid, str(e)))
        else:
            plots.append(_plot(n, pid, geom, None))  # Polygon/MultiPolygon validated later by parse_geometry
    return plots


def disambiguate_ids(plots):
    """Duplicate ids get a -2, -3 suffix so a results table and a CSV stay unambiguous."""
    seen = {}
    for p in plots:
        n = seen.get(p["id"], 0) + 1
        seen[p["id"]] = n
        if n > 1:
            p["id"] = f"{p['id']}-{n}"
    return plots


def _typology_managed(result):
    """Hectares of natural forest the typology classes as planted, plantation or tree crops by the end year (0 when the block or transition is missing)."""
    tr = (result.get("forest_typology") or {}).get("transition") or {}
    return tr.get("natural_forest_to_planted_plantation_or_tree_crops_ha", 0)


def summarize(items):
    """The combined numbers. A failed plot is counted in plots_failed and in no other total."""
    ok = [i for i in items if i["ok"]]
    return {
        "plots_submitted": len(items),
        "plots_checked": len(ok),
        "plots_failed": len(items) - len(ok),
        "plots_with_loss": sum(1 for i in ok if i["result"]["loss_ha_between"] > 0),
        "plots_datasets_disagree": sum(1 for i in ok if i["result"].get("datasets_disagree") is True),
        "plots_jrc_datasets_disagree": sum(1 for i in ok if (i["result"].get("jrc_gfc2020") or {}).get("datasets_disagree") is True),
        "plots_loss_on_jrc_forest": sum(1 for i in ok if (i["result"].get("jrc_gfc2020") or {}).get("loss_ha_after_2020_on_jrc_forest", 0) > 0),
        "plots_jrc_available": sum(1 for i in ok if (i["result"].get("jrc_gfc2020") or {}).get("available") is True),
        "plots_natural_forest_available": sum(1 for i in ok if (i["result"].get("natural_forest_2020") or {}).get("available") is True),
        "plots_loss_on_natural_forest": sum(1 for i in ok if (i["result"].get("natural_forest_2020") or {}).get("loss_ha_after_2020_on_natural_forest", 0) > 0),
        "plots_hansen_forest_not_natural": sum(1 for i in ok if (i["result"].get("natural_forest_2020") or {}).get("hansen_forest_not_natural_ha_2020", 0) > 0),
        "plots_forest_typology_available": sum(1 for i in ok if (i["result"].get("forest_typology") or {}).get("available") is True),
        "plots_natural_forest_to_managed": sum(1 for i in ok if _typology_managed(i["result"]) > 0),
        "plots_datasets_comparison_unavailable": sum(1 for i in ok if i["result"].get("datasets_disagree") is None),
        "total_area_ha": round(sum(i["result"]["area_ha"] for i in ok), 3),
        "total_loss_ha": round(sum(i["result"]["loss_ha_between"] for i in ok), 3),
        "note": "Totals add up only the plots that were checked. Overlapping plots are counted twice. Tree cover loss is not legal deforestation.",
    }


def summary_text(totals, from_year, to_year):
    """One quotable paragraph for the batch. Claims only what the numbers show."""
    n, ok = totals["plots_submitted"], totals["plots_checked"]
    parts = [f"{ok} of {n} plots were checked for tree cover loss between {from_year} and {to_year}."]
    if totals["plots_failed"]:
        parts.append(f"{totals['plots_failed']} could not be checked, see each plot's error; they are not counted below.")
    if ok:
        parts.append(
            f"Hansen detected tree cover loss in {totals['plots_with_loss']} of the {ok} checked plots, {totals['total_loss_ha']:,.1f} ha in total "
            f"(plots checked cover {totals['total_area_ha']:,.1f} ha)."
        )
        if totals["plots_datasets_disagree"]:
            d = totals["plots_datasets_disagree"]
            parts.append(f"The Hansen and WorldCover forest figures disagree in {d} plot{'s' if d != 1 else ''}; inspect {'those' if d != 1 else 'it'} before relying on any number.")
        if totals.get("plots_jrc_available"):
            n_loss, n_dis = totals["plots_loss_on_jrc_forest"], totals["plots_jrc_datasets_disagree"]
            parts.append(
                f"Hansen loss after 2020 falls on pixels the EU JRC 2020 forest map calls forest in {n_loss} of {totals['plots_jrc_available']} plots with that map"
                + (f", and Hansen and the JRC map disagree about the 2020 forest in {n_dis}" if n_dis else "")
                + ". The JRC map has known errors in tree crops and is a risk reference, not legal proof."
            )
        if totals.get("plots_natural_forest_available"):
            n_nf, nf_loss, n_not = totals["plots_natural_forest_available"], totals["plots_loss_on_natural_forest"], totals["plots_hansen_forest_not_natural"]
            parts.append(
                f"The Natural Forests of the World 2020 map (a model estimate) was available for {n_nf} plot{'s' if n_nf != 1 else ''}: it shows Hansen forest it does not call natural forest in {n_not}, "
                f"and Hansen loss after 2020 on natural forest in {nf_loss}. That is a prompt to inspect those plots, not a finding of plantation, and it is not legal proof."
            )
        if totals.get("plots_forest_typology_available"):
            n_ft, n_to = totals["plots_forest_typology_available"], totals["plots_natural_forest_to_managed"]
            parts.append(
                f"The Forest Typology v2 beta (an early-release model estimate with no published accuracy for its annual series) was available for {n_ft} plot{'s' if n_ft != 1 else ''}: "
                f"it classes some natural forest as planted forest, plantation or tree crops by the end year in {n_to}. A change of class between years is not validated change, "
                "and that is a prompt to inspect those plots, not a finding and not legal proof."
            )
    parts.append(CAVEAT)
    return " ".join(parts)
