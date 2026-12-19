"""NASA near-real-time layers: FIRMS active fires and OPERA DIST-ALERT (HLS).

FIRMS needs a free MAP_KEY in the FIRMS_MAP_KEY env var (or a gitignored .env file).
DIST-ALERT granule search is public, but the data files need an Earthdata login:
set EARTHDATA_TOKEN (env or the gitignored .env; generate it yourself at urs.earthdata.nasa.gov) or add a
urs.earthdata.nasa.gov entry to ~/.netrc. That path is UNVERIFIED end to end.

The .env file is read only from a repo checkout (the folder above the package). Installed as a package, set these as environment variables.
"""
import csv
import io
import json
import os
import re
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

import numpy as np
from shapely.geometry import Point

from . import config

FIRMS_URL = "https://firms.modaps.eosdis.nasa.gov/api/area/csv"
# VIIRS_SNPP_NRT stopped updating on 2026-11-02 (checked via the FIRMS data_availability API
# on 2026-12-12); NOAA-21 is current, so it is the default. Override with FIRMS_SOURCE.
FIRMS_SOURCE = os.environ.get("FIRMS_SOURCE", "VIIRS_NOAA21_NRT")
FIRMS_MAX_DAYS = 5  # the FIRMS area API accepts a day range of 1 to 5
CMR_URL = "https://cmr.earthdata.nasa.gov/search/granules.json"
DIST_SHORT_NAME = "OPERA_L3_DIST-ALERT-HLS_V1"
DIST_EPOCH = date(2020, 12, 31)  # DIST-DATE counts days since this date (per the product spec; unverified)
DIST_ACTIVE_STATUS = (1, 2, 3, 4, 5, 6)  # alert states per the product spec (unverified mapping)
PIXEL_HA_30M = 0.09


class UpstreamError(Exception):
    """A data provider failed. The message is safe to show to API clients (no keys)."""


class CredentialsMissing(UpstreamError):
    pass


class DisabledInPublicMode(UpstreamError):
    """The operator's own NASA credentials are not offered to anonymous callers in public mode (see config.shared_keys_allowed)."""


def require_shared_keys_allowed():
    if not config.shared_keys_allowed():
        raise DisabledInPublicMode(config.SHARED_KEYS_DISABLED_REASON)


