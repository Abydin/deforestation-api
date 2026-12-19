"""Read Hansen Global Forest Change tiles and summarise forest loss inside a polygon.

Data: UMD / Hansen et al. Global Forest Change v1.13 (2000 to 2025), 30 m,
public tiles, worldwide between 80N and 60S. HANSEN_BASE can point at a local folder of the same files.
A local cache of Cloud Optimized GeoTIFFs in HANSEN_CACHE (default data/hansen) is preferred when a
tile is present there. A tile that is missing is read over HTTP and, unless HANSEN_AUTOCACHE=0, also
queued for background caching (deforestation_engine/tilecache.py), so the next request for that area is fast.
scripts/fetch_tiles.py pre-fetches tiles by name or bounding box.
"""
import math
import os
from collections import defaultdict

import numpy as np
from shapely.geometry import box

from . import config, deadline, tilecache
from .errors import ApiError

HANSEN_BASE = os.environ.get(
    "HANSEN_BASE",
    "https://storage.googleapis.com/earthenginepartners-hansen/GFC-2025-v1.13",
)
HANSEN_NAME = os.environ.get("HANSEN_NAME", "Hansen_GFC-2025-v1.13")


def _default_cache():
    """data/hansen in a repo checkout (pyproject.toml next to the package). Installed as a package, the folder above the package is
    site-packages, which must never receive a cache, so it is data/hansen under the working directory instead."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    base = root if os.path.isfile(os.path.join(root, "pyproject.toml")) else os.getcwd()
    return os.path.join(base, "data", "hansen")


HANSEN_CACHE = os.environ.get("HANSEN_CACHE", _default_cache())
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


class HansenUnavailable(Exception):
    """The Hansen read failed or ran out of time even after one retry. `timed_out` says which. The message is safe to show."""

    def __init__(self, message, timed_out=False):
        super().__init__(message)
        self.timed_out = timed_out


def read_window_retry(tid, bbox, budget_end):
    """read_window with a per-attempt deadline and ONE automatic retry (a cold or stalled connection is usually fine the second time).
    Never waits past budget_end (a deadline.now() value). Raises HansenUnavailable."""
    last_timeout = False
    for attempt in (1, 2):
        left = budget_end - deadline.now()
        if left <= 0:
            break
        try:
            return deadline.call(read_window, tid, bbox, seconds=min(deadline.HANSEN_ATTEMPT_S, left), core=True)
        except deadline.DeadlineExceeded:
            last_timeout = True
        except OSError:  # includes rasterio's RasterioIOError
            last_timeout = False
    if last_timeout:
        raise HansenUnavailable("the Hansen tree cover data server did not answer in time", timed_out=True)
    raise HansenUnavailable("the Hansen tree cover data server could not be read", timed_out=False)


def pixel_window(bbox, transform, width, height):
    """The whole-pixel window covering bbox: floor the near edge, ceil the far edge, at least one pixel each way.

    from_bounds().round_lengths() rounds each length separately, so a box narrower than about half a pixel came out
    0 wide and the mask step crashed. Taking every pixel the box touches is also the only sound reading of a
    sub-pixel plot. Clamped to the raster, and never empty for a box that overlaps it.
    """
    x0, y0 = (bbox[0] - transform.c) / transform.a, (bbox[3] - transform.f) / transform.e  # upper-left (north-up grid, no rotation)
    x1, y1 = (bbox[2] - transform.c) / transform.a, (bbox[1] - transform.f) / transform.e  # lower-right
    eps = 1e-6
    c0 = min(max(int(math.floor(min(x0, x1) + eps)), 0), width - 1)
    r0 = min(max(int(math.floor(min(y0, y1) + eps)), 0), height - 1)
    c1 = min(max(int(math.ceil(max(x0, x1) - eps)), c0 + 1), width)
    r1 = min(max(int(math.ceil(max(y0, y1) - eps)), r0 + 1), height)
    from rasterio.windows import Window

    return Window(c0, r0, c1 - c0, r1 - r0)


def read_window(tid: str, bbox):
    """Return (loss, treecover, transform) for the bbox clipped to one tile."""
    import rasterio

    with rasterio.Env(
        GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR",
        CPL_VSIL_CURL_ALLOWED_EXTENSIONS=".tif",
        **deadline.gdal_options(core=True),  # per-request timeout, connect timeout, one GDAL retry, stalled-transfer abort
    ):
        with rasterio.open(layer_path("lossyear", tid)) as ds:
            win = pixel_window(bbox, ds.transform, ds.width, ds.height)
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
    if any(p.get("sub_pixel_plot") for p in parts):
        total["sub_pixel_plot"] = True  # smaller than one 30 m pixel: status comes from the pixel(s) it touches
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
    budget_end = deadline.now() + deadline.BUDGET_S  # the whole analysis stops waiting here, before the request timeout fires
    for tid in tiles_for_bbox(minx, miny, maxx, maxy):
        tminx, tminy, tmaxx, tmaxy = tile_bounds(tid)
        bbox = (max(minx, tminx), max(miny, tminy), min(maxx, tmaxx), min(maxy, tmaxy))
        if bbox[0] >= bbox[2] or bbox[1] >= bbox[3]:
            continue
        loss, tc, transform = read_window_retry(tid, bbox, budget_end)
        mask = geometry_mask([geom], out_shape=loss.shape, transform=transform, invert=True)
        rows = np.arange(loss.shape[0])
        lats = transform.f + (rows + 0.5) * transform.e
        row_ha = np.array([pixel_area_ha(float(l)) for l in lats])
        sub_pixel = False
        piece = geom.intersection(box(*bbox))
        piece_ha = 0.0 if piece.is_empty else piece.area * M_PER_DEG ** 2 * math.cos(math.radians(piece.centroid.y)) / 1e4
        if not mask.any() or (0 < piece_ha < float(row_ha.min())):
            # Smaller than one pixel, or a sliver holding no pixel centre. Use the pixels the plot touches for the forest
            # and loss status, and scale their area down to the plot's true area, so the reported area stays honest.
            touched = geometry_mask([geom], out_shape=loss.shape, transform=transform, invert=True, all_touched=True)
            if not touched.any() and not piece.is_empty:
                # so small that rasterio finds no pixel at all (for example 1e-8 degrees, on a pixel corner): take the pixel holding its centroid
                c = piece.centroid
                col = min(max(int((c.x - transform.c) / transform.a), 0), touched.shape[1] - 1)
                row = min(max(int((c.y - transform.f) / transform.e), 0), touched.shape[0] - 1)
                touched[row, col] = True
            touched_ha = float((row_ha[:, None] * touched).sum())
            if touched.any() and touched_ha > 0 and piece_ha > 0:
                mask, row_ha, sub_pixel = touched, row_ha * (piece_ha / touched_ha), True
        part = summarize(loss, tc, mask, row_ha, min_canopy, from_year, to_year)
        if sub_pixel:
            part["sub_pixel_plot"] = True
        n_rows, n_cols = loss.shape
        jobs = {}  # layer -> (error field, label, future). Each runs in parallel and gets its own deadline.

        def wc_layer():
            from . import worldcover

            try:  # the baseline is an extra: a failure here must not cost the Hansen result
                wc = worldcover.read_classes(transform.c, transform.f, n_rows, n_cols)
                return {"worldcover": worldcover.summarize(loss, tc, wc, mask, row_ha, min_canopy, to_year)}
            except worldcover.WorldCoverUnavailable as e:
                return {"worldcover_error": str(e)}
            except Exception as e:  # noqa: BLE001
                return {"worldcover_error": f"WorldCover comparison failed ({type(e).__name__})"}

        def jrc_layer():
            from . import jrc

            try:  # an extra, like WorldCover: a failure here must not cost the Hansen result
                frac, decimated = jrc.read_forest_fraction(transform.c, transform.f, n_rows, n_cols)
                return {"jrc": jrc.summarize(loss, tc, frac, mask, row_ha, min_canopy, to_year), "jrc_decimated": decimated}
            except jrc.JrcUnavailable as e:
                return {"jrc_error": str(e)}
            except Exception as e:  # noqa: BLE001
                return {"jrc_error": f"EU JRC GFC2020 comparison failed ({type(e).__name__})"}

        def nf_layer():
            from . import natural_forest as nf

            try:  # an extra too: a failure here must not cost the Hansen result
                natural, no_data, decimated = nf.read_natural_fraction(transform.c, transform.f, n_rows, n_cols)
                return {"natural_forest": nf.summarize(loss, tc, natural, no_data, mask, row_ha, min_canopy, to_year), "natural_forest_decimated": decimated}
            except nf.NaturalForestUnavailable as e:
                return {"natural_forest_error": str(e)}
            except Exception as e:  # noqa: BLE001
                return {"natural_forest_error": f"Natural Forests of the World comparison failed ({type(e).__name__})"}

        def ft_layer():
            from . import forest_typology as ft

            try:  # an extra too: a failure here must not cost the Hansen result
                res, decimated = ft.analyse(typology, loss, tc, mask, row_ha, min_canopy, to_year, transform.c, transform.f)
                return {"forest_typology": res, "forest_typology_decimated": decimated}
            except ft.ForestTypologyUnavailable as e:
                return {"forest_typology_error": str(e)}
            except Exception as e:  # noqa: BLE001
                return {"forest_typology_error": f"Forest Typology comparison failed ({type(e).__name__})"}

        def start(error_field, label, layer_fn):
            try:
                jobs[error_field] = (label, deadline.submit(layer_fn))
            except ApiError:  # the reader pool is full: skip this comparison, keep the Hansen result
                part[error_field] = f"{label} comparison skipped: the server is busy reading satellite data, retry shortly"

        if baseline == "worldcover2020":
            start("worldcover_error", "WorldCover", wc_layer)
        if jrc_baseline:
            start("jrc_error", "EU JRC GFC2020", jrc_layer)
        if natural_forest:
            start("natural_forest_error", "Natural Forests of the World", nf_layer)
        if typology:
            start("forest_typology_error", "Forest Typology", ft_layer)
        layer_end = min(deadline.now() + deadline.LAYER_S, budget_end)  # one shared start, so the layers wait side by side, not in a row
        for error_field, (label, fut) in jobs.items():
            try:
                part.update(deadline.wait(fut, layer_end - deadline.now()))
            except deadline.DeadlineExceeded:
                part[error_field] = f"{label} comparison timed out (the data server was slow); the Hansen result is complete, retry later for this comparison"
        parts.append(part)
    return combine(parts)
