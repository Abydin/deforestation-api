"""Everything a machine reads to learn this API: OpenAPI text and examples, /llms.txt, the API catalog,
and the tested-coverage table shared with the MCP `coverage_info` tool.

The numbers that can change (limits, latest year, rate limit) are read from the modules that own them,
so the documents cannot drift from the code.
"""
from pydantic import BaseModel, Field

from . import batch, cloudcover, config, forest_typology, hansen, imagery, jrc, limits, nasa, natural_forest, optiondocs, worldcover
from .errors import ERROR_CODES
from .summary import SMALL_PLOT_GUIDE

REPO_NOTE = "Open source, AGPL-3.0 licence: https://github.com/Abydin/deforestation-api"

EXAMPLE_POLYGON = {
    "type": "Polygon",
    "coordinates": [[[-62.80, -10.20], [-62.79, -10.20], [-62.79, -10.19], [-62.80, -10.19], [-62.80, -10.20]]],
}
CHECK_EXAMPLE_REQUEST = {"geometry": EXAMPLE_POLYGON, "from_year": 2020, "to_year": hansen.LATEST_YEAR, "min_canopy": 30}

# Tested regions, mirrored from the README table "Alert coverage actually tested (2026-12-12)".
# Update both together. "Not listed" means not tested, which is not the same as not covered.
TESTED_ALERT_REGIONS = {
    "tested_on": "2026-12-12",
    "gfw_integrated_alerts_returned_data": [
        "Brazil (Rondonia, central Amazon)", "Peru (Madre de Dios)", "Colombia (Caqueta)", "Bolivia (Chiquitania)",
        "Mexico (Chiapas)", "DR Congo", "Cameroon and Gabon", "Cote d'Ivoire", "Nigeria (Cross River)",
        "Ethiopia highlands", "Madagascar (east)", "Borneo, Sumatra, Sarawak", "Myanmar, Cambodia, Laos",
        "Papua New Guinea", "India (Western Ghats)", "Australia (Queensland, sparse)",
    ],
    "wur_radd_alerts_no_data": ["India (Western Ghats)", "Australia (Queensland)", "Germany, Canada, Siberia"],
    "no_alert_data_in_any_gfw_source": ["Germany", "Canada", "Siberia"],
    "note": (
        "Each site was one coarse tile (about 150 km). 'No data' means the tile showed no alerts at all; it cannot "
        "distinguish outside coverage from nothing flagged. Tropical regions not listed were not tested and are not claimed."
    ),
}

MIN_CANOPY_FIELD = optiondocs.MIN_CANOPY_FIELD
MIN_CANOPY_PARAGRAPH = optiondocs.MIN_CANOPY_PARAGRAPH

OPENAPI_DESCRIPTION = f"""
Check a plot polygon (worldwide, 60S to 80N) for **tree cover loss** between two years, with an ESA WorldCover 2020
baseline, the EU JRC 2020 forest map (the EUDR reference map) with Hansen loss after 2020 split by it, a Natural Forests of the World 2020
plantation-versus-natural-forest check, a Forest Typology v2 beta annual check (forest type 2017 to 2025), flags when datasets disagree, and recent forest alerts and active fires. Built for people and for
AI agents: see `/llms.txt` for a plain-text brief and the MCP server in the repository.

**What this does not prove.** It measures satellite-detected tree cover loss (UMD/Hansen), not legal deforestation.
Plantation harvest, fire and natural disturbance count as loss; tree cover gain is ignored. It is not enough on its
own for EUDR or other formal due diligence. Alerts and fires are hints, and absence of either is not proof of none.

Limits: polygon bounding box at most {hansen.MAX_SIDE_DEG:g} degree per side, {limits.RATE_LIMIT_PER_MIN} requests per minute per IP,
{limits.MAX_CONCURRENT} analyses at once. Errors carry a stable `error.code` and a `hint`.
""".strip()

OPENAPI_TAGS = [
    {"name": "check", "description": "The main call: loss, baseline, disagreement flag and recent activity in one response."},
    {"name": "report", "description": "Downloadable reports (versioned JSON and a printable HTML page) for a check or a batch."},
    {"name": "recent", "description": "Near real time signals on their own: fires and DIST-ALERT."},
    {"name": "meta", "description": "Health and machine-readable discovery (llms.txt)."},
]