def _env_file_value(name):
    """A value from the .env beside the package, read only in a repo checkout (pyproject.toml next to the package, the same test
    hansen._default_cache uses). Installed as a package, that folder is site-packages, whose .env would belong to something else."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if not os.path.isfile(os.path.join(root, "pyproject.toml")):
        return None
    path = os.path.join(root, ".env")
    try:
        with open(path) as f:
            for line in f:
                k, _, v = line.strip().partition("=")
                if k == name:
                    return v.strip().strip('"').strip("'")
    except OSError:
        pass
    return None


def firms_key():
    require_shared_keys_allowed()
    key = os.environ.get("FIRMS_MAP_KEY") or _env_file_value("FIRMS_MAP_KEY")
    if not key:
        raise CredentialsMissing("FIRMS_MAP_KEY is not configured on the server")
    return key


FIRMS_SOURCES = ("VIIRS_NOAA21_NRT", "VIIRS_NOAA20_NRT", "VIIRS_SNPP_NRT", "MODIS_NRT")  # allow-list: the source goes into a URL path
RECENT_FIRES_MAX_DAYS = 10  # recent_fires stitches 5-day FIRMS requests together


def fetch_firms_csv(bbox, days, source=None, start=None):
    """Return the raw FIRMS CSV text for a bbox. Never leaks the key in errors.

    start (a date) makes FIRMS return `days` days beginning on that date instead of ending today.
    """
    minx, miny, maxx, maxy = bbox
    url = f"{FIRMS_URL}/{firms_key()}/{source or FIRMS_SOURCE}/{minx:.5f},{miny:.5f},{maxx:.5f},{maxy:.5f}/{days}"
    if start is not None:
        url += f"/{start:%Y-%m-%d}"
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            return r.read().decode("utf-8", "replace")
    except Exception:  # noqa: BLE001 - the URL contains the key, so do not chain or print it
        raise UpstreamError("FIRMS request failed") from None


def parse_fires(text, geom):
    """Keep only detections that fall inside the polygon."""
    rows = []
    for r in csv.DictReader(io.StringIO(text)):
        try:
            lat, lon = float(r["latitude"]), float(r["longitude"])
        except (KeyError, ValueError):
            continue
        if not geom.intersects(Point(lon, lat)):
            continue
        rows.append(
            {
                "latitude": lat,
                "longitude": lon,
                "acq_date": r.get("acq_date"),
                "acq_time": r.get("acq_time"),
                "satellite": r.get("satellite"),
                "confidence": r.get("confidence"),
                "frp_mw": float(r["frp"]) if r.get("frp") not in (None, "") else None,
                "daynight": r.get("daynight"),
            }
        )
    return rows


def active_fires(geom, days):
    text = fetch_firms_csv(geom.bounds, days)
    fires = parse_fires(text, geom)
    return {"source": FIRMS_SOURCE, "days": days, "count": len(fires), "fires": fires}


def recent_fires(geom, days, source=None, today=None):
    """Fires inside the polygon for the last `days` days (today included, UTC), any length up to 10.

    FIRMS answers at most 5 days per request, so longer windows are stitched from dated requests.
    Returns the window, the source, the count, and the freshest detection date inside the polygon.
    """
    if not 1 <= days <= RECENT_FIRES_MAX_DAYS:
        raise ValueError(f"days must be 1 to {RECENT_FIRES_MAX_DAYS}")
    source = source or FIRMS_SOURCE
    today = today or datetime.now(timezone.utc).date()
    first = today - timedelta(days=days - 1)
    fires = []
    cursor = first
    while cursor <= today:
        span = min(FIRMS_MAX_DAYS, (today - cursor).days + 1)
        fires += parse_fires(fetch_firms_csv(geom.bounds, span, source, start=cursor), geom)
        cursor += timedelta(days=span)
    dates = [f["acq_date"] for f in fires if f.get("acq_date")]
    return {
        "source": source,
        "window_start": first.isoformat(),
        "window_end": today.isoformat(),
        "days": days,
        "count": len(fires),
        "latest_detection_date": max(dates) if dates else None,
        "fires": fires,
    }


# ---- DIST-ALERT -------------------------------------------------------------------------

def search_dist_granules(bbox, days, today=None):
    """Public CMR search (no login). Returns the newest granule per MGRS tile."""
    today = today or datetime.now(timezone.utc).date()
    start = datetime.combine(today - timedelta(days=days + 5), datetime.min.time())
    q = urllib.parse.urlencode(
        {
            "short_name": DIST_SHORT_NAME,
            "bounding_box": ",".join(str(round(v, 5)) for v in bbox),
            "temporal": f"{start:%Y-%m-%dT%H:%M:%SZ},",
            "sort_key": "-start_date",
            "page_size": 100,
        }
    )
    try:
        with urllib.request.urlopen(f"{CMR_URL}?{q}", timeout=30) as r:
            entries = json.load(r)["feed"]["entry"]
    except Exception:  # noqa: BLE001
        raise UpstreamError("NASA CMR search failed") from None
    newest = {}
    for e in entries:  # already newest first
        parts = e["title"].split("_")
        tile = parts[3] if len(parts) > 3 else e["title"]
        if tile in newest:
            continue
        urls = {}
        for link in e.get("links", []):
            href = link.get("href", "")
            for layer in ("VEG-DIST-STATUS", "VEG-DIST-DATE"):
                if href.endswith(f"_{layer}.tif") and link.get("rel", "").endswith("/data#"):
                    urls[layer] = href
        if len(urls) == 2:
            newest[tile] = {"title": e["title"], "tile": tile, **urls}
    return list(newest.values())


def earthdata_env():
    """GDAL options for authenticated reads. Raises CredentialsMissing with exact steps."""
    token = os.environ.get("EARTHDATA_TOKEN") or _env_file_value("EARTHDATA_TOKEN")
    if token:
        return {"GDAL_HTTP_HEADERS": f"Authorization: Bearer {token}"}
    netrc = os.path.expanduser("~/.netrc")
    try:
        has_entry = "urs.earthdata.nasa.gov" in open(netrc).read()
    except OSError:
        has_entry = False
    if has_entry:
        return {"GDAL_HTTP_NETRC": "YES", "GDAL_HTTP_COOKIEFILE": "/dev/null", "GDAL_HTTP_COOKIEJAR": "/dev/null"}
    raise CredentialsMissing(
        "DIST-ALERT data needs an Earthdata login: set EARTHDATA_TOKEN or add a urs.earthdata.nasa.gov entry to ~/.netrc"
    )


def read_granule(granule, geom):
    """Read (status, date, mask, pixel_ha) for a granule over the polygon. UNVERIFIED against live data."""
    import rasterio
    from rasterio.features import geometry_mask
    from rasterio.warp import transform_geom
    from rasterio.windows import from_bounds

    opts = earthdata_env()
    with rasterio.Env(GDAL_HTTP_TIMEOUT="60", CPL_VSIL_CURL_ALLOWED_EXTENSIONS=".tif", **opts):
        try:
            with rasterio.open(granule["VEG-DIST-STATUS"]) as ds:
                g = transform_geom("EPSG:4326", ds.crs, geom.__geo_interface__)
                from shapely.geometry import shape

                gb = shape(g).bounds
                win = from_bounds(*gb, transform=ds.transform).round_offsets().round_lengths()
                status = ds.read(1, window=win, boundless=True, fill_value=255)
                tr = ds.window_transform(win)
            with rasterio.open(granule["VEG-DIST-DATE"]) as ds:
                dist_date = ds.read(1, window=win, boundless=True, fill_value=-1)
        except rasterio.errors.RasterioIOError:
            raise UpstreamError("DIST-ALERT read failed (login rejected or file unreachable)") from None
    mask = geometry_mask([g], out_shape=status.shape, transform=tr, invert=True)
    return status, dist_date, mask


def summarize_dist(status, dist_date, mask, days, today=None):
    """Pure numpy: hectares in the polygon flagged as vegetation disturbance in the last N days."""
    today = today or datetime.now(timezone.utc).date()
    cutoff = (today - DIST_EPOCH).days - days
    active = np.isin(status, DIST_ACTIVE_STATUS) & mask
    recent = active & (dist_date >= cutoff)
    dated = active & (dist_date > 0)
    latest = DIST_EPOCH + timedelta(days=int(dist_date[dated].max())) if dated.any() else None
    return {
        "latest_alert_date": latest.isoformat() if latest else None,
        "alert_ha_in_window": float(recent.sum() * PIXEL_HA_30M),
        "alert_ha_any_date": float(active.sum() * PIXEL_HA_30M),
        "pixels_by_status": {int(s): int(((status == s) & mask).sum()) for s in np.unique(status[mask])},
    }


def granule_date(title):
    """Best-effort acquisition date (YYYY-MM-DD) from an OPERA granule title; None when it does not parse."""
    m = re.search(r"_(\d{4})(\d{2})(\d{2})T\d{6}Z_", title)
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else None


def dist_alerts(geom, days, reader=None, today=None):
    require_shared_keys_allowed()
    reader = reader or read_granule
    today = today or datetime.now(timezone.utc).date()
    if reader is read_granule:
        earthdata_env()  # fail fast, before any search work
    granules = search_dist_granules(geom.bounds, days)
    total = {"alert_ha_in_window": 0.0, "alert_ha_any_date": 0.0}
    by_status = {}
    used = []
    latest_alert = None
    for g in granules:
        status, dist_date, mask = reader(g, geom)
        if not mask.any():
            continue
        s = summarize_dist(status, dist_date, mask, days)
        total["alert_ha_in_window"] += s["alert_ha_in_window"]
        total["alert_ha_any_date"] += s["alert_ha_any_date"]
        for k, v in s["pixels_by_status"].items():
            by_status[k] = by_status.get(k, 0) + v
        if s["latest_alert_date"] and (latest_alert is None or s["latest_alert_date"] > latest_alert):
            latest_alert = s["latest_alert_date"]
        used.append(g["title"])
    granule_dates = [d for d in (granule_date(t) for t in used) if d]
    return {
        **total,
        "pixels_by_status": by_status,
        "granules": used,
        "days": days,
        "window_start": (today - timedelta(days=days)).isoformat(),
        "window_end": today.isoformat(),
        "latest_alert_date": latest_alert,
        "latest_granule_date": max(granule_dates) if granule_dates else None,
    }
