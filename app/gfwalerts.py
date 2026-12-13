"""Near real time forest alerts from the public Global Forest Watch tile cache. No key, no login.

Sources (same pattern, tried in this order by recent.py):
  gfw_integrated_alerts  GLAD-L, GLAD-S2 and RADD combined, daily, 30N to 30S, 10 m
  wur_radd_alerts        RADD radar alerts (Wageningen University), humid tropics, 10 m, 6 to 12 day revisit

How the data is read: GET https://data-api.globalforestwatch.org/dataset/<name>/latest gives the newest
version and its content_date, then the PNG tiles
https://tiles.globalforestwatch.org/<name>/<version>/default/{z}/{x}/{y}.png are fetched, decoded and
counted inside the polygon.

Pixel encoding (red, green, blue, and alpha for the integrated set). Taken from GFW's own front-end
decoders (github.com/wri/gfw, providers/datasets-provider/config.js, integratedAlerts8Bit and RADDs):
  day        = red * 255 + green, days since 2014-12-31; 0 means no alert
  confidence = floor(blue / 100) - 1, so blue 100 to 199 is low and 200 to 255 is high
  alpha      = (integrated only) three 2-bit fields, GLAD-L (bits 6-7), GLAD-S2 (bits 4-5), RADD (bits 2-3),
               each 0 none, 1 low, 2 high
The day decoding was also checked against the data: the earliest dates are 2019-01 in Africa and 2020-01
elsewhere (the documented start of each archive), no date is later than the dataset's content_date,
and at the native zoom 97 to 100 percent of RADD pixels carry the same day in the integrated set.
The confidence and alpha-bit meanings come from the GFW source only and were not checked independently.

Fail soft: every function here raises nasa.UpstreamError with a key-free message, never anything else.
"""
import json
import math
import threading
import time
import urllib.error
import urllib.request
import warnings
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

import numpy as np
from shapely.ops import transform as shp_transform

from . import config
from .nasa import DisabledInPublicMode, UpstreamError

LATEST_URL = "https://data-api.globalforestwatch.org/dataset/{dataset}/latest"
TILE_URL = "https://tiles.globalforestwatch.org/{dataset}/{version}/default/{z}/{x}/{y}.png"
USER_AGENT = "deforestation-api (open source forest check)"
SOURCES = ("gfw_integrated_alerts", "wur_radd_alerts")
LABELS = {
    "gfw_integrated_alerts": "GFW integrated deforestation alerts (GLAD-L, GLAD-S2 and RADD combined), daily, 30N to 30S",
    "wur_radd_alerts": "RADD radar forest disturbance alerts (Wageningen University), humid tropics",
}
EPOCH = date(2014, 12, 31)
HIGH_CONFIDENCE_BLUE = 200
TILE_PX = 256
MAX_ZOOM = 14  # about 10 m, the native resolution of both sets
PROBE_ZOOM = 8  # one coarse tile around the polygon: is the feed live in this region at all?
MAX_TILES = 36
HTTP_TIMEOUT_S = 25
LATEST_TTL_S = 3600
R_EARTH = 6378137.0
SYSTEMS = (("glad_l", 6), ("glad_s2", 4), ("radd", 2))

_latest_cache = {}
_latest_lock = threading.Lock()


def require_allowed():
    """GFW tiles state no usage terms, so public mode does not read them unless the operator opts in (PUBLIC_ALLOW_GFW)."""
    if not config.gfw_allowed():
        raise DisabledInPublicMode(config.GFW_DISABLED_REASON)


def _get(url, accept_missing=False):
    """Bytes, or None for a tile the server does not have (only when accept_missing)."""
    require_allowed()
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_S) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        # GFW answers 500 for integrated tiles outside its 30N-30S footprint
        if accept_missing and e.code in (403, 404, 500):
            return None
        raise UpstreamError("GFW tile request failed") from None
    except Exception:  # noqa: BLE001
        raise UpstreamError("GFW tile request failed") from None


