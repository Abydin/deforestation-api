"""ESA WorldCover 2020 (v100) baseline: forest = class 10 (tree cover), 10 m.

Optional and clearly labelled. Tiles are 3x3 degree Cloud Optimized GeoTIFFs read
by window over HTTP. The WorldCover grid is exactly 3x finer than the Hansen grid
(1/12000 deg vs 0.00025 deg), so each Hansen pixel holds a 3x3 block of WorldCover pixels.
WORLDCOVER_BASE can point at a local folder of the same files.
"""
import math
import os

import numpy as np

from . import deadline

WORLDCOVER_BASE = os.environ.get(
    "WORLDCOVER_BASE", "https://esa-worldcover.s3.eu-central-1.amazonaws.com/v100/2020/map"
)
TREE_CLASS = 10
SUB = 3  # WorldCover pixels per Hansen pixel, per axis
TILE_DEG = 3


DISAGREE_REL = 0.5  # datasets disagree when they differ by more than 50 percent of the larger figure ...
DISAGREE_ABS_HA = 1.0  # ... and by more than 1 ha, so tiny plots are not flagged on rounding noise


class WorldCoverUnavailable(Exception):
    """A WorldCover tile exists but could not be read (network, timeout). The message is safe to show."""


def tile_name(lat: float, lon: float) -> str:
    """Tiles are 3x3 degrees named by the south-west corner, e.g. N06E006."""
    s = math.floor(lat / TILE_DEG) * TILE_DEG
    w = math.floor(lon / TILE_DEG) * TILE_DEG
    return f"{'N' if s >= 0 else 'S'}{abs(s):02d}{'E' if w >= 0 else 'W'}{abs(w):03d}"


def tile_bounds(name: str):
    s = int(name[1:3]) * (1 if name[0] == "N" else -1)
    w = int(name[4:7]) * (1 if name[3] == "E" else -1)
    return (w, s, w + TILE_DEG, s + TILE_DEG)


def tiles_for_bbox(minx, miny, maxx, maxy):
    eps = 1e-9
    lat0, lon0 = math.floor(miny / TILE_DEG), math.floor(minx / TILE_DEG)
    lat1 = max(lat0, math.ceil((maxy - eps) / TILE_DEG) - 1)
    lon1 = max(lon0, math.ceil((maxx - eps) / TILE_DEG) - 1)
    return sorted(
        tile_name(la * TILE_DEG, lo * TILE_DEG)
        for la in range(lat0, lat1 + 1)
        for lo in range(lon0, lon1 + 1)
    )


def tile_path(name: str) -> str:
    return f"{WORLDCOVER_BASE}/ESA_WorldCover_10m_2020_v100_{name}_Map.tif"


def read_classes(origin_x, origin_y, rows, cols):
    """Return a (rows*3, cols*3) uint8 class array on the Hansen window grid refined 3x.

    origin_x/origin_y are the window's upper-left corner; rows/cols are Hansen pixels.
    Pixels with no WorldCover tile (open ocean, a 404 or missing file) come back as 0 (no data).
    A tile that fails for any other reason raises WorldCoverUnavailable, so a network fault is never
    mistaken for "no trees".
    """
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.errors import RasterioIOError
    from rasterio.windows import from_bounds

    from .hansen import PIXEL_DEG

    sub = PIXEL_DEG / SUB
    out = np.zeros((rows * SUB, cols * SUB), dtype=np.uint8)
    maxx = origin_x + cols * PIXEL_DEG
    miny = origin_y - rows * PIXEL_DEG
    with rasterio.Env(
        GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR",
        CPL_VSIL_CURL_ALLOWED_EXTENSIONS=".tif",
        AWS_NO_SIGN_REQUEST="YES",
        **deadline.gdal_options(),
    ):
        for name in tiles_for_bbox(origin_x, miny, maxx, origin_y):
            tminx, tminy, tmaxx, tmaxy = tile_bounds(name)
            ix0, ix1 = max(origin_x, tminx), min(maxx, tmaxx)
            iy0, iy1 = max(miny, tminy), min(origin_y, tmaxy)
            if ix0 >= ix1 or iy0 >= iy1:
                continue
            c0 = int(round((ix0 - origin_x) / sub))
            c1 = int(round((ix1 - origin_x) / sub))
            r0 = int(round((origin_y - iy1) / sub))
            r1 = int(round((origin_y - iy0) / sub))
            try:
                with rasterio.open(tile_path(name)) as ds:
                    win = from_bounds(ix0, iy0, ix1, iy1, transform=ds.transform)
                    block = ds.read(
                        1, window=win, out_shape=(r1 - r0, c1 - c0), resampling=Resampling.nearest
                    )
            except RasterioIOError as e:
                msg = str(e)
                if "404" in msg or "No such file" in msg:
                    continue  # no tile here (open ocean)
                raise WorldCoverUnavailable(f"WorldCover tile {name} could not be read") from None
            out[r0:r1, c0:c1] = block
    return out


