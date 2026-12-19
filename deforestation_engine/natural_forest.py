"""Natural Forests of the World 2020 v1.0 (Google DeepMind and WRI): natural forest versus plantation and tree crops, 10 m.

A model-based probability map for 2020, not a legal finding. Each pixel is a probability from 0 to 250 (divide by 250) that
the pixel is natural forest. The authors report that a threshold of 0.52 gave the highest overall accuracy (92 percent) in
their global validation; this module applies exactly that threshold and reports it. Nodata is 255.

LICENCE STATUS IS UNRESOLVED. Sources disagree (see DATA-LICENCES.md). NATURAL_FOREST_ENABLED=false switches the layer off
for a deployment that must not use it before the authors have clarified the terms. The default is on, for local use.

Data layout (verified from the bucket listing and file headers, see scripts/build_natural_forest_index.py): public Google
Cloud Storage bucket forest_typology, anonymous reads work and it is not Requester Pays. 37,166 Cloud Optimized GeoTIFFs named
raster_<UTM zone><MGRS latitude band>_10_<row>_<col>.tif, each zone and band cut into a 10 x 10 grid. Each file is in its own
UTM projection (EPSG:326xx north, 327xx south), 10 m pixels, uint8, zstd, 512 pixel blocks, overviews 2 to 32. The grid lines are
rounded to the block size, so tile sizes differ; deforestation_engine/natural_forest_index.json records every tile's edges. Nothing is downloaded:
only the window a plot needs is read over HTTP range requests, then resampled to the 1/12000 degree grid (exactly 1/3 of a Hansen
pixel) so each Hansen pixel holds a 3x3 block, the same arrangement as worldcover.py and jrc.py.

A Hansen pixel counts as natural forest when at least 5 of its 9 sub-pixels are at or above the threshold. Natural forest area is
the exact fraction of such sub-pixels. Sub-pixels with no data (nodata, or no tile) are counted separately and never as "not
natural", so a gap in the map is not read as a plantation. Plots over FULL_RES_MAX_HANSEN_PX Hansen pixels are read from the
overviews and averaged, which keeps totals close but makes the on/off split approximate (decimated_read).
"""
import json
import math
import os
from pathlib import Path

import numpy as np

from . import config, deadline

