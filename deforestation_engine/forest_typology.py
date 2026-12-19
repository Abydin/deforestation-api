"""Forest Typology (ForTy) v2 beta, annual series 2017 to 2025 (Nature Trace, Google DeepMind and WRI): forest type at 10 m, year by year.

BETA, early release. No accuracy statement has been published for the annual series. The 90.2 percent (six classes) and 94.8 percent
(natural forest versus other) overall accuracies in the paper are for the 2020 map (v1). Planted forest was the weakest class there (F1 58.2
percent). A change of class between two years is NOT validated change. The licence is UNVERIFIED at source (see DATA-LICENCES.md).
FOREST_TYPOLOGY_ENABLED=false switches the layer off for a deployment that must not use it.

Data layout (verified from the bucket listing and file headers, see scripts/build_forest_typology_index.py): public Google Cloud Storage bucket
nature-trace, anonymous range reads work. export_rasters/forest_typology/v2_beta/<year>/raster_<UTM zone><MGRS band>_20_<row>_<col>.tif, 135,542
Cloud Optimized GeoTIFFs per year, each zone and band cut into a 20 x 20 grid. The rasters are stored SOUTH-UP (positive y pixel size, row 0 at the
south edge, verified on 40 random tiles in both hemispheres and against Natural Forests: correlation 0.98 as read, -0.03 flipped), so windows are
computed through the inverse transform and rasterio's from_bounds is not used. All nine years hold exactly the same file names and the same grid,
so ONE tile index (deforestation_engine/forest_typology_index.json) serves every year. Each file is in its own UTM projection, 10 m, 7 uint8 bands, zstd, 512 pixel
blocks, overviews 2 to 64.

Bands (the TIFFs carry no band names; the order and names come from the Epoch source.coop STAC item, raster:bands of the data asset):
1 PrimaryForestMature, 2 NaturallyRegeneratingForest, 3 PlantedForest, 4 PlantationForest, 5 TreeCropsAndAgroforestry, 6 OtherLand,
7 PrimaryForestRegrowing. Values 0 to 250 are a probability times 250. Nodata is 255. Other land is stored (band 6): it is NOT 250 minus the rest.

How a 10 m pixel is classified (conservative, fixed, not a request option):
- Six classes: primary forest (band 1 plus band 7, mature and regrowing primary forest are one class), naturally regenerating forest, planted
  forest, plantation forest, tree crops and agroforestry, other land.
- The class is the one with the highest score, but only if that score is at least 0.5 (value 125) and no other class shares it. Otherwise the pixel is
  "uncertain". A pixel is "no data" when any band is above 250 (nodata 255), and a gap in the map is never read as "not natural".
- Natural forest means primary forest or naturally regenerating forest. Planted, plantation, tree crops and other land are the other side.

Only the windows a plot needs are read, over HTTP range requests, classified at 10 m, then resampled by nearest neighbour to the 1/12000 degree grid
(exactly 1/3 of a Hansen pixel), the same arrangement as natural_forest.py. Plots over FULL_RES_MAX_HANSEN_PX Hansen pixels are read from the overviews
(averaged probabilities, classified at about 30 m), which keeps totals close but makes class edges approximate (decimated_read).
"""
import json
import math
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from . import config, deadline
from .natural_forest import BANDS, _band_index, _zone, tile_epsg