def latest(dataset, now=None):
    """(version, content_date) of the newest dataset version, cached for an hour."""
    require_allowed()
    now = now if now is not None else time.monotonic()
    with _latest_lock:
        hit = _latest_cache.get(dataset)
        if hit and now - hit[0] < LATEST_TTL_S:
            return hit[1]
    try:
        doc = json.loads(_get(LATEST_URL.format(dataset=dataset)))["data"]
        out = (doc["version"], doc["metadata"]["content_date"])
        date.fromisoformat(out[1])
    except UpstreamError:
        raise UpstreamError("GFW data API request failed") from None
    except Exception:  # noqa: BLE001
        raise UpstreamError("GFW data API answer was not understood") from None
    with _latest_lock:
        _latest_cache[dataset] = (now, out)
    return out


# ---- web mercator tile maths ------------------------------------------------------------

def tile_xy(lon, lat, z):
    n = 2 ** z
    x = int((lon + 180.0) / 360.0 * n)
    y = int((1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * n)
    return min(max(x, 0), n - 1), min(max(y, 0), n - 1)


def tile_range(bbox, z):
    minx, miny, maxx, maxy = bbox
    x0, y1 = tile_xy(minx, miny, z)
    x1, y0 = tile_xy(maxx, maxy, z)
    return x0, x1, y0, y1  # inclusive; y grows southward


def pick_zoom(bbox, max_tiles=MAX_TILES):
    """Highest zoom up to MAX_ZOOM whose tile count for the bbox stays within max_tiles."""
    for z in range(MAX_ZOOM, 0, -1):
        x0, x1, y0, y1 = tile_range(bbox, z)
        if (x1 - x0 + 1) * (y1 - y0 + 1) <= max_tiles:
            return z
    return 1


def to_mercator(lon, lat, z=None):
    return R_EARTH * math.radians(lon), R_EARTH * math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))


def merc_lat(y):
    return math.degrees(2 * math.atan(math.exp(y / R_EARTH)) - math.pi / 2)


# ---- decoding ---------------------------------------------------------------------------

def decode_png(data):
    """PNG bytes to an int array (bands, 256, 256). GDAL reads PNG, so no Pillow needed."""
    import rasterio
    from rasterio.errors import NotGeoreferencedWarning

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", NotGeoreferencedWarning)  # map tiles carry no georeferencing, by design
            with rasterio.MemoryFile(data) as mf, mf.open() as ds:
                a = ds.read().astype(np.int32)
    except Exception:  # noqa: BLE001
        raise UpstreamError("GFW tile was not a readable PNG") from None
    if a.ndim != 3 or a.shape[0] < 3 or a.shape[1:] != (TILE_PX, TILE_PX):
        raise UpstreamError("GFW tile had an unexpected shape")
    return a


def decode_pixels(bands):
    """bands (3 or 4, h, w) -> dict of arrays: day (0 = none), high (bool), alpha (None for 3-band sets)."""
    day = bands[0] * 255 + bands[1]
    alpha = bands[3] if bands.shape[0] >= 4 else None
    valid = day > 0
    if alpha is not None:
        valid &= alpha > 0  # integrated: no system flagged this pixel
    day = np.where(valid, day, 0)
    return {"day": day, "high": valid & (bands[2] >= HIGH_CONFIDENCE_BLUE), "alpha": alpha}


def day_to_date(day):
    return EPOCH + timedelta(days=int(day))


def summarize(pix, mask, row_ha, window_start_day):
    """Pure numpy. pix from decode_pixels on the mosaic, mask True inside the polygon,
    row_ha hectares per pixel for each row. Returns hectares and dates."""
    day, high, alpha = pix["day"], pix["high"], pix["alpha"]
    w = row_ha[:, None]
    inside = (day > 0) & mask
    recent = inside & (day >= window_start_day)
    out = {
        "alert_ha_in_window": float((w * recent).sum()),
        "alert_ha_high_confidence_in_window": float((w * (recent & high)).sum()),
        "alert_ha_any_date": float((w * inside).sum()),
        "freshest_alert_date": day_to_date(day[inside].max()).isoformat() if inside.any() else None,
        "footprint_alert_pixels": int((day > 0).sum()),
        "footprint_freshest_date": day_to_date(day.max()).isoformat() if (day > 0).any() else None,
    }
    if alpha is not None:
        out["ha_in_window_by_system"] = {
            name: float((w * (recent & (((alpha >> shift) & 3) > 0))).sum()) for name, shift in SYSTEMS
        }
    return out