CHECK_DESCRIPTION = f"""
One call, seven things: (1) Hansen tree cover loss (`loss_ha_between`, `loss_ha_by_year`), (2) an ESA WorldCover 2020
baseline (`worldcover2020`), (3) `datasets_disagree` with a plain-language `disagreement_note`, (4) the EU JRC Global Forest Cover 2020
map, the EUDR reference map, in `jrc_gfc2020` (on by default, `jrc_baseline: false` skips it): JRC forest area, how it overlaps Hansen,
and Hansen loss after 2020 on and outside JRC forest, with its own disagreement flag, attribution and known issues (it is a risk
reference, not legal proof), (5) the Natural Forests of the World 2020 map (Google DeepMind and WRI) in `natural_forest_2020` (on by default, `natural_forest_baseline: false`
skips it): a model-based probability map that separates natural forest from plantations and tree crops, with natural forest area at its 0.52
probability threshold, how much Hansen forest at 2020 it does not call natural forest (possible plantation, tree crop or other use), and Hansen
loss after 2020 on and outside natural forest. A model estimate for 2020, accuracy varies by region, not legal proof and not an EUDR forest
definition. Its licence terms are unresolved, see DATA-LICENCES.md. (6) the Forest Typology (ForTy) v2 beta annual series in `forest_typology` (on by default,
`forest_typology_baseline: false` skips it, `typology_years` opts in to a year-by-year table of up to 9 years): area by forest type (primary, naturally regenerating,
planted, plantation, tree crops and agroforestry, other land) in `from_year` and `to_year` (clamped into 2017 to 2025), natural forest classed as plantation, tree crops or
other land by `to_year` and the regrowth the other way, and Hansen loss on natural forest. It is a BETA (`beta: true`): no accuracy statement is published for the annual series, class
changes between years are not validated change (`change_validated: false`), and its licence is UNVERIFIED at source, see DATA-LICENCES.md. (7) `recent_activity` (forest alerts and FIRMS fires). `imagery` is a suggestion for a before and after satellite view of the plot (NASA GIBS, 30 m): per period a layer, a tile URL template, credit text and a date in the local dry season, or a reason when a year has no imagery. Nothing is fetched or stored by the API; single-day images can be cloudy and the loss numbers are measured from Hansen, not from these images. `summary` is a short paragraph that is safe to quote: it states only what the data
measured.

It measures **tree cover loss, not legal deforestation**, and is **not enough alone for EUDR** or similar due diligence.
Loss years run 2001 to {hansen.LATEST_YEAR}; the newest year is partial evidence. Alerts exist for the tropics only; when no
alert source has data the block says so rather than reporting zero.
"""

IMAGERY_EXAMPLE_REQUEST = {"geometry": EXAMPLE_POLYGON, "from_year": 2020, "to_year": hansen.LATEST_YEAR}

# Imagery-specific field wording. /v1/imagery reads no tree cover data, so these must not use the loss-check text in optiondocs.
IMAGERY_FIELD_DOCS = {
    "geometry": "The plot to show imagery for, as a GeoJSON Polygon or MultiPolygon in longitude, latitude order (EPSG:4326). "
                "Only its centre latitude is used, to pick the season rule (dry season window) for the before and after images; the outline is for drawing on the map.",
    "from_year": "The year of the BEFORE image (2000 or later, and not after to_year). Use the year your question starts from; the suggested date and tile links are for that year.",
    "to_year": "The year of the AFTER image. Leave it at the latest year to compare with the newest imagery; the newest year may not have a clear dry-season image yet.",
}

IMAGERY_DATES_EXAMPLE_REQUEST = {"geometry": EXAMPLE_POLYGON, "date": "2025-08-01", "window_days": 30, "max_cloud": 30, "limit": 8}