BASE = os.environ.get("FOREST_TYPOLOGY_BASE", "https://storage.googleapis.com/nature-trace/export_rasters/forest_typology/v2_beta")
INDEX_PATH = Path(__file__).with_name("forest_typology_index.json")
GRID = 20
YEAR_MIN, YEAR_MAX = 2017, 2025
MAX_YEARS = YEAR_MAX - YEAR_MIN + 1
SCALE = 250
NODATA = 255
SUB = 3
PIXEL_DEG = 1.0 / 12000.0
FULL_RES_MAX_HANSEN_PX = 1_000_000
MAJORITY = ((SUB * SUB + 1) // 2) / (SUB * SUB) - 1e-4  # 5 of 9, with room for float32 rounding
MIN_CONFIDENCE = 0.5
MIN_CONFIDENCE_VALUE = 125  # 0.5 * SCALE
MAX_READ_THREADS = 4

BAND_NAMES = (
    "PrimaryForestMature", "NaturallyRegeneratingForest", "PlantedForest", "PlantationForest",
    "TreeCropsAndAgroforestry", "OtherLand", "PrimaryForestRegrowing",
)
CLASSES = ("primary_forest", "naturally_regenerating_forest", "planted_forest", "plantation_forest", "tree_crops_agroforestry", "other_land")
UNCERTAIN = UNCERTAIN_CODE = 6  # label and counting code: no class reached 0.5, or two classes tied
LABEL_NODATA = 255
NODATA_CODE = 7  # counting code for no data (label 255); codes 0..5 are the classes
AREA_KEYS = CLASSES + ("uncertain", "no_data")
NATURAL_CODES = (0, 1)
MANAGED_CODES = (2, 3, 4)  # planted forest, plantation forest, tree crops and agroforestry
SOURCE_CODES = (2, 3, 4, 5)  # what natural forest can turn into, or regrow from: the four non-natural classes

CITATION = (
    "Neumann, M., et al. (2026), Global forest typology at 10-meter resolution for forest and land-use monitoring, "
    "Scientific Data 13, 1434, doi:10.1038/s41597-026-08299-5"
)
LICENCE_STATUS = "UNVERIFIED at source"
LICENCE_NOTE = "Licence UNVERIFIED at source, see DATA-LICENCES.md."
DISABLED_REASON = (
    "the Forest Typology layer is switched off on this server (FOREST_TYPOLOGY_ENABLED is off) because its licence is unverified at source, "
    "see DATA-LICENCES.md"
)
KNOWN_ISSUES = (
    "BETA, early release. No accuracy statement has been published for the annual series. The 90.2 percent six-class and 94.8 percent natural-versus-other "
    "overall accuracies in the paper are for the 2020 map (v1) and are not shown to hold for any year of this series. Planted forest was the weakest class "
    "in that 2020 validation (F1 58.2 percent), and planted, plantation and naturally regenerating forest are hard to tell apart from satellite data alone. "
    "A change of class between two years is NOT validated change: it can be model noise, different input imagery or a real change."
)
NOT_LEGAL_PROOF = (
    "This is a model estimate, not legal proof, not a finding of legal or illegal deforestation and not an EUDR forest definition. A pixel not classed "
    "as natural forest is not shown to be a plantation, and a pixel classed as natural forest is not shown to be compliant."
)


class ForestTypologyUnavailable(Exception):
    """The Forest Typology map could not be read (network, timeout, bad file, missing index). The message is safe to show."""


def enabled():
    """On when the server may run it and the operator has not switched it off. In public mode it is off unless the operator opted in
    (config.forest_typology_allowed); either way FOREST_TYPOLOGY_ENABLED turns it off (read on every call, so it can be flipped at runtime)."""
    if not config.forest_typology_allowed():
        return False
    return os.environ.get("FOREST_TYPOLOGY_ENABLED", "true").strip().lower() not in ("0", "false", "no", "off", "")


def disabled_reason():
    return config.FOREST_TYPOLOGY_PUBLIC_REASON if not config.forest_typology_allowed() else DISABLED_REASON


def attribution(years):
    ys = ", ".join(str(y) for y in years)
    return (
        f"This dataset is produced by Google. {CITATION}. Forest Typology (ForTy) v2 beta (Nature Trace, Google DeepMind and WRI), "
        f"year{'s' if len(years) != 1 else ''} {ys}. {LICENCE_NOTE}"
    )


# ---- years ------------------------------------------------------------------------------------

def make_plan(from_year, to_year, extra_years=None):
    """Which typology years a request reads: the baseline year, the end year, and any extra years asked for with typology_years.

    from_year and to_year are clamped into 2017..2025 and the response says so. The default is exactly two years, so the read cost is two
    tile sets. Raises ValueError for an unusable typology_years list.
    """
    extra = [] if extra_years is None else list(extra_years)
    if len(extra) > MAX_YEARS:
        raise ValueError(f"typology_years can hold at most {MAX_YEARS} years")
    for y in extra:
        if isinstance(y, bool) or not isinstance(y, int) or not (YEAR_MIN <= y <= YEAR_MAX):
            raise ValueError(f"typology_years must be integers from {YEAR_MIN} to {YEAR_MAX}")
    if len(set(extra)) != len(extra):
        raise ValueError("typology_years must not repeat a year")
    y0, y1 = min(YEAR_MAX, max(YEAR_MIN, from_year)), min(YEAR_MAX, max(YEAR_MIN, to_year))
    return {
        "from_year_requested": from_year, "to_year_requested": to_year, "from_year_used": y0, "to_year_used": y1,
        "from_year_clamped": y0 != from_year, "to_year_clamped": y1 != to_year,
        "years": sorted({y0, y1, *extra}), "transition": y0 < y1,
    }


# ---- tile index and reads -------------------------------------------------------------------------

_INDEX = None


def load_index():
    """The tile index as {zone+band: {x, y, tiles(set of (row, col))}}. Raises ForestTypologyUnavailable when it cannot be loaded."""
    global _INDEX
    if _INDEX is None:
        try:
            raw = json.loads(Path(INDEX_PATH).read_text())["groups"]
            idx = {}
            for key, g in raw.items():
                mask = int(g["t"], 16)
                idx[key] = {"x": g["x"], "y": g["y"], "tiles": {(m // GRID, m % GRID) for m in range(GRID * GRID) if mask >> m & 1}}
        except (OSError, ValueError, KeyError, TypeError):
            raise ForestTypologyUnavailable("Forest Typology tile index could not be loaded") from None
        _INDEX = idx
    return _INDEX


def tile_name(zone, band, row, col):
    return f"raster_{zone}{band}_{GRID}_{row}_{col}.tif"


def tiles_for_bbox(minx, miny, maxx, maxy, index=None):
    """Tiles whose footprint touches the lon/lat box: [(name, epsg)] in a stable order (same rules as natural_forest.tiles_for_bbox)."""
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


def classify(bands, chunk=512):
    """Seven stored bands (7, h, w) uint8 to a label raster (h, w) uint8: 0..5 class, 6 uncertain, 255 no data. See the module docstring for the rule."""
    out = np.empty(bands.shape[1:], dtype=np.uint8)
    for r in range(0, bands.shape[1], chunk):
        b = bands[:, r:r + chunk].astype(np.int16)
        valid = (b <= SCALE).all(axis=0)
        scores = np.stack([b[0] + b[6], b[1], b[2], b[3], b[4], b[5]])  # mature and regrowing primary forest are one class
        top = scores.max(axis=0)
        label = scores.argmax(axis=0).astype(np.uint8)
        label[(top < MIN_CONFIDENCE_VALUE) | ((scores == top).sum(axis=0) > 1)] = UNCERTAIN
        label[~valid] = LABEL_NODATA
        out[r:r + chunk] = label
    return out


def _window(ds, x0, y0, x1, y1, pad):
    """The pixel window of a tile that covers the box x0..x1, y0..y1 (tile CRS) plus pad, or None when they do not overlap.

    Done through the inverse transform so it works for either row order: these tiles are stored south-up (positive y pixel size), which
    rasterio's own from_bounds refuses.
    """
    from rasterio.windows import Window

    inv = ~ds.transform
    pts = [inv * (x, y) for x in (x0 - pad, x1 + pad) for y in (y0 - pad, y1 + pad)]
    c0, c1 = math.floor(min(p[0] for p in pts)), math.ceil(max(p[0] for p in pts))
    r0, r1 = math.floor(min(p[1] for p in pts)), math.ceil(max(p[1] for p in pts))
    c0, r0, c1, r1 = max(c0, 0), max(r0, 0), min(c1, ds.width), min(r1, ds.height)
    if c1 - c0 < 1 or r1 - r0 < 1:
        return None
    return Window(c0, r0, c1 - c0, r1 - r0)


def _read_tile_into(ds, minx, miny, maxx, maxy, dst, dst_transform, decimated):
    """Classify the part of one tile that overlaps the lon/lat box and resample the labels onto dst (no data where the tile has nothing)."""
    from rasterio.enums import Resampling
    from rasterio.warp import reproject, transform_bounds

    if ds.count != len(BAND_NAMES):
        raise ForestTypologyUnavailable("Forest Typology tile has an unexpected band layout")
    x0, y0, x1, y1 = transform_bounds("EPSG:4326", ds.crs, minx, miny, maxx, maxy, densify_pts=21)
    win = _window(ds, x0, y0, x1, y1, 2 * abs(ds.transform.a))
    if win is None:
        return False
    src_transform = ds.window_transform(win)
    if decimated:
        shape = (max(1, -(-int(win.height) // SUB)), max(1, -(-int(win.width) // SUB)))
        data = ds.read(window=win, out_shape=(len(BAND_NAMES),) + shape, resampling=Resampling.average)
        src_transform = src_transform * src_transform.scale(win.width / shape[1], win.height / shape[0])
    else:
        data = ds.read(window=win)
    reproject(
        source=classify(data), destination=dst, src_transform=src_transform, src_crs=ds.crs, src_nodata=LABEL_NODATA,
        dst_transform=dst_transform, dst_crs="EPSG:4326", dst_nodata=LABEL_NODATA, resampling=Resampling.nearest, init_dest_nodata=True,
    )
    return True


def read_labels(year, origin_x, origin_y, rows, cols):
    """Return (labels, decimated) for one year on a Hansen-grid window.

    labels is uint8: (rows*3, cols*3) normally, or (rows, cols) when the plot is large and read from overviews. Codes: 0..5 the six classes,
    6 uncertain, 255 no data (also where there is no tile). origin_x/origin_y are the window's upper-left corner, rows/cols are Hansen pixels.
    Any read failure raises ForestTypologyUnavailable, so a network fault is never mistaken for "not forest".
    """
    import rasterio
    from rasterio.errors import RasterioError
    from rasterio.transform import from_origin

    decimated = rows * cols > FULL_RES_MAX_HANSEN_PX
    shape, step = ((rows, cols), PIXEL_DEG * SUB) if decimated else ((rows * SUB, cols * SUB), PIXEL_DEG)
    out = np.full(shape, LABEL_NODATA, dtype=np.uint8)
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
                tmp = np.full(shape, LABEL_NODATA, dtype=np.uint8)
                with rasterio.open(f"{BASE}/{year}/{name}") as ds:
                    if not _read_tile_into(ds, minx, miny, maxx, maxy, tmp, dst_transform, decimated):
                        continue
                take = (out == LABEL_NODATA) & (tmp != LABEL_NODATA)  # first tile with data wins where tiles overlap
                out[take] = tmp[take]
    except RasterioError:
        raise ForestTypologyUnavailable("Forest Typology map could not be read") from None
    return out, decimated


def read_years(years, origin_x, origin_y, rows, cols):
    """{year: labels} and the decimated flag for every year. Years are read in parallel threads (each its own dataset handles)."""
    def one(y):
        return y, read_labels(y, origin_x, origin_y, rows, cols)

    if len(years) == 1:
        results = [one(years[0])]
    else:
        with ThreadPoolExecutor(min(len(years), MAX_READ_THREADS)) as pool:
            results = list(pool.map(one, years))
    return {y: lab for y, (lab, _) in results}, results[0][1][1]


# ---- maths ------------------------------------------------------------------------------------

def _codes(labels):
    """Counting codes: label 255 (no data) becomes 7 so every code is 0..7."""
    return np.where(labels == LABEL_NODATA, NODATA_CODE, labels)


def _upsample(a, k):
    return a if k == 1 else np.repeat(np.repeat(a, k, axis=0), k, axis=1)


def _ha(sel, row_ha_sub):
    """Hectares of a boolean selection: per row pixel counts times the area of one (sub-)pixel in that row."""
    return float(sel.sum(axis=1) @ row_ha_sub)


def _block_fraction(sel, rows, cols, k):
    return sel.astype(np.float32) if k == 1 else sel.reshape(rows, k, cols, k).mean(axis=(1, 3)).astype(np.float32)


def class_areas(codes, inside, row_ha_sub):
    """Hectares per class, uncertain and no data inside the polygon. They add up to the polygon area."""
    return {key: _ha((codes == c) & inside, row_ha_sub) for c, key in enumerate(AREA_KEYS)}


def transition(c0, c1, inside, row_ha_sub):
    """Natural forest (primary or naturally regenerating) at the first year versus the second, and the way back. Pure pixel counting."""
    nat0, nat1 = np.isin(c0, NATURAL_CODES) & inside, np.isin(c1, NATURAL_CODES) & inside
    to = {AREA_KEYS[c]: _ha(nat0 & (c1 == c), row_ha_sub) for c in (*SOURCE_CODES, UNCERTAIN_CODE, NODATA_CODE)}
    back = {AREA_KEYS[c]: _ha((c0 == c) & nat1, row_ha_sub) for c in SOURCE_CODES}
    return {
        "natural_forest_ha_at_from_year": _ha(nat0, row_ha_sub),
        "natural_forest_ha_at_to_year": _ha(nat1, row_ha_sub),
        "natural_forest_stayed_ha": _ha(nat0 & nat1, row_ha_sub),
        "natural_forest_to_ha": to,
        "natural_forest_to_planted_plantation_or_tree_crops_ha": sum(to[AREA_KEYS[c]] for c in MANAGED_CODES),
        "regrowth_to_natural_forest_from_ha": back,
        "regrowth_to_natural_forest_ha": sum(back.values()),
    }


def hansen_overlap(loss, tc, codes, k, mask, row_ha, min_canopy, year, to_year):
    """Typology natural forest at `year` against Hansen forest at `year` and Hansen loss after it (the natural_forest.py idea, any year).

    A Hansen pixel is natural forest when at least 5 of its 9 sub-pixels are; it is a gap when at least 5 of 9 have no data. Natural forest area is
    the exact fraction of sub-pixels. Loss is counted after `year` up to `to_year` on pixels with canopy of min_canopy or more in 2000.
    """
    rows, cols = loss.shape
    nat = _block_fraction(np.isin(codes, NATURAL_CODES), rows, cols, k)
    gap = _block_fraction(codes == NODATA_CODE, rows, cols, k)
    is_nat = (nat >= MAJORITY) & mask
    is_gap = (gap >= MAJORITY) & ~is_nat & mask
    cell = row_ha[:, None] * np.ones(loss.shape)
    hansen_forest = (tc >= min_canopy) & ~((loss >= 1) & (loss <= year - 2000)) & mask
    after = (tc >= min_canopy) & (loss > year - 2000) & (loss <= to_year - 2000) & mask
    return {
        "natural_forest_ha": float((cell * nat * mask).sum()),
        "hansen_forest_ha": float((cell * hansen_forest).sum()),
        "both_forest_ha": float((cell * (hansen_forest & is_nat)).sum()),
        "hansen_forest_not_natural_ha": float((cell * (hansen_forest & ~is_nat & ~is_gap)).sum()),
        "hansen_forest_no_data_ha": float((cell * (hansen_forest & is_gap)).sum()),
        "natural_only_forest_ha": float((cell * (~hansen_forest & is_nat)).sum()),
        "loss_ha_after_year_on_natural_forest": float((cell * (after & is_nat)).sum()),
        "loss_ha_after_year_outside_natural_forest": float((cell * (after & ~is_nat)).sum()),
    }


def summarize(loss, tc, labels_by_year, mask, row_ha, min_canopy, to_year, plan):
    """Everything for one Hansen tile, from label rasters. loss/tc/mask are on the Hansen grid, row_ha is hectares per Hansen pixel per row.

    labels_by_year holds the label raster of every year in plan["years"]. All leaves of the result are numbers, so results of several Hansen tiles
    add up (hansen.combine).
    """
    rows, cols = loss.shape
    k = next(iter(labels_by_year.values())).shape[0] // rows
    inside = _upsample(mask, k)
    row_ha_sub = np.repeat(row_ha, k) / (k * k)
    codes = {y: _codes(lab) for y, lab in labels_by_year.items()}
    y0, y1 = plan["from_year_used"], plan["to_year_used"]
    out = {"area_ha_by_year": {str(y): class_areas(c, inside, row_ha_sub) for y, c in sorted(codes.items())}}
    if plan["transition"]:
        out["transition"] = transition(codes[y0], codes[y1], inside, row_ha_sub)
    out["hansen_overlap"] = hansen_overlap(loss, tc, codes[y0], k, mask, row_ha, min_canopy, y0, to_year)
    return out, k == 1


def analyse(plan, loss, tc, mask, row_ha, min_canopy, to_year, origin_x, origin_y):
    """Read the plan's years for one Hansen tile window and summarize. Returns (result, decimated); result carries timings_s."""
    t0 = time.perf_counter()
    labels, decimated = read_years(plan["years"], origin_x, origin_y, loss.shape[0], loss.shape[1])
    t1 = time.perf_counter()
    result, _ = summarize(loss, tc, labels, mask, row_ha, min_canopy, to_year, plan)
    result["timings_s"] = {"read": t1 - t0, "summarize": time.perf_counter() - t1}
    return result, decimated


def round_result(obj, digits=3):
    """Round every number in a nested result (what the response carries)."""
    if isinstance(obj, dict):
        return {k: round_result(v, digits) for k, v in obj.items()}
    return round(obj, digits) if isinstance(obj, float) else obj


def block_note():
    """The note carried inside every forest_typology block."""
    return {
        "dataset": (
            "Forest Typology (ForTy) v2 beta, annual series 2017 to 2025, 10 m, Nature Trace (Google DeepMind and WRI). Seven stored probability bands, "
            "grouped here into six classes: primary forest, naturally regenerating forest, planted forest, plantation forest, tree crops and agroforestry, other land."
        ),
        "classification": (
            f"A 10 m pixel gets the class with the highest score if that score is at least {MIN_CONFIDENCE} (value {MIN_CONFIDENCE_VALUE} of {SCALE}) and no other class "
            "shares it; otherwise it is uncertain. Mature and regrowing primary forest bands are summed into one primary forest class. A pixel with any band at no data "
            "(255) is no data, never 'not forest'. Natural forest means primary forest or naturally regenerating forest. The rule is fixed and not a request option."
        ),
        "transition": (
            "Natural forest replaced by plantation or farm is NOT a stored layer. It is derived by comparing the class of each 10 m pixel in the baseline year and the end year: "
            "hectares that were natural forest in the first year and are planted forest, plantation forest, tree crops and agroforestry or other land in the second, and the "
            "reverse as regrowth. Other land is shown separately because it can also be clearing, fire, water or built land."
        ),
        "hansen_overlap": (
            "Hansen forest at the baseline year (canopy of min_canopy or more in 2000, not lost by then) against typology natural forest at that same year, and Hansen loss "
            "after the baseline year up to to_year split by whether the pixel was natural forest. A Hansen 30 m pixel counts as natural forest at 5 of 9 sub-pixels."
        ),
        "resolution": (
            "Class areas count 10 m pixels inside the polygon. Pixels with no data and uncertain pixels are reported separately. Large plots are read from overviews "
            "(see decimated_read), so class edges and the transition split are approximate there."
        ),
        "known_issues": KNOWN_ISSUES,
        "not_legal_proof": NOT_LEGAL_PROOF,
    }
