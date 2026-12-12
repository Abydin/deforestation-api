# Deforestation check API

Give it a plot polygon and two years. One call to `/v1/check` returns the tree cover at the first year, the tree cover lost between the years and loss by year, an ESA WorldCover 2020 baseline next to it, a flag when the two datasets disagree, and recent activity (vegetation disturbance alerts and active fires) for the same polygon.

There is a drawing page at `/` (draw or paste a polygon, pick years, see the numbers and a loss chart).

## What it measures, and what it does not

- It measures **tree cover loss** (UMD/Hansen). It does **not** measure legal deforestation. Plantation harvest, fire and natural disturbance count as loss. Tree cover gain after 2000 is ignored.
- It is **not enough on its own for EUDR due diligence**. EUDR uses the FAO forest definition and the EU JRC 2020 forest map as reference, and this API uses neither.
- **Savanna and cocoa caveats.** Hansen canopy is weak in dry savanna and under cocoa agroforestry. The forest number swings hard with the canopy threshold (see the spot checks below). Check known plots before trusting a number for Nigeria, and do not read a single threshold as truth.
- Polygon bounding boxes are capped at 1 degree per side.

## Run

    python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
    .venv/bin/uvicorn app.main:app --port 8099
    open http://127.0.0.1:8099/
    .venv/bin/python -m pytest

### Speed: local tile cache (optional, recommended)

The public Hansen tiles are striped GeoTIFFs, so reading them live over HTTP is slow. `scripts/fetch_tiles.py` downloads tiles with parallel ranged requests and converts them to tiled, compressed Cloud Optimized GeoTIFFs in `data/hansen/` (gitignored). The default list is the four tiles that cover Nigeria (`20N_000E 20N_010E 10N_000E 10N_010E`, about 1.4 GB downloaded, less on disk after conversion).

    .venv/bin/python -I scripts/fetch_tiles.py --workers 8
    .venv/bin/python -I scripts/fetch_tiles.py --tiles 10S_070W --workers 8   # any other Hansen tile

The API prefers a tile in `HANSEN_CACHE` (default `data/hansen`) and falls back to HTTP for tiles it does not have. `HANSEN_BASE` and `HANSEN_NAME` still point the fallback at another folder or mirror.

Measured on the 2 km Nigerian plot (bbox 9.99,8.00,10.01,8.02, two tiles), same machine, same day:

| Reads | Seconds |
|---|---|
| Live over HTTP, no cache | 19.3 s (an earlier run on a slower connection took about 98 s) |
| Local COG cache | 0.1 s (same numbers) |

## Endpoints

All `POST` endpoints take a GeoJSON `Polygon` or `MultiPolygon` in lon/lat.

### POST /v1/check

    {"geometry": {...}, "from_year": 2020, "to_year": 2025, "min_canopy": 30}

One response carries four things:

1. **Hansen loss**: `area_ha`, `forest_ha_2000`, `forest_ha_at_from_year`, `loss_ha_between`, `loss_ha_by_year`. Tree cover loss, not legal deforestation.
2. **WorldCover baseline** (`worldcover2020`, on by default): ESA WorldCover 2020 tree cover (class 10) next to Hansen forest at 2020, how much they agree, and Hansen loss after 2020 inside and outside WorldCover forest. If WorldCover cannot be read, the block is `{"available": false, "reason": ...}` and the Hansen numbers are unaffected. Opt out with `"baseline": "none"` (or `null`). A default baseline is skipped when `to_year` is 2020 or earlier; asking for `"worldcover2020"` explicitly with such a `to_year` is a 422.
3. **Disagreement flag**: `datasets_disagree` and a plain-language `disagreement_note`. True when Hansen forest at 2020 (at your `min_canopy`) and WorldCover tree cover differ by more than 50 percent of the larger figure and by more than 1 ha. The rule is written in `method.disagreement_rule`. It is a warning to check the plot, not a verdict on which dataset is right. `null` when the baseline is off or unavailable.
4. **Recent activity** (`recent_activity`, on by default): DIST-ALERT (`dist_days`, default 30) and FIRMS fires (`fires_days`, default 7, max 10, source `fires_source`, default `VIIRS_NOAA21_NRT`). Each part states its window and its freshest observation date (`latest_alert_date`, `latest_granule_date`, `latest_detection_date`). It fails soft: with a missing key or NASA down the block comes back with `available: false` and a `reason`, and the rest of the check is returned normally. Opt out with `"recent_activity": false`. FIRMS allows 5 days per request, so longer windows are stitched from dated requests. `method.freshness` states how current each dataset is.

The Earthdata token and FIRMS key can live in the environment or the gitignored `.env`. A fire or an alert is a hint, not proof, and the DIST-ALERT status code mapping is still unverified (see below).

### POST /v1/fires

    {"geometry": {...}, "days": 5}

NASA FIRMS active fire detections inside the polygon for the last 1 to 5 days (the FIRMS area API allows 1 to 5). Needs a free MAP_KEY in `FIRMS_MAP_KEY` (env or a gitignored `.env`). The default source is `VIIRS_NOAA21_NRT`, because `VIIRS_SNPP_NRT` stopped updating on 2026-11-02; override with `FIRMS_SOURCE`. A fire is a hint, not proof of clearing.

### POST /v1/dist-alerts  (UNVERIFIED against live data)

    {"geometry": {...}, "days": 30}

