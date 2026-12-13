"""Read Hansen Global Forest Change tiles and summarise forest loss inside a polygon.

Data: UMD / Hansen et al. Global Forest Change v1.13 (2000 to 2025), 30 m,
public tiles, worldwide between 80N and 60S. HANSEN_BASE can point at a local folder of the same files.
A local cache of Cloud Optimized GeoTIFFs in HANSEN_CACHE (default data/hansen) is preferred when a
tile is present there. A tile that is missing is read over HTTP and, unless HANSEN_AUTOCACHE=0, also
queued for background caching (app/tilecache.py), so the next request for that area is fast.
scripts/fetch_tiles.py pre-fetches tiles by name or bounding box.
"""
import math
import os
from collections import defaultdict

import numpy as np

from . import config, tilecache

HANSEN_BASE = os.environ.get(
    "HANSEN_BASE",
    "https://storage.googleapis.com/earthenginepartners-hansen/GFC-2025-v1.13",
)
HANSEN_NAME = os.environ.get("HANSEN_NAME", "Hansen_GFC-2025-v1.13")
HANSEN_CACHE = os.environ.get(
    "HANSEN_CACHE", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "hansen")
)
LATEST_YEAR = 2025
MAX_SIDE_DEG = config.max_side_deg()  # refuse polygons whose bounding box is wider or taller than this (docs text; parse_geometry reads config live)
PIXEL_DEG = 0.00025
M_PER_DEG = 111320.0


def tile_id(lat: float, lon: float) -> str:
    """Tiles are 10x10 degrees, named by the upper-left corner, e.g. 10N_000E."""
    top = math.floor(lat / 10) * 10 + 10
    left = math.floor(lon / 10) * 10
    return f"{abs(top):02d}{'N' if top >= 0 else 'S'}_{abs(left):03d}{'E' if left >= 0 else 'W'}"


def tile_bounds(tid: str):
    top = int(tid[:2]) * (1 if tid[2] == "N" else -1)
    left = int(tid[4:7]) * (1 if tid[7] == "E" else -1)
    return (left, top - 10, left + 10, top)  # minx, miny, maxx, maxy


def tiles_for_bbox(minx, miny, maxx, maxy):
    ids = set()
    eps = 1e-9
    for lat in (miny, maxy - eps if maxy - eps > miny else maxy):
        for lon in (minx, maxx - eps if maxx - eps > minx else maxx):
            ids.add(tile_id(lat, lon))
    # a bbox can span more than two tiles per axis only if it is over 10 degrees, which we refuse
    return sorted(ids)


def tiles_covering(minx, miny, maxx, maxy):
    """Every tile a bounding box touches, any size. tiles_for_bbox is the cheap two-per-axis version."""
    eps = 1e-9
    lo_x, lo_y = math.floor(minx / 10) * 10, math.floor(miny / 10) * 10
    lons = range(lo_x, max(lo_x, math.floor((maxx - eps) / 10) * 10) + 1, 10)
    lats = range(lo_y, max(lo_y, math.floor((maxy - eps) / 10) * 10) + 1, 10)
    return sorted({tile_id(lat, lon) for lat in lats for lon in lons})


def layer_path(layer: str, tid: str) -> str:
    """Local cached tile when present, else the HANSEN_BASE (HTTP or folder) location.

    A tile read over HTTP is also queued for background caching, so only the first request pays for it.
    """
    fn = f"{HANSEN_NAME}_{layer}_{tid}.tif"
    remote = f"{HANSEN_BASE}/{fn}"
    if HANSEN_CACHE:
        local = os.path.join(HANSEN_CACHE, fn)
        if os.path.exists(local):
            return local
        tilecache.request(remote, HANSEN_CACHE, fn)
    return remote


def pixel_area_ha(lat: float) -> float:
    return (PIXEL_DEG * M_PER_DEG) ** 2 * math.cos(math.radians(lat)) / 1e4


