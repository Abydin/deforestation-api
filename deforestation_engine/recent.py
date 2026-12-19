"""Recent activity block for /v1/check: forest alerts and FIRMS fires for the same polygon.

Alerts come from the first source that actually returns data for the polygon's region: GFW integrated
alerts, then RADD, then NASA DIST-ALERT as the last resort (it needs an Earthdata login). The chosen
source and its freshest alert date are reported as alert_source and alert_freshest_date.

Every part fails soft. Missing keys, NASA outages and unexpected errors become
{"available": false, "reason": ...}; nothing here may raise into the check.
Reasons are fixed strings or the already key-free messages of nasa.UpstreamError.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from . import gfwalerts, nasa

DEFAULT_DIST_DAYS = 30
DEFAULT_FIRES_DAYS = 7
DEFAULT_ALERT_DAYS = 30
DIST_SOURCE = "opera_dist_alert"
ALERT_SOURCES = ("auto", *gfwalerts.SOURCES, DIST_SOURCE)

NOTE = (
    "Near real time signals for the same polygon, separate from the annual Hansen loss. "
    "A fire or an alert is a hint, not proof of deforestation, and absence of either is not proof of none."
)
ALERTS_NOTE = (
    "Forest disturbance alerts from Global Forest Watch tiles (GFW integrated alerts, RADD), no login needed. "
    "Pixel decoding follows GFW's published decoder and was cross-checked against the data; confidence and "
    "per-system fields come from GFW's source only. Alert area is counted on web-map tiles (see pixel_size_m), not the native 10 m grid, so treat it as approximate. "
    "Alerts are hints, not proof of deforestation, and no alert is not proof of none."
)
DIST_NOTE = "OPERA DIST-ALERT from HLS (Landsat and Sentinel-2), 30 m. Vegetation disturbance alerts. Status code mapping unverified."
FIRES_NOTE = "NASA FIRMS VIIRS active fires, 375 m. Thermal anomalies only; clearing without fire is not seen."


def _soft(fn, *args):
    """Run fn; return (result, None) or (None, reason)."""
    try:
        return fn(*args), None
    except nasa.UpstreamError as e:  # includes CredentialsMissing; messages are key-free by construction
        return None, str(e)
    except Exception as e:  # noqa: BLE001 - never echo str(e): it may carry a URL with a key
        return None, f"unexpected error ({type(e).__name__})"


def _gfw(geom, days, dataset):
    """One GFW source. Returns (block, None) when it returned data for the region, else (None, reason)."""
    try:
        pixels, area_freshest = gfwalerts.probe(dataset, geom)
        if not pixels:
            return None, f"{dataset} returned no alerts anywhere near this polygon (outside its coverage, or none there)"
        res = gfwalerts.analyse(geom, dataset, days)
    except nasa.UpstreamError as e:
        return None, f"{dataset}: {e}"
    except Exception as e:  # noqa: BLE001
        return None, f"{dataset}: unexpected error ({type(e).__name__})"
    block = {
        "available": True,
        "source": dataset,
        "source_label": gfwalerts.LABELS[dataset],
        "dataset_version": res["version"],
        "dataset_content_date": res["content_date"],
        "window_start": res["window_start"],
        "window_end": res["window_end"],
        "days": days,
        "alert_ha_in_window": round(res["alert_ha_in_window"], 3),
        "alert_ha_high_confidence_in_window": round(res["alert_ha_high_confidence_in_window"], 3),
        "alert_ha_any_date": round(res["alert_ha_any_date"], 3),
        "freshest_alert_date": res["freshest_alert_date"],
        "area_freshest_alert_date": area_freshest,
        "pixel_size_m": res["pixel_size_m"],
        "tiles": res["tiles"],
        "note": ALERTS_NOTE,
    }
    if "ha_in_window_by_system" in res:
        block["ha_in_window_by_system"] = {k: round(v, 3) for k, v in res["ha_in_window_by_system"].items()}
    return block, None


def _dist(geom, days):
    res, reason = _soft(nasa.dist_alerts, geom, days)
    if reason:
        return {"available": False, "reason": reason, "days": days, "note": DIST_NOTE}
    return {
        "available": True,
        "window_start": res["window_start"],
        "window_end": res["window_end"],
        "days": days,
        "alert_ha_in_window": round(res["alert_ha_in_window"], 3),
        "latest_alert_date": res["latest_alert_date"],
        "latest_granule_date": res["latest_granule_date"],
        "granules": res["granules"],
        "note": DIST_NOTE,
    }


def _fires(geom, days, source):
    res, reason = _soft(nasa.recent_fires, geom, days, source)
    src = source or nasa.FIRMS_SOURCE
    if reason:
        return {"available": False, "reason": reason, "days": days, "source": src, "note": FIRES_NOTE}
    return {
        "available": True,
        "source": res["source"],
        "window_start": res["window_start"],
        "window_end": res["window_end"],
        "days": days,
        "count": res["count"],
        "latest_detection_date": res["latest_detection_date"],
        "fires": res["fires"][:50],
        "truncated": res["count"] > 50,
        "note": FIRES_NOTE,
    }


def _alerts(geom, alert_days, dist_days, alert_source):
    """Walk the source order until one returns data. Returns (alerts block, dist block or None, tried reasons)."""
    order = list(gfwalerts.SOURCES) + [DIST_SOURCE] if alert_source in (None, "auto") else [alert_source]
    tried = []
    for name in order:
        if name == DIST_SOURCE:
            dist = _dist(geom, dist_days)
            if dist["available"]:
                return {"available": True, "source": DIST_SOURCE, "freshest_alert_date": dist["latest_alert_date"]}, dist, tried
            tried.append(f"{DIST_SOURCE}: {dist['reason']}")
            return None, dist, tried
        block, reason = _gfw(geom, alert_days, name)
        if block:
            return block, None, tried
        tried.append(reason)
    return None, None, tried


def build(geom, dist_days=DEFAULT_DIST_DAYS, fires_days=DEFAULT_FIRES_DAYS, fires_source=None,
          alert_days=DEFAULT_ALERT_DAYS, alert_source="auto"):
    """Blocking. Alerts (first source with data) and fires run in parallel; merged into one block."""
    with ThreadPoolExecutor(max_workers=2) as pool:
        alerts_f = pool.submit(_alerts, geom, alert_days, dist_days, alert_source)
        fires_f = pool.submit(_fires, geom, fires_days, fires_source)
        (alerts, dist, tried), fires = alerts_f.result(), fires_f.result()
    if alerts is None:
        alerts = {"available": False, "source": None, "reason": "; ".join(tried) or "no alert source was tried", "tried": tried}
        source, freshest = None, None
    else:
        source, freshest = alerts["source"], alerts["freshest_alert_date"]
        if tried:
            alerts["skipped_sources"] = tried
    if dist is None:
        dist = {"available": False, "queried": False, "reason": f"not queried: {source} returned data" if source else "not queried: alert_source excluded it",
                "days": dist_days, "note": DIST_NOTE}
    out = {
        "requested": True,
        "available": alerts["available"] or fires["available"],
        "as_of": datetime.now(timezone.utc).date().isoformat(),
        "alert_source": source,
        "alert_freshest_date": freshest,
        "alerts": alerts,
        "dist_alert": dist,
        "fires": fires,
        "note": NOTE,
    }
    if not out["available"]:
        out["reason"] = f"alerts: {alerts['reason']}; fires: {fires['reason']}"
    return out


def unavailable(reason):
    """Block for a whole-lookup failure (busy server, timeout) or an opt-out."""
    return {"requested": reason != "not requested", "available": False, "alert_source": None, "alert_freshest_date": None,
            "reason": reason, "note": NOTE}