NASA OPERA DIST-ALERT (HLS, 30 m, updated within days). Searching granules is public, but the data files need an Earthdata login (checked: an anonymous request is redirected to the login page). The code reads credentials from `EARTHDATA_TOKEN` or a `urs.earthdata.nasa.gov` entry in `~/.netrc`, and answers 503 with instructions when neither is set. It is tested against a fake reader, plus one live run on 2026-12-12 on a 123 ha Nigerian plot that returned granules and dates (the numbers were not checked against any ground data). The status code mapping and the date base are taken from the product spec from memory and are not verified. Adjacent granules overlap, so hectares near a tile edge can be counted twice.

To enable it, as the account owner:

1. Log in at https://urs.earthdata.nasa.gov, open Generate Token, and export it before starting the server: `export EARTHDATA_TOKEN=...`. Or add a line `machine urs.earthdata.nasa.gov login <username> password <password>` to `~/.netrc` and `chmod 600 ~/.netrc`.
2. Call the endpoint on a plot you know and compare against the GFW map before trusting it.

### Public API guards

In-memory, per process, no paid service. Tunable by env: `RATE_LIMIT_PER_MIN` (default 30 per IP), `MAX_CONCURRENT` (4 running analyses, extra requests get 503), `REQUEST_TIMEOUT_S` (120, then 504), `RECENT_TIMEOUT_S` (60, then recent_activity is marked unavailable, the check still returns), `TRUST_PROXY=1` to read the client IP from `X-Forwarded-For` (only behind a proxy you control), `CORS_ORIGINS` (default `*`). Run a single worker, or put a shared limiter in front, if you need global limits.

## Spot checks on real plots

2 km boxes picked by hand, canopy 30, 2020 to 2025, with the WorldCover baseline. Reproduce with `scripts/real_plots.py`. These show where the two datasets disagree. They are **not an accuracy measurement**: I have no ground truth for any of these plots.

| Plot (2 km box, about 490 ha) | Hansen forest 2020 (ha) | WorldCover forest 2020 (ha) | Both (ha) | Hansen loss 2021 to 2025 (ha) |
|---|---|---|---|---|
| Cross River, Oban hills (8.60E 5.40N) | 446 | 486 | 442 | 36.0 |
| Omo Forest Reserve (4.40E 6.85N) | 402 | 492 | 402 | 10.9 |
| Ondo cocoa belt (5.00E 7.20N) | 481 | 484 | 479 | 0.5 |
| Osun cocoa, Ife area (4.55E 7.45N) | 12 | 144 | 10 | 0.0 |
| Nigeria timing plot, savanna (9.99E 8.00N) | 0.5 | 35 | 0 | 0.0 |
| Rondonia (62.50W 10.80S, 122 ha box) | 70 | 77 | 57 | 1.6 |

What the numbers say, and what they do not:

- Where trees are dense (Cross River, Ondo) the two agree within about 10 percent.
- Where they disagree, WorldCover says more tree cover than Hansen at canopy 30. Omo is the clearest case: WorldCover calls the whole box trees, Hansen at 30 percent finds 402 ha. Osun is the extreme: 12 ha against 144 ha.
- The Hansen figure depends heavily on the threshold. Same Omo box, forest at 2020: 489 ha at canopy 10, 402 at 30, 12 at 50. Osun: 339 ha at canopy 10, 12 at 30, 1 at 50. Ondo: 486, 481, 401. So for tree crops and mixed farmland a single canopy threshold can change the answer by an order of magnitude.
- I cannot say which dataset is right for these boxes. Neither was checked against ground data or imagery. The Cross River loss of 36 ha inside what looks like protected forest is what the data says, and I did not investigate its cause.
- On this sample the Hansen loss after 2020 sat inside WorldCover forest in every box, so the WorldCover filter changed nothing here. On a larger deforested Rondonia area (0.2 degree box) it split 545 ha inside and 19 ha outside WorldCover forest, so the filter does matter in some places.
- The Rondonia numbers differ in both directions (Hansen only 13 ha, WorldCover only 20 ha), as expected from different sensors, dates and definitions.

## Data sources and freshness

| Layer | Source | Freshness |
|---|---|---|
| Tree cover and loss | UMD/Hansen Global Forest Change v1.13, 30 m | annual, 2000 to 2025 |
| Forest baseline | ESA WorldCover 2020 v100, 10 m | one 2020 snapshot |
| Active fires | NASA FIRMS VIIRS NRT, 375 m | near real time (hours) |
| Disturbance alerts | NASA OPERA DIST-ALERT (HLS), 30 m | days, needs Earthdata login, unverified |

## Attribution

- Hansen/UMD/Google/USGS/NASA. Hansen, M. C., et al. 2013. High-Resolution Global Maps of 21st-Century Forest Cover Change. Science 342: 850-53. CC BY 4.0. Changes: clipped to polygons, converted to hectares, re-encoded as COGs.
- Optional baseline: ESA WorldCover 2020 v100. © ESA WorldCover project 2020 / Contains modified Copernicus Sentinel data (2020) processed by ESA WorldCover consortium. Zanaga, D., et al., 2021, https://doi.org/10.5281/zenodo.5571936. CC BY 4.0.
- Fires: NASA FIRMS, https://firms.modaps.eosdis.nasa.gov/.
- Alerts: NASA LP DAAC, OPERA DIST-ALERT-HLS V1, https://doi.org/10.5067/SNWG/OPERA_L3_DIST-ALERT-HLS_V1.001. Contains modified Copernicus Sentinel data (2020-2025).
- Basemap on the drawing page: © OpenStreetMap contributors (ODbL), light use only.

`DATA-LICENCES.md` says exactly which licence statements I read on the official pages and which I could not verify (NASA's own data-use pages were unreachable). Code: MIT, see `LICENSE`.