def read_window(tid: str, bbox):
    """Return (loss, treecover, transform) for the bbox clipped to one tile."""
    import rasterio
    from rasterio.windows import from_bounds

    with rasterio.Env(
        GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR",
        CPL_VSIL_CURL_ALLOWED_EXTENSIONS=".tif",
        GDAL_HTTP_TIMEOUT="120",
    ):
        with rasterio.open(layer_path("lossyear", tid)) as ds:
            win = from_bounds(*bbox, transform=ds.transform).round_offsets().round_lengths()
            loss = ds.read(1, window=win)
            transform = ds.window_transform(win)
        with rasterio.open(layer_path("treecover2000", tid)) as ds:
            tc = ds.read(1, window=win)
    return loss, tc, transform


def summarize(loss, tc, mask, row_ha, min_canopy, from_year, to_year):
    """Pure numpy maths so it can be tested without any network.

    loss: lossyear band (0 = no loss, 1..25 = 2001..2025). tc: tree cover 2000 in percent.
    mask: True inside the polygon. row_ha: hectares per pixel for each row (shape (rows,)).
    Forest at year Y = canopy >= min_canopy in 2000 and not lost up to Y.
    """
    w = row_ha[:, None] * np.ones_like(mask, dtype=float)
    inside = mask
    forest2000 = (tc >= min_canopy) & inside
    out = {
        "area_ha": float((w * inside).sum()),
        "forest_ha_2000": float((w * forest2000).sum()),
        "loss_ha_by_year": {},
    }
    for y in range(1, LATEST_YEAR - 2000 + 1):
        ha = float((w * (forest2000 & (loss == y))).sum())
        if ha > 0:
            out["loss_ha_by_year"][2000 + y] = ha
    lost_by_from = (loss >= 1) & (loss <= from_year - 2000)
    forest_at_from = forest2000 & ~lost_by_from
    lost_between = forest_at_from & (loss > from_year - 2000) & (loss <= to_year - 2000)
    out["forest_ha_at_from_year"] = float((w * forest_at_from).sum())
    out["loss_ha_between"] = float((w * lost_between).sum())
    return out


def _add_into(total, part):
    """Add a nested dict of numbers into total (any depth), so results that are dicts of dicts of hectares sum across Hansen tiles."""
    for k, v in part.items():
        if isinstance(v, dict):
            _add_into(total.setdefault(k, {}), v)
        else:
            total[k] = total.get(k, 0.0) + v


def combine(parts):
    total = defaultdict(float)
    by_year = defaultdict(float)
    extra = defaultdict(float)
    wc_error = jrc_error = nf_error = None
    jrc_extra, jrc_decimated = defaultdict(float), False
    nf_extra, nf_decimated = defaultdict(float), False
    ft_extra, ft_error, ft_decimated = {}, None, False
    for p in parts:
        ft_error = ft_error or p.get("forest_typology_error")
        ft_decimated = ft_decimated or p.get("forest_typology_decimated", False)
        if "forest_typology" in p:
            _add_into(ft_extra, p["forest_typology"])
        wc_error = wc_error or p.get("worldcover_error")
        jrc_error = jrc_error or p.get("jrc_error")
        nf_error = nf_error or p.get("natural_forest_error")
        jrc_decimated = jrc_decimated or p.get("jrc_decimated", False)
        nf_decimated = nf_decimated or p.get("natural_forest_decimated", False)
        for k, v in p.get("jrc", {}).items():
            jrc_extra[k] += v
        for k, v in p.get("natural_forest", {}).items():
            nf_extra[k] += v
        for k in ("area_ha", "forest_ha_2000", "forest_ha_at_from_year", "loss_ha_between"):
            total[k] += p[k]
        for y, ha in p["loss_ha_by_year"].items():
            by_year[y] += ha
        for k, v in p.get("worldcover", {}).items():
            extra[k] += v
    total["loss_ha_by_year"] = dict(sorted(by_year.items()))
    if wc_error:
        total["worldcover_error"] = wc_error  # partial WorldCover sums would be misleading, so drop them
    elif extra:
        total["worldcover"] = dict(extra)
    if jrc_error:
        total["jrc_error"] = jrc_error  # same: a partial sum over some tiles would mislead
    elif jrc_extra:
        total["jrc"] = dict(jrc_extra)
        total["jrc_decimated"] = jrc_decimated
    if nf_error:
        total["natural_forest_error"] = nf_error  # same: a partial sum over some tiles would mislead
    elif nf_extra:
        total["natural_forest"] = dict(nf_extra)
        total["natural_forest_decimated"] = nf_decimated
    if ft_error:
        total["forest_typology_error"] = ft_error  # same: a partial sum over some tiles would mislead
    elif ft_extra:
        total["forest_typology"] = ft_extra
        total["forest_typology_decimated"] = ft_decimated
    return dict(total)