IMAGERY_DATES_FIELD_DOCS = {
    "geometry": "The plot, as a GeoJSON Polygon or MultiPolygon in longitude, latitude order (EPSG:4326). Only its bounding box is sent to NASA, to find the satellite scenes that touch it.",
    "date": f"The day to look around, YYYY-MM-DD, {cloudcover.FIRST_DATE.isoformat()} or later (NASA HLS starts then). Usually the date the map is showing or the suggested dry-season date.",
    "window_days": f"How many days either side of date to search, 1 to {cloudcover.MAX_WINDOW_DAYS}. Default {cloudcover.DEFAULT_WINDOW_DAYS}.",
    "max_cloud": f"Highest scene cloud cover to accept, in percent, 0 to 100. Default {cloudcover.DEFAULT_MAX_CLOUD}. It is the cloud percentage of the whole satellite scene (roughly 110 km square), not of the plot.",
    "limit": f"Most days to return, 1 to {cloudcover.MAX_RESULTS}. Default {cloudcover.DEFAULT_RESULTS}. The nearest days to `date` come first.",
}

IMAGERY_DATES_DESCRIPTION = f"""
Nearest days with a less cloudy NASA HLS satellite scene (Sentinel-2 `S30` and Landsat 8 and 9 `L30`, 30 m) over a polygon, around a date you send. It asks NASA's public
CMR granule search (no key needed) for scenes whose `cloud_cover` is at or below `max_cloud` and returns one row per day and sensor: `date`, `cloud_cover`, the sensor,
`layer_id` (`gibs_hls_s30` or `gibs_hls_l30`, the same ids as `imagery.layers`, so a client knows which tile layer carries that day) and `days_from_centre`.
It reads no image. `cloud_cover` is a percentage for the whole scene (an area roughly 110 km square), NOT for your plot: a listed day can still be cloudy over the plot,
and a day left out could have been clear over it, so treat the list as a shortlist to try. Days newer than about {cloudcover.imagery.LATENCY_DAYS} days ago are left out because
the map imagery arrives later. It shares the `/v1/imagery` rate-limit bucket (anonymous calls) and is a lookup, not a check. It runs in the light overlay slots (it never waits behind a check), and returns
`upstream_unavailable` (502) when NASA CMR does not answer within {cloudcover.TIMEOUT_S} seconds. Imagery is context, not evidence of deforestation.
""".strip()

IMAGERY_DESCRIPTION = """
Just the `imagery` block that `/v1/check` returns, for a polygon you send: for `from_year` and `to_year` a NASA GIBS layer, a tile URL template with a `{date}`
placeholder, credit text and a suggested date in the local dry or leaf-on season (chosen from the latitude of the plot centre), plus `years` and `layers` for
every year with 30 m coverage so a page can step through any year. It reads no satellite raster, so it is fast, but it validates the geometry and counts against
the rate limit like every other call. The API fetches, renders and stores no image. Single-day images can be cloudy and 30 m cannot show small clearings;
tree cover loss is measured from the Hansen data, not from these images. Used by the web page to offer imagery for each plot of an uploaded batch.
""".strip()

BATCH_EXAMPLE_REQUEST = {
    "csv": "id,lat,lon,radius_m\nfarm-a,-10.195,-62.795,150\nfarm-b,4.20,9.50,200",
    "from_year": 2020, "to_year": hansen.LATEST_YEAR, "min_canopy": 30, "recent_activity": False,
}

BATCH_DESCRIPTION = f"""
Check many plots in one call. Send EITHER `geojson` (a FeatureCollection of Polygon, MultiPolygon or Point features) OR `csv`
(`id,lat,lon[,radius_m]`, latitude first), at most {batch.MAX_PLOTS} plots. A point becomes a circle (or a square with `shape`) of
`radius_m` metres (default {batch.DEFAULT_RADIUS_M:g}). Each plot runs through the same pipeline as `/v1/check` with the same options, and
comes back on its own row: `ok` true with the full `result`, or `ok` false with an `error` (code, message, hint). One bad plot never
fails the rest. `summary` combines the checked plots: plots checked, plots with loss, plots where Hansen and WorldCover disagree, and
total loss in hectares.

Limits: a batch of n plots counts as n requests against the {limits.RATE_LIMIT_PER_MIN} per minute per-IP limit (the same as n single checks, capped at the whole
limit; refused whole with 429 if it does not fit), each client may have only a few analyses running at once (429 too_many_concurrent), plots run a
few at a time, and a large batch can take minutes (set `recent_activity` to false to make it much faster). Plots not started before the
batch time limit come back as `timeout`. Same honesty rules as `/v1/check`: tree cover loss, not legal deforestation, not enough alone for EUDR.
"""