BASE = os.environ.get("NATURAL_FOREST_BASE", "https://storage.googleapis.com/forest_typology/natural_forest_2020_v1_0")
INDEX_PATH = Path(__file__).with_name("natural_forest_index.json")
THRESHOLD = 0.52
SCALE = 250
THRESHOLD_VALUE = int(round(THRESHOLD * SCALE))  # 130: a pixel is natural forest at this value or above
NODATA = 255
SUB = 3  # sub-pixels per Hansen pixel, per axis
PIXEL_DEG = 1.0 / 12000.0
FULL_RES_MAX_HANSEN_PX = 1_000_000
MAJORITY = ((SUB * SUB + 1) // 2) / (SUB * SUB) - 1e-4  # 5 of 9, with room for float32 rounding
BANDS = "CDEFGHJKLMNPQRSTUVWX"  # MGRS latitude bands, 8 degrees each from 80S

ATTRIBUTION = (
    "This dataset is produced by Google. Neumann, M., et al. (2025), Natural forests of the world, a 2020 baseline for "
    "deforestation and degradation monitoring, Scientific Data 12, 1715, doi:10.1038/s41597-025-06097-z "
    "(Google DeepMind and World Resources Institute). Licence terms unresolved, see DATA-LICENCES.md."
)
LICENCE_STATUS = "unresolved"
LICENCE_NOTE = "Licence terms unresolved, see DATA-LICENCES.md."
DISABLED_REASON = (
    "the Natural Forests of the World layer is switched off on this server (NATURAL_FOREST_ENABLED is off) because its licence "
    "terms are unresolved, see DATA-LICENCES.md"
)
KNOWN_ISSUES = (
    "The authors' own limits: shaded tree crops such as West African cocoa agroforestry and smallholder agricultural mosaics can be hard "
    "to tell from natural forest, mostly in Southeast Asia and Latin America; planted forests and orchards can be hard to separate from "
    "naturally regenerating forest; sparse trees and trees close to settlements are often not predicted as natural forest. Overall "
    "accuracy was 92 percent at the 0.52 threshold in their global validation, best in the Americas and Asia and lower in Europe, "
    "Africa and Oceania. That threshold favours few false natural-forest calls over catching all natural forest."
)
NOT_LEGAL_PROOF = (
    "This is a model-based probability map for the year 2020, not legal proof and not an EUDR forest definition. Accuracy varies by "
    "region. A pixel below the threshold is not shown to be a plantation, and a pixel above it is not shown to be compliant."
)


class NaturalForestUnavailable(Exception):
    """The Natural Forests map could not be read (network, timeout, bad file, missing index). The message is safe to show."""


def enabled():
    """On when the server may run it and the operator has not switched it off. In public mode it is off unless the operator opted in
    (config.natural_forest_allowed); either way NATURAL_FOREST_ENABLED turns it off (read on every call, so it can be flipped at runtime)."""
    if not config.natural_forest_allowed():
        return False
    return os.environ.get("NATURAL_FOREST_ENABLED", "true").strip().lower() not in ("0", "false", "no", "off", "")


def disabled_reason():
    return config.NATURAL_FOREST_PUBLIC_REASON if not config.natural_forest_allowed() else DISABLED_REASON


_INDEX = None


def load_index():
    """The tile index as {zone+band: {x, y, tiles(set of (row, col))}}. Raises NaturalForestUnavailable when it cannot be loaded."""
    global _INDEX
    if _INDEX is None:
        try:
            raw = json.loads(Path(INDEX_PATH).read_text())["groups"]
            idx = {}
            for key, g in raw.items():
                mask = int(g["t"], 16)
                idx[key] = {"x": g["x"], "y": g["y"], "tiles": {(m // 10, m % 10) for m in range(100) if mask >> m & 1}}
        except (OSError, ValueError, KeyError, TypeError):
            raise NaturalForestUnavailable("Natural Forests tile index could not be loaded") from None
        _INDEX = idx
    return _INDEX


def tile_name(zone, band, row, col):
    return f"raster_{zone}{band}_10_{row}_{col}.tif"


def tile_epsg(zone, band):
    return (32600 if band >= "N" else 32700) + zone


def _zone(lon):
    return min(60, max(1, int((lon + 180.0) // 6) + 1))


def _band_index(lat):
    return min(len(BANDS) - 1, max(0, int((lat + 80.0) // 8)))


def tiles_for_bbox(minx, miny, maxx, maxy, index=None):
    """Tiles whose footprint touches the lon/lat box: [(name, epsg)] in a stable order.

    Zones one either side and bands one either side are tried too, because tiles can run past their zone and band edges and
    neighbouring tiles overlap; the footprint test in the tile's own UTM projection decides.
    """
    from rasterio.warp import transform_bounds

    index = load_index() if index is None else index
    found = []
    for zone in range(max(1, _zone(minx) - 1), min(60, _zone(maxx) + 1) + 1):
        for bi in range(max(0, _band_index(miny) - 1), min(len(BANDS) - 1, _band_index(maxy) + 1) + 1):
            band = BANDS[bi]
            g = index.get(f"{zone}{band}")
            if not g:
                continue
            epsg = tile_epsg(zone, band)
            x0, y0, x1, y1 = transform_bounds("EPSG:4326", f"EPSG:{epsg}", minx, miny, maxx, maxy, densify_pts=21)
            cols = [j for j, e in enumerate(g["x"]) if e and e[0] < x1 and e[1] > x0]
            rows = [i for i, e in enumerate(g["y"]) if e and e[1] < y1 and e[0] > y0]
            for i in rows:
                for j in cols:
                    if (i, j) in g["tiles"]:
                        found.append((tile_name(zone, band, i, j), epsg))
    return sorted(found)


def _hansen_scale_factor(lat):
    """How many 10 m pixels fit across a Hansen pixel at this latitude, rounded down, at least 1 (used for overview reads)."""
    return max(1, int(27.83 * math.cos(math.radians(lat)) / 10.0))


def _read_tile_into(ds, minx, miny, maxx, maxy, dst, dst_transform, decimated):
    """Resample the part of one tile that overlaps the lon/lat box onto dst (nodata where the tile has nothing). dst is uint8 or float32."""
    from rasterio.enums import Resampling
    from rasterio.warp import reproject, transform_bounds
    from rasterio.windows import Window, from_bounds

    x0, y0, x1, y1 = transform_bounds("EPSG:4326", ds.crs, minx, miny, maxx, maxy, densify_pts=21)
    pad = 2 * abs(ds.transform.a)
    win = from_bounds(x0 - pad, y0 - pad, x1 + pad, y1 + pad, transform=ds.transform)
    win = win.round_offsets(op="floor").round_lengths(op="ceil")
    try:
        win = win.intersection(Window(0, 0, ds.width, ds.height))
    except Exception:  # noqa: BLE001  (rasterio raises WindowError when there is no overlap)
        return False
    if win.width < 1 or win.height < 1:
        return False
    src_transform = ds.window_transform(win)
    if decimated:
        f = _hansen_scale_factor((miny + maxy) / 2.0)
        shape = (max(1, -(-int(win.height) // f)), max(1, -(-int(win.width) // f)))
        data = ds.read(1, window=win, out_shape=shape, resampling=Resampling.average)
        src_transform = src_transform * src_transform.scale(win.width / shape[1], win.height / shape[0])
        method = Resampling.average
    else:
        data = ds.read(1, window=win)
        method = Resampling.nearest
    reproject(
        source=data, destination=dst, src_transform=src_transform, src_crs=ds.crs, src_nodata=NODATA,
        dst_transform=dst_transform, dst_crs="EPSG:4326", dst_nodata=NODATA, resampling=method, init_dest_nodata=True,
    )
    return True


def _block_mean(a, rows, cols):
    """Fraction of True in each 3x3 block of a (rows*3, cols*3) boolean array, as float32 (rows, cols)."""
    return a.reshape(rows, SUB, cols, SUB).mean(axis=(1, 3)).astype(np.float32)


def read_natural_fraction(origin_x, origin_y, rows, cols):
    """Return (natural, no_data, decimated) for a Hansen-grid window.

    natural and no_data are float32 (rows, cols) arrays: the fraction (0 to 1) of the 3x3 sub-pixels that are natural forest
    (probability at or above the threshold) and the fraction with no data. Parts of the window with no tile are no data.
    origin_x/origin_y are the window's upper-left corner, rows/cols are Hansen pixels. Any read failure raises
    NaturalForestUnavailable, so a network fault is never mistaken for "no natural forest".
    """
    import rasterio
    from rasterio.errors import RasterioError
    from rasterio.transform import from_origin

    decimated = rows * cols > FULL_RES_MAX_HANSEN_PX
    if decimated:
        shape, step = (rows, cols), PIXEL_DEG * SUB
        out = np.full(shape, float(NODATA), dtype=np.float32)
    else:
        shape, step = (rows * SUB, cols * SUB), PIXEL_DEG
        out = np.full(shape, NODATA, dtype=np.uint8)
    maxx, miny = origin_x + cols * PIXEL_DEG * SUB, origin_y - rows * PIXEL_DEG * SUB
    minx, maxy = origin_x, origin_y
    dst_transform = from_origin(origin_x, origin_y, step, step)
    try:
        tiles = tiles_for_bbox(minx, miny, maxx, maxy)
        with rasterio.Env(
            GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR",
            CPL_VSIL_CURL_ALLOWED_EXTENSIONS=".tif",
            **deadline.gdal_options(),
            GDAL_HTTP_MERGE_CONSECUTIVE_RANGES="YES",
            CPL_VSIL_CURL_CACHE_SIZE="67108864",
        ):
            for name, _epsg in tiles:
                tmp = np.full(shape, float(NODATA) if decimated else NODATA, dtype=out.dtype)
                with rasterio.open(f"{BASE}/{name}") as ds:
                    if not _read_tile_into(ds, minx, miny, maxx, maxy, tmp, dst_transform, decimated):
                        continue
                take = (out > SCALE) & (tmp <= SCALE)  # first tile with data wins where tiles overlap
                out[take] = tmp[take]
    except RasterioError:
        raise NaturalForestUnavailable("Natural Forests of the World map could not be read") from None
    valid = out <= SCALE
    if decimated:
        natural = (valid & (out >= THRESHOLD_VALUE)).astype(np.float32)
        return natural, (~valid).astype(np.float32), True
    is_nat = valid & (out >= THRESHOLD_VALUE)
    return _block_mean(is_nat, rows, cols), _block_mean(~valid, rows, cols), False


def summarize(loss, tc, natural, no_data, mask, row_ha, min_canopy, to_year):
    """Pure numpy comparison of Hansen and the Natural Forests map inside the polygon.

    loss/tc/mask are on the 30 m Hansen grid, natural and no_data are the per pixel fractions of natural-forest and no-data
    sub-pixels (same shape). row_ha is hectares per Hansen pixel per row. A pixel is natural forest at 5 of 9 sub-pixels or more;
    otherwise it is no data when 5 of 9 or more have no data; otherwise it is mapped and not natural forest.
    """
    is_nat = (natural >= MAJORITY) & mask
    is_gap = (no_data >= MAJORITY) & ~is_nat & mask
    cell = row_ha[:, None] * np.ones(loss.shape)
    hansen_2020 = (tc >= min_canopy) & ~((loss >= 1) & (loss <= 20)) & mask
    after = (tc >= min_canopy) & (loss >= 21) & (loss <= to_year - 2000) & mask
    return {
        "natural_forest_ha_2020": float((cell * natural * mask).sum()),
        "hansen_forest_ha_2020": float((cell * hansen_2020).sum()),
        "both_forest_ha_2020": float((cell * (hansen_2020 & is_nat)).sum()),
        "hansen_forest_not_natural_ha_2020": float((cell * (hansen_2020 & ~is_nat & ~is_gap)).sum()),
        "hansen_forest_no_data_ha_2020": float((cell * (hansen_2020 & is_gap)).sum()),
        "natural_only_forest_ha_2020": float((cell * (~hansen_2020 & is_nat)).sum()),
        "no_data_ha": float((cell * no_data * mask).sum()),
        "loss_ha_after_2020_on_natural_forest": float((cell * (after & is_nat)).sum()),
        "loss_ha_after_2020_outside_natural_forest": float((cell * (after & ~is_nat)).sum()),
    }


def block_note():
    """The note carried inside every natural_forest_2020 block."""
    return {
        "dataset": (
            "Natural Forests of the World 2020 v1.0, Google DeepMind and WRI, 10 m. A model-based probability map that separates natural forest "
            "from plantations, tree crops and other land cover, for the year 2020 only."
        ),
        "attribution": ATTRIBUTION,
        "licence_status": LICENCE_STATUS,
        "threshold": (
            f"Natural forest means a probability of at least {THRESHOLD} (pixel value {THRESHOLD_VALUE} of {SCALE}), the threshold the authors "
            "report as most accurate overall (92 percent in their global validation). It is fixed here and not a request option."
        ),
        "resolution": (
            "A Hansen 30 m pixel counts as natural forest when at least 5 of its 9 sub-pixels are at or above the threshold; area is the exact fraction "
            "of such sub-pixels. Pixels with no data are reported separately and never counted as not natural. Large plots are read from overviews with "
            "area averaging (see decimated_read), so the split is approximate there."
        ),
        "hansen_forest_not_natural": (
            "Hansen forest at 2020 that this map does not call natural forest. It may be a plantation, a tree crop, agroforestry or another land use, "
            "or a miss by the model. It is a prompt to look at the plot, not a finding."
        ),
        "loss_after_2020": "Hansen loss after 2020 (canopy >= min_canopy in 2000), split by whether the pixel is natural forest on this map.",
        "known_issues": KNOWN_ISSUES,
        "not_legal_proof": NOT_LEGAL_PROOF,
    }