def analyse(geom, min_canopy=30, from_year=2020, to_year=LATEST_YEAR, baseline=None, jrc_baseline=False, natural_forest=False, typology=None):
    """geom is a shapely geometry in EPSG:4326. baseline="worldcover2020" adds the ESA comparison, jrc_baseline=True the EU JRC GFC2020 one,
    natural_forest=True the Natural Forests of the World 2020 plantation check,
    typology=<forest_typology.make_plan(...)> the Forest Typology v2 beta annual check for the years in that plan."""
    from rasterio.features import geometry_mask

    minx, miny, maxx, maxy = geom.bounds
    parts = []
    for tid in tiles_for_bbox(minx, miny, maxx, maxy):
        tminx, tminy, tmaxx, tmaxy = tile_bounds(tid)
        bbox = (max(minx, tminx), max(miny, tminy), min(maxx, tmaxx), min(maxy, tmaxy))
        if bbox[0] >= bbox[2] or bbox[1] >= bbox[3]:
            continue
        loss, tc, transform = read_window(tid, bbox)
        mask = geometry_mask([geom], out_shape=loss.shape, transform=transform, invert=True)
        rows = np.arange(loss.shape[0])
        lats = transform.f + (rows + 0.5) * transform.e
        row_ha = np.array([pixel_area_ha(float(l)) for l in lats])
        part = summarize(loss, tc, mask, row_ha, min_canopy, from_year, to_year)
        if baseline == "worldcover2020":
            from . import worldcover

            try:  # the baseline is an extra: a failure here must not cost the Hansen result
                wc = worldcover.read_classes(transform.c, transform.f, loss.shape[0], loss.shape[1])
                part["worldcover"] = worldcover.summarize(loss, tc, wc, mask, row_ha, min_canopy, to_year)
            except worldcover.WorldCoverUnavailable as e:
                part["worldcover_error"] = str(e)
            except Exception as e:  # noqa: BLE001
                part["worldcover_error"] = f"WorldCover comparison failed ({type(e).__name__})"
        if jrc_baseline:
            from . import jrc

            try:  # an extra, like WorldCover: a failure here must not cost the Hansen result
                frac, decimated = jrc.read_forest_fraction(transform.c, transform.f, loss.shape[0], loss.shape[1])
                part["jrc"] = jrc.summarize(loss, tc, frac, mask, row_ha, min_canopy, to_year)
                part["jrc_decimated"] = decimated
            except jrc.JrcUnavailable as e:
                part["jrc_error"] = str(e)
            except Exception as e:  # noqa: BLE001
                part["jrc_error"] = f"EU JRC GFC2020 comparison failed ({type(e).__name__})"
        if natural_forest:
            from . import natural_forest as nf

            try:  # an extra too: a failure here must not cost the Hansen result
                natural, no_data, decimated = nf.read_natural_fraction(transform.c, transform.f, loss.shape[0], loss.shape[1])
                part["natural_forest"] = nf.summarize(loss, tc, natural, no_data, mask, row_ha, min_canopy, to_year)
                part["natural_forest_decimated"] = decimated
            except nf.NaturalForestUnavailable as e:
                part["natural_forest_error"] = str(e)
            except Exception as e:  # noqa: BLE001
                part["natural_forest_error"] = f"Natural Forests of the World comparison failed ({type(e).__name__})"
        if typology:
            from . import forest_typology as ft

            try:  # an extra too: a failure here must not cost the Hansen result
                part["forest_typology"], part["forest_typology_decimated"] = ft.analyse(
                    typology, loss, tc, mask, row_ha, min_canopy, to_year, transform.c, transform.f)
            except ft.ForestTypologyUnavailable as e:
                part["forest_typology_error"] = str(e)
            except Exception as e:  # noqa: BLE001
                part["forest_typology_error"] = f"Forest Typology comparison failed ({type(e).__name__})"
        parts.append(part)
    return combine(parts)