# ---- reading ----------------------------------------------------------------------------

def _mosaic(dataset, version, z, x0, x1, y0, y1, accept_missing=False):
    """Fetch the tiles in parallel and stitch them.

    accept_missing is for the coverage probe only: a tile the server lacks then counts as empty. When
    reading the polygon itself a missing tile is an error, so a gap can never pass as "no alerts"."""
    coords = [(x, y) for y in range(y0, y1 + 1) for x in range(x0, x1 + 1)]

    def one(xy):
        data = _get(TILE_URL.format(dataset=dataset, version=version, z=z, x=xy[0], y=xy[1]), accept_missing=accept_missing)
        return None if data is None else decode_png(data)

    with ThreadPoolExecutor(max_workers=8) as pool:
        tiles = list(pool.map(one, coords))
    bands = max((t.shape[0] for t in tiles if t is not None), default=3)
    big = np.zeros((bands, (y1 - y0 + 1) * TILE_PX, (x1 - x0 + 1) * TILE_PX), dtype=np.int32)
    for (x, y), t in zip(coords, tiles):
        if t is None:
            continue
        r, c = (y - y0) * TILE_PX, (x - x0) * TILE_PX
        big[: t.shape[0], r : r + TILE_PX, c : c + TILE_PX] = t
    return big


def probe(dataset, geom):
    """Is this feed live around the polygon? One coarse tile. Returns (alert_pixels, freshest_date or None)."""
    version, _ = latest(dataset)
    c = geom.centroid
    x, y = tile_xy(c.x, c.y, PROBE_ZOOM)
    big = _mosaic(dataset, version, PROBE_ZOOM, x, x, y, y, accept_missing=True)
    day = decode_pixels(big)["day"]
    return int((day > 0).sum()), (day_to_date(day.max()).isoformat() if (day > 0).any() else None)


def analyse(geom, dataset, days, today=None):
    """Alerts inside the polygon for the last `days` days. Raises UpstreamError (key-free) on any fault."""
    from rasterio.features import geometry_mask
    from rasterio.transform import Affine

    today = today or datetime.now(timezone.utc).date()
    version, content_date = latest(dataset)
    bbox = geom.bounds
    z = pick_zoom(bbox)
    x0, x1, y0, y1 = tile_range(bbox, z)
    big = _mosaic(dataset, version, z, x0, x1, y0, y1)
    res = 2 * math.pi * R_EARTH / (TILE_PX * 2 ** z)
    ox, oy = -math.pi * R_EARTH + x0 * TILE_PX * res, math.pi * R_EARTH - y0 * TILE_PX * res
    transform = Affine(res, 0, ox, 0, -res, oy)
    rows = np.arange(big.shape[1])
    lats = np.array([merc_lat(oy - (r + 0.5) * res) for r in rows])
    row_ha = (res * np.cos(np.radians(lats))) ** 2 / 1e4
    mgeom = shp_transform(lambda xs, ys, zs=None: tuple(zip(*[to_mercator(x, y) for x, y in zip(xs, ys)])), geom)
    mask = geometry_mask([mgeom], out_shape=big.shape[1:], transform=transform, invert=True)
    window_start_day = (today - EPOCH).days - days
    s = summarize(decode_pixels(big), mask, row_ha, window_start_day)
    centre_lat = (bbox[1] + bbox[3]) / 2
    return {
        "dataset": dataset,
        "version": version,
        "content_date": content_date,
        "window_start": (today - timedelta(days=days)).isoformat(),
        "window_end": today.isoformat(),
        "days": days,
        "zoom": z,
        "pixel_size_m": round(res * math.cos(math.radians(centre_lat)), 1),
        "tiles": (x1 - x0 + 1) * (y1 - y0 + 1),
        **s,
    }