REPORT_EXAMPLE_REQUEST = {"geometry": EXAMPLE_POLYGON, "from_year": 2020, "to_year": hansen.LATEST_YEAR, "min_canopy": 30, "format": "html"}

REPORT_DESCRIPTION = """
A report for one plot (`geometry`) or many (`geojson` or `csv`, as in `/v1/check-batch`), with the same options as `/v1/check`.
`format` `json` returns the full versioned report document (`report_version`, `generated_at`, the plot geometry, the years, every result,
the dataset-disagreement warning, recent activity with its source and freshest dates, `data_used` with versions, licences and
attributions, the method, the caveats and an EUDR note). `format` `html` returns the same content as a self-contained printable page
with no scripts or external resources; use the browser's Print command and Save as PDF.

The numbers are computed by this server, never taken from the caller. The same request made again within a few minutes reuses the
earlier result (`analysis_computed_at` says when it ran). A batch counts toward the rate limit like `/v1/check-batch`. Not sufficient
alone for EUDR; tree cover loss, not legal deforestation.
"""

FIRES_DESCRIPTION = (
    "NASA FIRMS VIIRS active fire detections inside the polygon for the last 1 to 5 days. A fire is a hint, not proof "
    "of clearing, and clearing without fire is not seen. Needs a server-side FIRMS key (503 `credentials_missing` otherwise)."
)
DIST_DESCRIPTION = (
    "UNVERIFIED. NASA OPERA DIST-ALERT vegetation disturbance alerts from HLS imagery. Needs a server-side Earthdata login "
    "(503 `credentials_missing` otherwise). The status code mapping is from the product spec and was not verified."
)


class ErrorBody(BaseModel):
    code: str = Field(..., description="Stable machine code. One of: " + ", ".join(sorted(ERROR_CODES)), examples=["area_too_large"])
    message: str = Field(..., description="Human-readable reason.", examples=["polygon bounding box is larger than 1.0 degrees; split it"])
    hint: str = Field(..., description="What to do next.", examples=[ERROR_CODES["area_too_large"]])


class ErrorResponse(BaseModel):
    detail: object = Field(..., description="Legacy human-readable reason (a string, or a list for schema errors).")
    error: ErrorBody


ERROR_RESPONSES = {
    422: {"model": ErrorResponse, "description": "Invalid input. error.code is one of invalid_input, invalid_geometry, out_of_coverage, area_too_large, invalid_years, invalid_baseline."},
    429: {"model": ErrorResponse, "description": "rate_limited. Honour the Retry-After header."},
    502: {"model": ErrorResponse, "description": "upstream_unavailable."},
    503: {"model": ErrorResponse, "description": "server_busy or credentials_missing. server_busy sets Retry-After."},
    504: {"model": ErrorResponse, "description": "timeout. The satellite data was slow to load (not a problem with the plot); try again, the repeat is usually much faster. Retry-After is set."},
}

def _imagery_example():
    """The imagery block without the long tile URL and credit HTML: the docs page links no third party, and the field table says what they hold."""
    block = imagery.suggest(-10.2, 2020, hansen.LATEST_YEAR)
    for k in ("before", "after"):
        block[k] = {f: v for f, v in block[k].items() if f not in ("url_template", "attribution")}
    for table in block["layers"].values():
        for f in ("url_template", "attribution"):
            table.pop(f, None)
    del block["acknowledgement"]
    return block


