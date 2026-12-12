"""Recent activity block for /v1/check: DIST-ALERT and FIRMS fires for the same polygon.

Every part fails soft. Missing keys, NASA outages and unexpected errors become
{"available": false, "reason": ...}; nothing here may raise into the check.
Reasons are fixed strings or the already key-free messages of nasa.UpstreamError.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from . import nasa

DEFAULT_DIST_DAYS = 30
DEFAULT_FIRES_DAYS = 7

NOTE = (
    "Near real time signals for the same polygon, separate from the annual Hansen loss. "
    "A fire or an alert is a hint, not proof of deforestation, and absence of either is not proof of none."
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


def build(geom, dist_days=DEFAULT_DIST_DAYS, fires_days=DEFAULT_FIRES_DAYS, fires_source=None):
    """Blocking. Fetch both sources in parallel and merge into one block."""
    with ThreadPoolExecutor(max_workers=2) as pool:
        dist_f = pool.submit(_dist, geom, dist_days)
        fires_f = pool.submit(_fires, geom, fires_days, fires_source)
        dist, fires = dist_f.result(), fires_f.result()
    out = {
        "requested": True,
        "available": dist["available"] or fires["available"],
        "as_of": datetime.now(timezone.utc).date().isoformat(),
        "dist_alert": dist,
        "fires": fires,
        "note": NOTE,
    }
    if not out["available"]:
        out["reason"] = f"dist_alert: {dist['reason']}; fires: {fires['reason']}"
    return out


def unavailable(reason):
    """Block for a whole-lookup failure (busy server, timeout) or an opt-out."""
    return {"requested": reason != "not requested", "available": False, "reason": reason, "note": NOTE}
