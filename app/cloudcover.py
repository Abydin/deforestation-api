"""Less cloudy days for a plot, from NASA CMR granule metadata (public, no key, no login).

For a plot and a date it lists the nearest days on which NASA HLS (Harmonized Landsat Sentinel-2, v2.0) has a scene over the plot whose
cloud cover is at or below a limit, so the page can offer them as dates to load. Nothing here reads an image: CMR returns metadata only.

Facts checked live on 2026-12-15 against https://cmr.earthdata.nasa.gov/search/granules.json :
- short_name[]=HLSS30 and short_name[]=HLSL30 with version=2.0 can be asked in one request. Each granule has `cloud_cover` (a string, percent), `time_start`
  and a title such as HLS.S30.T20LNP.2025184T... (S30 is Sentinel-2, L30 is Landsat 8 and 9). `cloud_cover=0,30` filters on the server, and
  `bounding_box=west,south,east,north` selects the scenes that touch the plot.
- `cloud_cover` is for the WHOLE scene, an MGRS tile roughly 110 km square, not for the plot. A scene at 10 percent can still have cloud on the plot, and one at 60
  percent can be clear over it. The page says so.
- The page shows imagery from NASA GIBS, which carries the same HLS scenes a few days after the pass, so dates newer than imagery.LATENCY_DAYS are left out.
"""
import json
import threading
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

from . import imagery, nasa

PRODUCTS = {"S30": ("gibs_hls_s30", "Sentinel-2"), "L30": ("gibs_hls_l30", "Landsat 8 and 9")}  # title field 2 of HLS.<S30|L30>.<tile>.<time>.v2.0
FIRST_DATE = imagery.L30_FIRST  # HLS Landsat starts here; nothing earlier exists
MAX_WINDOW_DAYS = 90
DEFAULT_WINDOW_DAYS = 30
MAX_RESULTS = 20
DEFAULT_RESULTS = 8
DEFAULT_MAX_CLOUD = 30
PAGE_SIZE = 200  # two sensors, a few overlapping tiles, up to 181 days: 200 holds a normal window, `truncated` says when it does not
TIMEOUT_S = 10
CACHE_TTL_S = 600
CACHE_MAX = 128

SOURCE = "NASA CMR granule search (HLSS30 and HLSL30 v2.0, cloud_cover attribute)"
NOTE = (
    "Cloud cover is a percentage for the whole satellite scene (an area roughly 110 km square), not for your plot, so a day listed here can still have cloud "
    "over the plot and a day left out could have been clear over it. It is a shortlist to try, not a guarantee. Dates are the day the satellite passed (UTC); "
    f"imagery reaches the map layer about {imagery.LATENCY_DAYS} days later, so the newest days are left out."
)

_cache = {}
_cache_lock = threading.Lock()


def _bbox(geom):
    """west, south, east, north rounded to 5 decimals (about 1 m), widened to at least 0.00002 degrees so a tiny plot is still a box."""
    minx, miny, maxx, maxy = geom.bounds
    out = [round(minx, 5), round(miny, 5), round(maxx, 5), round(maxy, 5)]
    if out[2] - out[0] < 2e-5:
        out[2] = round(out[0] + 2e-5, 5)
    if out[3] - out[1] < 2e-5:
        out[3] = round(out[1] + 2e-5, 5)
    return out


def window(centre, window_days, today=None):
    """(start, end) dates to search: `window_days` either side of `centre`, never before HLS exists, never newer than GIBS can have. start > end means nothing to search."""
    today = today or datetime.now(timezone.utc).date()
    start = max(centre - timedelta(days=window_days), FIRST_DATE)
    end = min(centre + timedelta(days=window_days), today - timedelta(days=imagery.LATENCY_DAYS))
    return start, end


MAX_RESPONSE_BYTES = 8_000_000  # about 2 MB for 150 granules; a larger body is refused rather than parsed


def fetch_granules(bbox, start, end, max_cloud):
    """Public CMR search. Returns (entries, hits) where hits is how many granules matched in all. Raises nasa.UpstreamError (safe message)."""
    q = urllib.parse.urlencode(
        [
            ("short_name[]", "HLSS30"), ("short_name[]", "HLSL30"), ("version", "2.0"),
            ("bounding_box", ",".join(f"{v:.5f}" for v in bbox)),
            ("temporal", f"{start:%Y-%m-%d}T00:00:00Z,{end:%Y-%m-%d}T23:59:59Z"),
            ("cloud_cover", f"0,{max_cloud}"), ("sort_key", "start_date"), ("page_size", PAGE_SIZE),
        ]
    )
    try:
        with urllib.request.urlopen(f"{nasa.CMR_URL}?{q}", timeout=TIMEOUT_S) as r:
            hits = int(r.headers.get("CMR-Hits", "0") or 0)
            raw = r.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ValueError("response too large")
        entries = json.loads(raw)["feed"].get("entry") or []
        if not isinstance(entries, list):
            raise ValueError("unexpected response shape")
    except Exception:  # noqa: BLE001 - network, HTTP and JSON faults all mean the same to a caller
        raise nasa.UpstreamError("NASA CMR search failed or timed out") from None
    return entries, hits


def pick(entries, centre, limit):
    """The nearest days to `centre`: one row per day and sensor (the clearest scene of that day), nearest first, ties by less cloud."""
    best = {}
    for e in entries:
        try:
            day = date.fromisoformat(str(e["time_start"])[:10])
            cloud = float(e["cloud_cover"])
            product = str(e["title"]).split(".")[1]
        except (KeyError, ValueError, IndexError, TypeError):
            continue  # a granule with no usable date, cloud value or name is skipped, never guessed
        if product not in PRODUCTS or not 0 <= cloud <= 100:
            continue
        key = (day, product)
        if key not in best or cloud < best[key]:
            best[key] = cloud
    rows = []
    for (day, product), cloud in best.items():
        layer_id, sensor = PRODUCTS[product]
        rows.append({"date": day.isoformat(), "cloud_cover": round(cloud), "layer_id": layer_id, "sensor": sensor, "days_from_centre": (day - centre).days})
    rows.sort(key=lambda r: (abs(r["days_from_centre"]), r["cloud_cover"], r["date"], r["layer_id"]))
    return rows[:limit], len(rows)


def search(geom, centre, window_days=DEFAULT_WINDOW_DAYS, max_cloud=DEFAULT_MAX_CLOUD, limit=DEFAULT_RESULTS, today=None):
    """The `/v1/imagery-dates` answer for a polygon. Blocking (one CMR call, at most TIMEOUT_S); run it through limits.run_guarded."""
    start, end = window(centre, window_days, today)
    bbox = _bbox(geom)
    base = {
        "provider": SOURCE, "centre_date": centre.isoformat(), "window_days": window_days, "max_cloud": max_cloud, "bbox": bbox,
        "searched_from": start.isoformat(), "searched_to": end.isoformat(), "note": NOTE,
    }
    if start > end:
        return {**base, "dates": [], "scenes_matching": 0, "truncated": False}
    key = (tuple(bbox), start, end, max_cloud, centre, limit)
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < CACHE_TTL_S:
            return hit[1]
    entries, hits = fetch_granules(bbox, start, end, max_cloud)
    rows, _ = pick(entries, centre, limit)
    out = {**base, "dates": rows, "scenes_matching": max(hits, len(entries)), "truncated": hits > len(entries)}
    with _cache_lock:
        if len(_cache) >= CACHE_MAX:
            _cache.clear()
        _cache[key] = (now, out)
    return out