_EXAMPLE_200 = {
    "summary": "Hansen detected 1.2 ha of tree cover loss between 2020 and 2025 in this 1.2 ha area, ... This is tree cover loss from satellite data, not a legal finding of deforestation, and it is not enough on its own for EUDR or other due diligence.",
    "from_year": 2020, "to_year": hansen.LATEST_YEAR, "min_canopy": 30,
    "area_ha": 1.2, "forest_ha_2000": 1.2, "forest_ha_at_from_year": 1.2, "loss_ha_between": 1.2,
    "loss_ha_by_year": {"2022": 1.2},
    "datasets_disagree": False, "disagreement_note": None,
    "worldcover2020": {"available": True, "worldcover_forest_ha_2020": 1.1, "hansen_forest_ha_2020": 1.2},
    "natural_forest_2020": {"available": True, "natural_forest_ha_2020": 0.7, "hansen_forest_ha_2020": 1.2, "hansen_forest_not_natural_ha_2020": 0.4, "loss_ha_after_2020_on_natural_forest": 0.8, "loss_ha_after_2020_outside_natural_forest": 0.4, "threshold": 0.52, "licence_status": "unresolved"},
    "forest_typology": {"available": True, "beta": True, "change_validated": False, "licence_status": forest_typology.LICENCE_STATUS, "years": {"from_year_used": 2020, "to_year_used": hansen.LATEST_YEAR}, "transition": {"natural_forest_ha_at_from_year": 1.0, "natural_forest_to_planted_plantation_or_tree_crops_ha": 0.3}},
    "jrc_gfc2020": {"available": True, "jrc_forest_ha_2020": 1.0, "hansen_forest_ha_2020": 1.2, "loss_ha_after_2020_on_jrc_forest": 1.0, "loss_ha_after_2020_outside_jrc_forest": 0.2, "datasets_disagree": False},
    "recent_activity": {"requested": True, "available": True, "alert_source": "gfw_integrated_alerts", "alert_freshest_date": "2026-12-02"},
    "imagery": _imagery_example(),
    "method": {"measures": "tree cover loss, not legal deforestation. Plantation harvest and fire count as loss."},
}
IMAGERY_RESPONSES = {
    200: {"description": "The imagery block, the same object `/v1/check` returns as `imagery`.",
          "content": {"application/json": {"example": _imagery_example()}}},
    **ERROR_RESPONSES,
}

IMAGERY_DATES_EXAMPLE_RESPONSE = {
    "provider": cloudcover.SOURCE, "centre_date": "2025-08-01", "window_days": 30, "max_cloud": 30, "bbox": [-62.8, -10.2, -62.79, -10.19],
    "searched_from": "2025-07-02", "searched_to": "2025-08-31",
    "dates": [{"date": "2025-07-30", "cloud_cover": 0, "layer_id": "gibs_hls_s30", "sensor": "Sentinel-2", "days_from_centre": -2}],
    "scenes_matching": 21, "truncated": False, "note": cloudcover.NOTE,
}
IMAGERY_DATES_RESPONSES = {
    200: {"description": "Nearest days with a scene at or below `max_cloud`, nearest first. `dates` can be empty.",
          "content": {"application/json": {"example": IMAGERY_DATES_EXAMPLE_RESPONSE}}},
    **ERROR_RESPONSES,
}

CHECK_RESPONSES = {
    200: {"description": "The check result. Fields listed in the description; `summary` is the quotable text. `sub_pixel_plot` is present and true only when the plot is smaller than one 30 m pixel: its forest and loss status then come from the pixel(s) it touches while `area_ha` is the plot's own area.",
          "content": {"application/json": {"example": _EXAMPLE_200}}},
    **ERROR_RESPONSES,
}


def _options_llms():
    return "\n".join(f"- `{n}`: {w} Change it when: {when} Changes: {ch}" for n, w, when, ch in optiondocs.rows())


def _results_llms():
    return "\n".join(f"- `{n}`: {m} It does NOT mean: {no}" for n, m, no in optiondocs.RESULT_MEANINGS)