def summarize(loss, tc, wc, mask, row_ha, min_canopy, to_year):
    """Pure numpy comparison of Hansen and WorldCover 2020 inside the polygon.

    loss/tc/mask are on the 30 m Hansen grid, wc is the class array on the 10 m grid
    (shape = 3x each axis). row_ha is hectares per Hansen pixel per row.
    A Hansen pixel counts as WorldCover forest when at least 5 of its 9 sub-pixels are class 10.
    """
    h, w = loss.shape
    counts = (wc == TREE_CLASS).reshape(h, SUB, w, SUB).sum(axis=(1, 3))
    wc_forest = (counts >= (SUB * SUB + 1) // 2) & mask
    cell = row_ha[:, None] * np.ones((h, w))
    hansen_2020 = (tc >= min_canopy) & ~((loss >= 1) & (loss <= 20)) & mask
    after = (tc >= min_canopy) & (loss >= 21) & (loss <= to_year - 2000) & mask
    return {
        "worldcover_forest_ha_2020": float((cell * (counts / (SUB * SUB)) * mask).sum()),
        "hansen_forest_ha_2020": float((cell * hansen_2020).sum()),
        "both_forest_ha_2020": float((cell * (hansen_2020 & wc_forest)).sum()),
        "hansen_only_forest_ha_2020": float((cell * (hansen_2020 & ~wc_forest)).sum()),
        "worldcover_only_forest_ha_2020": float((cell * (~hansen_2020 & wc_forest)).sum()),
        "loss_ha_after_2020_in_worldcover_forest": float((cell * (after & wc_forest)).sum()),
        "loss_ha_after_2020_outside_worldcover_forest": float((cell * (after & ~wc_forest)).sum()),
    }


def disagreement(hansen_ha, worldcover_ha, min_canopy):
    """Compare Hansen forest and WorldCover tree cover at 2020. Returns (disagree, note).

    Rule: relative difference (against the larger figure) above DISAGREE_REL and absolute
    difference above DISAGREE_ABS_HA. The note is plain language and always says neither is ground truth.
    """
    diff = abs(hansen_ha - worldcover_ha)
    larger = max(hansen_ha, worldcover_ha)
    rel = diff / larger if larger > 0 else 0.0
    if not (rel > DISAGREE_REL and diff > DISAGREE_ABS_HA):
        return False, None
    higher, lower = ("WorldCover", "Hansen") if worldcover_ha > hansen_ha else ("Hansen", "WorldCover")
    return True, (
        f"The two datasets disagree about the forest at 2020: Hansen shows {hansen_ha:,.1f} ha at "
        f"{min_canopy} percent canopy or more, WorldCover shows {worldcover_ha:,.1f} ha of tree cover "
        f"({rel * 100:.0f} percent apart). {higher} sees more forest than {lower} here. "
        "They use different definitions, sensors and dates, and neither is ground truth. "
        "Treat the Hansen loss figure for this plot with caution and check it against imagery or a known plot."
    )
