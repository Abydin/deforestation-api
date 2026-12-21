"""EU JRC Global Forest Cover 2020 (GFC2020 v4) baseline: forest = value 1, about 9.3 m.

This is the reference map the EU Deforestation Regulation names for the 31 December 2020 cut-off, so it is shown
next to Hansen. Optional and clearly labelled. The data is ONE global Cloud Optimized GeoTIFF (about 38 GB) that is
never downloaded: only the window a plot needs is read over HTTP range requests. JRC_GFC2020_URL can point at a local
file with the same grid.

Grid (verified from the file header): EPSG:4326, one uint8 band (1 = forest, 0 = not), 1/12000 degree pixels,
upper-left corner at 180W / 80N, extent 80N to 60S, 1024 pixel internal tiles, overviews 2 to 8197.
1/12000 degree is exactly 1/3 of the Hansen pixel (0.00025), the same grid ESA WorldCover uses, so each Hansen
pixel holds a 3x3 block of JRC pixels and the blocks line up exactly.

Reconciling 9 m with 30 m (same rule as worldcover.py): a Hansen pixel counts as JRC forest when at least 5 of its 9 JRC
pixels are forest. Forest area is the exact fraction of JRC forest pixels times the Hansen pixel area. Small windows are
read at full resolution and counted exactly. Larger windows (more than FULL_RES_MAX_HANSEN_PX Hansen pixels, about 0.25
degrees square) are read with GDAL area averaging down to the Hansen grid, which uses the file's overviews; totals stay
close but individual pixel fractions are approximate, and the response says so (decimated_read).
"""
import os

import numpy as np

from . import deadline
from .worldcover import DISAGREE_ABS_HA, DISAGREE_REL  # one disagreement rule for both baselines