def render_llms_txt(base_url, docs=True):
    """The /llms.txt body (llmstxt.org layout: H1, blockquote summary, sections of links)."""
    latest = hansen.LATEST_YEAR
    docs_line = f"- [GET {base_url}/docs]({base_url}/docs): interactive docs.\n" if docs else ""
    daily, link = config.anon_daily_plots_per_ip(), config.larger_datasets_url()
    daily_note = (
        (f"At most {daily} plots a day per client (a batch of n counts n); past that, 429 `daily_limit` with Retry-After until 00:00 UTC. " if daily else "")
        + f"At most {config.max_batch_plots()} plots per batch. Self-hosting has no such limits (AGPL-3.0)."
        + (f" For larger datasets: {link}" if link else "")
    )
    return f"""# Global deforestation check API

> Check a plot polygon anywhere between 60S and 80N for satellite-detected tree cover loss between two years, with an ESA WorldCover 2020 baseline, the EU JRC 2020 forest map (the EUDR reference map), a Natural Forests of the World 2020 plantation check, a Forest Typology v2 beta annual check (BETA), dataset-disagreement flags, and recent forest alerts and active fires. It measures tree cover loss, NOT legal deforestation, and is NOT enough on its own for EUDR or other due diligence. {REPO_NOTE}

## What the data does and does not prove

- Tree cover loss (UMD/Hansen v1.13, 30 m, loss years 2001 to {latest}). Plantation harvest, fire and natural disturbance count as loss. Tree cover gain after 2000 is ignored. The newest loss year is partial evidence.
- NOT legal deforestation. NOT enough alone for EUDR: EUDR uses the FAO forest definition and the EU JRC 2020 forest map. This API shows the JRC map (`jrc_gfc2020`) as a risk reference next to Hansen, but does not apply the FAO definition and is not legal proof.
- `jrc_gfc2020`: EU JRC Global Forest Cover 2020 v4 (about 9.3 m, the EUDR reference map). Gives JRC forest area, overlap with Hansen forest at 2020, and Hansen loss after 2020 on and outside JRC forest. Known issues: it overestimates forest in smallholder oil palm, cocoa agroforestry and coffee, can confuse plantations with forest, may miss recently burned or clear-cut forest, and is weaker in dry forest and on steep slopes. Absence of forest on it does not mean compliant. On by default; send `"jrc_baseline": false` to skip it.
- `natural_forest_2020`: Natural Forests of the World 2020 v1.0 (Google DeepMind and WRI, 10 m), a model-based probability map that separates natural forest from plantations and tree crops. Natural forest means probability {natural_forest.THRESHOLD} or more (the authors' most accurate threshold overall, 92 percent in their global validation); the threshold is fixed and reported. Gives natural forest area, Hansen forest at 2020 that is natural and that is not (`hansen_forest_not_natural_ha_2020`, possibly plantation, tree crop or other use, or a model miss), and Hansen loss after 2020 on and outside natural forest. A 2020 model estimate, accuracy varies by region, shaded tree crops and smallholder mosaics are hard cases, not legal proof and not an EUDR forest definition. On by default; send `"natural_forest_baseline": false` to skip it. Licence terms unresolved, see DATA-LICENCES.md; a server operator can switch it off with NATURAL_FOREST_ENABLED=false, and then the block says so.
- `forest_typology`: Forest Typology (ForTy) v2 beta annual series 2017 to 2025 (Nature Trace, Google DeepMind and WRI, 10 m). On by default; `forest_typology_baseline: false` skips it; `typology_years` (list, max 9, 2017 to 2025) opts in to a year-by-year class table (default reads only `from_year` and `to_year`, clamped into 2017 to 2025, and says so); `FOREST_TYPOLOGY_ENABLED=false` on the server switches it off. Gives area by class (primary forest, naturally regenerating forest, planted forest, plantation forest, tree crops and agroforestry, other land, plus uncertain and no data), natural forest in the first year that is classed as planted, plantation, tree crops or other land in the second year, regrowth the other way, and Hansen loss on natural forest. A pixel gets a class only at probability 0.5 or more. It is a BETA (`beta: true`): no accuracy statement is published for the annual series (the 90.2 and 94.8 percent figures are for the 2020 map), planted forest was the weakest class (F1 58.2 percent in that validation), and a class change between two years is NOT validated change (`change_validated: false`). Not legal proof, not an EUDR forest definition. Licence {forest_typology.LICENCE_STATUS}, see DATA-LICENCES.md.
- Forest = canopy of at least `min_canopy` percent (default 30) in 2000. Results swing with that threshold, and Hansen is weak in dry savanna, tree crops and agroforestry. {MIN_CANOPY_PARAGRAPH}
- `datasets_disagree` is a warning to look at the plot, not a verdict on which dataset is right.
- `imagery`: a suggestion for a before and after satellite view, NASA GIBS only (HLS Sentinel-2 from 2016 and Landsat from 2013-03-22, 30 m). For `from_year` and `to_year` it gives a layer id, a tile URL template with a `{{date}}` placeholder, credit text and a suggested date in the local dry or leaf-on season; `years` lists the same suggestion for every year with coverage (so a page can step through any year or compare up to four years side by side, with the layers they use in `layers` and the look-around window in `search_days`), picked from the latitude of the plot centre (above 23.5 N mid July, 0 to 23.5 N 1 February, 23.5 S to 0 1 August, below 23.5 S mid January), or `available: false` with a reason when the year is before 30 m coverage. The API fetches, renders and stores no image. Single-day images can be cloudy, each day covers only part of the map, 30 m cannot show small clearings, and tree cover loss is measured from Hansen, not from these images. Left out of `/v1/check-batch` and `/v1/report` to keep them small.
- Alerts (GFW integrated alerts, RADD) cover the tropics only. When no source has data the response says "unavailable"; that is not "checked and clean". An alert or a fire is a hint, and absence of either is not proof that nothing happened.
- Never turn a zero into "deforestation-free" or "compliant". Quote the `summary` field, which is written to claim no more than the data shows.

## Options in plain words

{_options_llms()}

## What each result field means, and what it does not

{_results_llms()}

## Endpoints

- [POST {base_url}/v1/check]({base_url}/v1/check): body {{"geometry": GeoJSON Polygon or MultiPolygon, "from_year": 2020, "to_year": {latest}, "min_canopy": 30}}. Returns `summary`, `loss_ha_between`, `loss_ha_by_year`, `forest_ha_at_from_year`, `worldcover2020`, `jrc_gfc2020`, `natural_forest_2020`, `forest_typology`, `datasets_disagree`, `disagreement_note`, `recent_activity`, `imagery`, `method`.
- [POST {base_url}/v1/imagery]({base_url}/v1/imagery): body {{"geometry": GeoJSON Polygon or MultiPolygon, "from_year": 2020, "to_year": {latest}}}. Returns only the `imagery` block of /v1/check (NASA GIBS layers, tile URL templates, dry-season dates, `years`, `layers`), with no tree cover reads, so it is fast. For people building a map; imagery is context, not evidence.
- [POST {base_url}/v1/imagery-dates]({base_url}/v1/imagery-dates): body {{"geometry": GeoJSON Polygon or MultiPolygon, "date": "2025-08-01", "window_days": 30, "max_cloud": 30, "limit": 8}}. Returns the nearest days with a less cloudy NASA HLS scene over the plot (`dates`: date, cloud_cover, sensor, layer_id), from NASA CMR scene metadata, no image read. `cloud_cover` is for the whole scene (roughly 110 km square), not the plot: a shortlist to try, not a guarantee. For people building a map.
- [POST {base_url}/v1/check-batch]({base_url}/v1/check-batch): up to {batch.MAX_PLOTS} plots at once. Body {{"csv": "id,lat,lon,radius_m\\nfarm-a,-10.195,-62.795,150", "from_year": 2020, "to_year": {latest}}} or {{"geojson": FeatureCollection of Polygon, MultiPolygon or Point features}}. Points become a circle of radius_m metres (default {batch.DEFAULT_RADIUS_M:g}). Returns one row per plot (`ok` with the full `result`, or `error`) and a combined `summary`: plots_checked, plots_with_loss, plots_datasets_disagree, total_loss_ha. One bad plot does not fail the batch. Counts as one request per plot toward the rate limit (never more than the whole per-minute limit).
- [POST {base_url}/v1/report]({base_url}/v1/report): a downloadable report. Same body as /v1/check (`geometry`) or /v1/check-batch (`geojson` or `csv`), plus `format`: "json" (default, a versioned document with plot geometry, years, results, the dataset-disagreement warning, recent activity with sources and freshest dates, data versions, licences and attributions, method, caveats, generated timestamp and an EUDR note) or "html" (a printable page, no external resources; Print then Save as PDF). The server computes the numbers itself.
- [POST {base_url}/v1/fires]({base_url}/v1/fires): active fire detections, last 1 to {nasa.FIRMS_MAX_DAYS} days. Needs a server FIRMS key.
- [POST {base_url}/v1/dist-alerts]({base_url}/v1/dist-alerts): NASA DIST-ALERT, UNVERIFIED, needs a server Earthdata login.
- [GET {base_url}/v1/overlays]({base_url}/v1/overlays): tile URLs, dataset versions and credit text for the web map layers (NASA GIBS satellite imagery, tree cover loss, forest alerts). For people building a map, not needed to check a plot.
- [GET {base_url}/openapi.json]({base_url}/openapi.json): full OpenAPI schema with examples.
- [GET {base_url}/api-docs]({base_url}/api-docs): human-readable API documentation (every field, examples, errors).
{docs_line}- [GET {base_url}/.well-known/api-catalog]({base_url}/.well-known/api-catalog): RFC 9727 catalog.
- GET {base_url}/health: liveness.

MCP: the repository ships a stdio MCP server (`python -m mcp_server`) with tools `check_deforestation`, `check_many` (batch), `recent_alerts` and `coverage_info`. Setup is in the README section "Use from agents and LLMs".

## Plots under 1 ha

{SMALL_PLOT_GUIDE}

## Limits

- Polygon bounding box at most {config.max_side_deg():g} degree wide and tall (about {config.max_side_deg() * 111.32:.0f} km at the equator). Split bigger areas and check each piece.
- Latitudes -60 to 80, longitudes -180 to 180, lon/lat order (EPSG:4326). Years 2000 to {latest}, from_year < to_year.
- {config.rate_limit_per_min()} requests per minute per IP, {limits.MAX_CONCURRENT} analyses at once, {int(limits.REQUEST_TIMEOUT_S)} s timeout. 429, 502, 503 and 504 set Retry-After.
- {daily_note}
- This server takes no API keys: a request that carries one (`X-API-Key: dfk_...` or `Authorization: Bearer dfk_...`) is answered 400 `wrong_host`.
- Disagreement rule (WorldCover, and the same rule for the JRC map in `jrc_gfc2020.datasets_disagree`): more than {int(worldcover.DISAGREE_REL * 100)} percent of the larger figure and more than {worldcover.DISAGREE_ABS_HA:g} ha.

## Errors

Every error body is {{"detail": "...", "error": {{"code": "...", "message": "...", "hint": "..."}}}}. Branch on `error.code`, show `hint`. Codes: {", ".join(sorted(ERROR_CODES))}.

## Attribution

Hansen/UMD/Google/USGS/NASA (CC BY 4.0). ESA WorldCover 2020 v100 (CC BY 4.0). {jrc.ATTRIBUTION}. {natural_forest.ATTRIBUTION} For the `forest_typology` block: This dataset is produced by Google. {forest_typology.CITATION}. Forest Typology (ForTy) v2 beta, with the year or years used. {forest_typology.LICENCE_NOTE} GFW integrated alerts (UMD/GLAD and WUR) and RADD (WUR), CC BY 4.0. NASA FIRMS. Web map satellite imagery: NASA GIBS, part of NASA ESDIS. Contains modified Copernicus Sentinel data. Full text and licence notes: README.md and DATA-LICENCES.md in the repository. If you show results to people, show the attribution.
"""


def api_catalog(base_url, docs=True):
    """RFC 9727 linkset: where a machine finds the API description."""
    return {
        "linkset": [
            {
                "anchor": base_url + "/v1/check",
                "service-desc": [{"href": base_url + "/openapi.json", "type": "application/json"}],
                "service-doc": [{"href": base_url + "/llms.txt", "type": "text/plain"}, {"href": base_url + "/api-docs", "type": "text/html"}] + ([{"href": base_url + "/docs", "type": "text/html"}] if docs else []),
                "status": [{"href": base_url + "/health", "type": "application/json"}],
            }
        ]
    }