JRC_URL = os.environ.get(
    "JRC_GFC2020_URL",
    "https://jeodpp.jrc.ec.europa.eu/ftp/jrc-opendata/FOREST/GFC2020/LATEST/single-cog/JRC_GFC2020_V4_COG.tif",
)
FOREST_VALUE = 1
SUB = 3  # JRC pixels per Hansen pixel, per axis
PIXEL_DEG = 1.0 / 12000.0
ORIGIN_X, ORIGIN_Y = -180.0, 80.0
FULL_RES_MAX_HANSEN_PX = 1_000_000
MAJORITY = ((SUB * SUB + 1) // 2) / (SUB * SUB) - 1e-4  # 5 of 9, with room for float32 rounding

LICENCE = "CC BY 4.0 per JRC copyright.txt, not independently verified"  # says where the claim comes from, see DATA-LICENCES.md
ATTRIBUTION = (
    "Bourgoin et al. (2026), Global map of forest cover 2020, version 4, European Commission JRC, "
    f"doi:10.2905/JRC.3KATEH8, {LICENCE}"
)
KNOWN_ISSUES = (
    "JRC's own known issues: forest is overestimated in smallholder oil palm (Indonesia, Malaysia, West Africa), cocoa "
    "agroforestry (Ivory Coast, Ghana, Cameroon) and coffee (Vietnam, Brazil); plantations and orchards can be confused with "
    "forest; recently burned or clear-cut forest may be missed; the map is weaker in tropical dry forest and on steep slopes."
)
NOT_LEGAL_PROOF = (
    "The JRC map is a reference for risk assessment, not legal proof. Absence of forest on it does not mean a plot is compliant, "
    "and presence of forest on it does not mean the plot is non-compliant."
)


class JrcUnavailable(Exception):
    """The JRC map could not be read (network, timeout, bad file). The message is safe to show."""


def _unavailable_reason(err):
    """A safe, specific reason for a failed read: the cause class only, never the URL, path or raw GDAL text.

    The JRC host is a slow single file server, and opening the 38 GB file can take longer than GDAL's per-request timeout
    for any plot, however small. That is an upstream condition, so say so instead of a bare "could not be read".
    """
    text = str(err).lower()
    if "timed out" in text or "timeout" in text:
        return "EU JRC GFC2020 map could not be read: the JRC data server was too slow to answer, retry later"
    if "http response code: 5" in text or "http error 5" in text:
        return "EU JRC GFC2020 map could not be read: the JRC data server returned a server error, retry later"
    return "EU JRC GFC2020 map could not be read"


def read_forest_fraction(origin_x, origin_y, rows, cols):
    """Return a float32 (rows, cols) array on the Hansen window grid: the fraction (0 to 1) of JRC pixels that are forest.

    origin_x/origin_y are the window's upper-left corner, rows/cols are Hansen pixels. Parts of the window outside
    the file's extent count as no forest. Returns (fraction, decimated) where decimated is True when the window was too
    large for an exact full-resolution read. Any read failure raises JrcUnavailable, so a network fault is never
    mistaken for "no forest".
    """
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.errors import RasterioError
    from rasterio.windows import Window

    out = np.zeros((rows, cols), dtype=np.float32)
    decimated = rows * cols > FULL_RES_MAX_HANSEN_PX
    try:
        with rasterio.Env(
            GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR",
            CPL_VSIL_CURL_ALLOWED_EXTENSIONS=".tif",
            **deadline.gdal_options(),
            GDAL_HTTP_MERGE_CONSECUTIVE_RANGES="YES",
            CPL_VSIL_CURL_CACHE_SIZE="67108864",
        ):
            with rasterio.open(JRC_URL) as ds:
                # whole JRC pixels, so the window sits exactly on the Hansen grid (3 JRC pixels per Hansen pixel)
                c0 = int(round((origin_x - ORIGIN_X) / PIXEL_DEG))
                r0 = int(round((ORIGIN_Y - origin_y) / PIXEL_DEG))
                full_c1, full_r1 = c0 + cols * SUB, r0 + rows * SUB
                c0i, r0i = max(c0, 0), max(r0, 0)
                c1i, r1i = min(full_c1, ds.width), min(full_r1, ds.height)
                if c0i >= c1i or r0i >= r1i:
                    return out, decimated  # entirely outside the map (north of 80N, south of 60S)
                # output cells (Hansen pixels) covered by the part inside the file
                oc0, orow0 = (c0i - c0) // SUB, (r0i - r0) // SUB
                oc1, orow1 = -(-(c1i - c0) // SUB), -(-(r1i - r0) // SUB)
                win = Window(c0i, r0i, c1i - c0i, r1i - r0i)
                if decimated:
                    block = ds.read(
                        1, window=win, out_shape=(orow1 - orow0, oc1 - oc0),
                        resampling=Resampling.average, out_dtype="float32",
                    )
                    out[orow0:orow1, oc0:oc1] = np.clip(block, 0.0, 1.0)
                else:
                    raw = ds.read(1, window=win)
                    pad = np.zeros(((orow1 - orow0) * SUB, (oc1 - oc0) * SUB), dtype=bool)
                    pad[: raw.shape[0], : raw.shape[1]] = raw == FOREST_VALUE
                    out[orow0:orow1, oc0:oc1] = pad.reshape(orow1 - orow0, SUB, oc1 - oc0, SUB).mean(axis=(1, 3))
    except RasterioError as e:
        raise JrcUnavailable(_unavailable_reason(e)) from None
    return out, decimated


def summarize(loss, tc, frac, mask, row_ha, min_canopy, to_year):
    """Pure numpy comparison of Hansen and JRC GFC2020 inside the polygon.

    loss/tc/mask are on the 30 m Hansen grid, frac is the JRC forest fraction per Hansen pixel (same shape).
    row_ha is hectares per Hansen pixel per row. A Hansen pixel counts as JRC forest when frac is at least 5/9.
    """
    jrc_forest = (frac >= MAJORITY) & mask
    cell = row_ha[:, None] * np.ones(loss.shape)
    hansen_2020 = (tc >= min_canopy) & ~((loss >= 1) & (loss <= 20)) & mask
    after = (tc >= min_canopy) & (loss >= 21) & (loss <= to_year - 2000) & mask
    return {
        "jrc_forest_ha_2020": float((cell * frac * mask).sum()),
        "hansen_forest_ha_2020": float((cell * hansen_2020).sum()),
        "both_forest_ha_2020": float((cell * (hansen_2020 & jrc_forest)).sum()),
        "hansen_only_forest_ha_2020": float((cell * (hansen_2020 & ~jrc_forest)).sum()),
        "jrc_only_forest_ha_2020": float((cell * (~hansen_2020 & jrc_forest)).sum()),
        "loss_ha_after_2020_on_jrc_forest": float((cell * (after & jrc_forest)).sum()),
        "loss_ha_after_2020_outside_jrc_forest": float((cell * (after & ~jrc_forest)).sum()),
    }


def disagreement(hansen_ha, jrc_ha, min_canopy):
    """Compare Hansen forest and JRC forest at 2020. Returns (disagree, note). Same rule as WorldCover:
    more than DISAGREE_REL of the larger figure AND more than DISAGREE_ABS_HA."""
    diff = abs(hansen_ha - jrc_ha)
    larger = max(hansen_ha, jrc_ha)
    rel = diff / larger if larger > 0 else 0.0
    if not (rel > DISAGREE_REL and diff > DISAGREE_ABS_HA):
        return False, None
    higher, lower = ("The JRC map", "Hansen") if jrc_ha > hansen_ha else ("Hansen", "the JRC map")
    return True, (
        f"Hansen and the EU JRC 2020 forest map disagree about the forest at 2020: Hansen shows {hansen_ha:,.1f} ha at "
        f"{min_canopy} percent canopy or more, the JRC map shows {jrc_ha:,.1f} ha of forest ({rel * 100:.0f} percent apart). "
        f"{higher} sees more forest than {lower} here. They use different definitions, sensors and dates, and neither is ground truth. "
        "Check this plot against imagery or a known plot before relying on either number."
    )


def block_note():
    """The note carried inside every jrc_gfc2020 block."""
    return {
        "dataset": "EU JRC Global Forest Cover 2020 v4 (GFC2020), about 9.3 m, value 1 = forest. The EUDR reference map for the 31 Dec 2020 cut-off.",
        "attribution": ATTRIBUTION,
        "resolution": (
            "A Hansen 30 m pixel counts as JRC forest when at least 5 of its 9 JRC pixels are forest; forest area is the exact fraction of JRC "
            "forest pixels. Large plots are read with area averaging (see decimated_read), so pixel fractions are approximate there."
        ),
        "loss_after_2020": "Hansen loss after 2020 (canopy >= min_canopy in 2000), split by whether the pixel is JRC forest.",
        "known_issues": KNOWN_ISSUES,
        "not_legal_proof": NOT_LEGAL_PROOF,
    }
